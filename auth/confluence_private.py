"""Collect and revalidate a private Confluence space snapshot for one requester."""
from contextlib import closing
import json
import re
import urllib.error
import urllib.parse

from botocore.exceptions import ClientError
from auth import jira_private
from auth.jira_private import MAX_BYTES, NUMERIC_ID, _cloud_id
from auth.teams_preview import text
from storage import clients

SPACE_KEY = re.compile(r'[A-Za-z0-9]{1,255}')


def _space(token, base, key):
    if not isinstance(key, str) or not SPACE_KEY.fullmatch(key):
        raise ValueError('Invalid space')
    data = jira_private._get(token, f'{base}/wiki/api/v2/spaces?' + urllib.parse.urlencode({'keys': key}))
    if not isinstance(data, dict) or not isinstance(data.get('results'), list) or len(data['results']) > 1:
        raise ValueError('Invalid space')
    if not data['results']:  # Spaces the requester cannot view are not listed.
        raise ValueError('Space unavailable')
    space = data['results'][0]
    if not isinstance(space, dict) or space.get('key') != key or not isinstance(space.get('id'), str) or not NUMERIC_ID.fullmatch(space['id']):
        raise ValueError('Invalid space')
    return space['id']


def _record(item, space_id, key, site):
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not NUMERIC_ID.fullmatch(item['id']) or item.get('spaceId') != space_id or item.get('status') != 'current':
        raise ValueError('Invalid page')
    version, body = item.get('version'), item.get('body')
    if not isinstance(item.get('title'), str) or not isinstance(version, dict) or type(version.get('number')) is not int or not isinstance(body, dict) or not isinstance(body.get('storage'), dict) or not isinstance(body['storage'].get('value'), str):
        raise ValueError('Invalid page')
    return {'id': item['id'], 'space_id': space_id, 'title': item['title'], 'body': text({'contentType': 'html', 'content': body['storage']['value']}), 'url': f"{site}/wiki/spaces/{key}/pages/{item['id']}", 'version': version['number']}


def _key(cloud_id, space_id):
    if not isinstance(space_id, str) or not NUMERIC_ID.fullmatch(space_id):
        raise ValueError('Invalid space')
    return f'private/confluence/{_cloud_id(cloud_id)}/{space_id}.json'


def collect(token, cloud_id, key):
    base = 'https://api.atlassian.com/ex/confluence/' + _cloud_id(cloud_id)
    site = jira_private._site(token, cloud_id, 'read:page:confluence', 'Confluence')
    space_id = _space(token, base, key)
    path = f'/wiki/api/v2/spaces/{space_id}/pages'
    url, seen, urls, records = f'{base}{path}?body-format=storage&limit=100', set(), set(), []
    for _ in range(10):
        data = jira_private._get(token, url)
        if not isinstance(data, dict) or not isinstance(data.get('results'), list) or len(data['results']) > 100:
            raise ValueError('Invalid page list')
        for item in data['results']:
            record = _record(item, space_id, key, site)
            if record['id'] in seen:
                raise ValueError('Repeated page')
            seen.add(record['id'])
            records.append(record)
        links = data.get('_links')
        following = links.get('next') if isinstance(links, dict) else None
        if following is None:
            body = json.dumps({'visibility': 'private', 'cloud_id': cloud_id, 'space_id': space_id, 'records': records}, ensure_ascii=False).encode()
            if len(body) > MAX_BYTES:
                raise ValueError('Snapshot too large')
            s3, _ = clients()
            s3.put_object(Bucket='team-context-records', Key=_key(cloud_id, space_id), Body=body, ContentType='application/json')
            return len(records)
        # The next link is relative to the site; keep it on the same space's page list.
        if not isinstance(following, str) or not following.startswith(path + '?') or any(ord(char) <= 32 or ord(char) == 127 for char in following) or '#' in following or following in urls:
            raise ValueError('Invalid page list')
        urls.add(following)
        url = base + following
    raise ValueError('Collection exceeds 10 pages')


def _snapshot(cloud_id, space_id):
    s3, _ = clients()
    try:
        with closing(s3.get_object(Bucket='team-context-records', Key=_key(cloud_id, space_id))['Body']) as stream:
            body = stream.read(MAX_BYTES + 1)
    except ClientError as error:
        if error.response['Error']['Code'] == 'NoSuchKey':
            return []
        raise
    if len(body) > MAX_BYTES:
        raise ValueError('Snapshot too large')
    snapshot = json.loads(body)
    if not isinstance(snapshot, dict) or snapshot.get('visibility') != 'private' or snapshot.get('cloud_id') != cloud_id or snapshot.get('space_id') != space_id or not isinstance(snapshot.get('records'), list) or len(snapshot['records']) > 1000:
        raise ValueError('Invalid snapshot')
    for record in snapshot['records']:
        if not isinstance(record, dict) or not isinstance(record.get('id'), str) or not NUMERIC_ID.fullmatch(record['id']) or record.get('space_id') != space_id or not isinstance(record.get('title'), str) or not isinstance(record.get('body'), str):
            raise ValueError('Invalid snapshot')
    return snapshot['records']


def search(token, cloud_id, key, query):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError('Invalid search query')
    query = query.strip().casefold()
    base = 'https://api.atlassian.com/ex/confluence/' + _cloud_id(cloud_id)
    site = jira_private._site(token, cloud_id, 'read:page:confluence', 'Confluence')
    space_id = _space(token, base, key)
    results = []
    for record in _snapshot(cloud_id, space_id):
        if query not in (record['title'] + ' ' + record['body']).casefold():
            continue
        try:
            current = jira_private._get(token, f"{base}/wiki/api/v2/pages/{record['id']}?body-format=storage")
        except urllib.error.HTTPError as error:
            if error.code == 404:  # Confluence returns 404 both for a deleted page and for one the requester cannot view.
                continue
            raise
        # A page that was edited, moved, trashed or is no longer visible is not returned until the space is collected again.
        try:
            current = _record(current, space_id, key, site)
        except ValueError:
            continue
        if current == record:
            results.append(record)
            if len(results) == 30:
                return results
    return results
