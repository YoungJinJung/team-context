"""Collect and revalidate a private Jira Cloud project snapshot for one requester."""
from contextlib import closing
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from botocore.exceptions import ClientError
from auth.transport import open_url
from storage import clients

MAX_BYTES = 2 * 1024 * 1024
PROJECT_KEY = re.compile(r'[A-Z][A-Z0-9_]{0,9}')
NUMERIC_ID = re.compile(r'[1-9][0-9]{0,18}')
SITE = re.compile(r'https://[a-z0-9][a-z0-9-]{0,62}\.atlassian\.net')
FIELDS = 'summary,description,updated,project'


def _get(token, url):
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
    with open_url(request) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError('Jira response too large')
    return json.loads(body)


def _cloud_id(value):
    try:
        if str(uuid.UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise ValueError('Invalid site')


def _site(token, cloud_id, scope='read:jira-work', product='Jira'):
    """The browse origin of a site this token was granted the scope for, or ValueError."""
    sites = _get(token, 'https://api.atlassian.com/oauth/token/accessible-resources')
    if not isinstance(sites, list):
        raise ValueError('Invalid site response')
    for site in sites:
        if isinstance(site, dict) and site.get('id') == cloud_id:
            if not isinstance(site.get('scopes'), list) or scope not in site['scopes'] or not isinstance(site.get('url'), str) or not SITE.fullmatch(site['url']):
                raise ValueError(product + ' site unavailable')
            return site['url']
    raise ValueError(product + ' site unavailable')


def _project(token, base, key):
    if not isinstance(key, str) or not PROJECT_KEY.fullmatch(key):
        raise ValueError('Invalid project')
    try:
        data = _get(token, f'{base}/rest/api/2/project/{key}')
    except urllib.error.HTTPError as error:
        if error.code == 404:  # Jira returns 404 both for a missing project and for one the requester cannot browse.
            raise ValueError('Project unavailable') from None
        raise
    if not isinstance(data, dict) or data.get('key') != key or not isinstance(data.get('id'), str) or not NUMERIC_ID.fullmatch(data['id']):
        raise ValueError('Invalid project')
    return data['id']


def _record(item, project_id, key, site):
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not NUMERIC_ID.fullmatch(item['id']) or not isinstance(item.get('key'), str) or not re.fullmatch(re.escape(key) + r'-[1-9][0-9]{0,9}', item['key']):
        raise ValueError('Invalid issue')
    fields = item.get('fields')
    if not isinstance(fields, dict) or not isinstance(fields.get('project'), dict) or fields['project'].get('id') != project_id:
        raise ValueError('Invalid issue')
    if not isinstance(fields.get('summary'), str) or not isinstance(fields.get('updated'), str) or not isinstance(fields.get('description'), (str, type(None))):
        raise ValueError('Invalid issue')
    return {'id': item['id'], 'key': item['key'], 'project_id': project_id, 'title': fields['summary'], 'body': fields.get('description') or '', 'url': f"{site}/browse/{item['key']}", 'updated_at': fields['updated']}


def _key(cloud_id, project_id):
    if not isinstance(project_id, str) or not NUMERIC_ID.fullmatch(project_id):
        raise ValueError('Invalid project')
    return f'private/jira/{_cloud_id(cloud_id)}/{project_id}.json'


def collect(token, cloud_id, key):
    base = 'https://api.atlassian.com/ex/jira/' + _cloud_id(cloud_id)
    site = _site(token, cloud_id)
    project_id = _project(token, base, key)
    records, seen, page_token, tokens = [], set(), None, set()
    for _ in range(10):
        params = {'jql': f'project = {project_id} ORDER BY id', 'fields': FIELDS, 'maxResults': '100'}
        if page_token is not None:
            params['nextPageToken'] = page_token
        data = _get(token, f'{base}/rest/api/2/search/jql?' + urllib.parse.urlencode(params))
        if not isinstance(data, dict) or not isinstance(data.get('issues'), list) or len(data['issues']) > 100:
            raise ValueError('Invalid issue page')
        for item in data['issues']:
            record = _record(item, project_id, key, site)
            if record['id'] in seen:
                raise ValueError('Repeated issue')
            seen.add(record['id'])
            records.append(record)
        page_token = data.get('nextPageToken')
        if page_token is None or data.get('isLast') is True:
            body = json.dumps({'visibility': 'private', 'cloud_id': cloud_id, 'project_id': project_id, 'records': records}, ensure_ascii=False).encode()
            if len(body) > MAX_BYTES:
                raise ValueError('Snapshot too large')
            s3, _ = clients()
            s3.put_object(Bucket='team-context-records', Key=_key(cloud_id, project_id), Body=body, ContentType='application/json')
            return len(records)
        if not isinstance(page_token, str) or not page_token or page_token in tokens:
            raise ValueError('Invalid issue page')
        tokens.add(page_token)
    raise ValueError('Collection exceeds 10 pages')


def _snapshot(cloud_id, project_id):
    s3, _ = clients()
    try:
        with closing(s3.get_object(Bucket='team-context-records', Key=_key(cloud_id, project_id))['Body']) as stream:
            body = stream.read(MAX_BYTES + 1)
    except ClientError as error:
        if error.response['Error']['Code'] == 'NoSuchKey':
            return []
        raise
    if len(body) > MAX_BYTES:
        raise ValueError('Snapshot too large')
    snapshot = json.loads(body)
    if not isinstance(snapshot, dict) or snapshot.get('visibility') != 'private' or snapshot.get('cloud_id') != cloud_id or snapshot.get('project_id') != project_id or not isinstance(snapshot.get('records'), list) or len(snapshot['records']) > 1000:
        raise ValueError('Invalid snapshot')
    for record in snapshot['records']:
        if not isinstance(record, dict) or not isinstance(record.get('id'), str) or not NUMERIC_ID.fullmatch(record['id']) or record.get('project_id') != project_id or not isinstance(record.get('title'), str) or not isinstance(record.get('body'), str):
            raise ValueError('Invalid snapshot')
    return snapshot['records']


def search(token, cloud_id, key, query):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError('Invalid search query')
    query = query.strip().casefold()
    base = 'https://api.atlassian.com/ex/jira/' + _cloud_id(cloud_id)
    site = _site(token, cloud_id)
    project_id = _project(token, base, key)
    results = []
    for record in _snapshot(cloud_id, project_id):
        if query not in (record['title'] + ' ' + record['body']).casefold():
            continue
        try:
            current = _get(token, f"{base}/rest/api/2/issue/{record['id']}?fields={FIELDS}")
        except urllib.error.HTTPError as error:
            if error.code == 404:  # Jira returns 404 both for a deleted issue and for one the requester cannot view.
                continue
            raise
        # An issue moved to another project, edited or no longer visible is not returned until the project is collected again.
        try:
            current = _record(current, project_id, key, site)
        except ValueError:
            continue
        if current == record:
            results.append(record)
            if len(results) == 30:
                return results
    return results
