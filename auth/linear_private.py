"""Collect and revalidate a private Linear team snapshot for one requester."""
from contextlib import closing
import json
import re
import urllib.parse

from botocore.exceptions import ClientError
from auth.linear_preview import MAX_BYTES, _query, valid_team_id
from storage import clients

FIELDS = 'id identifier title url updatedAt description team { id }'
ACCESS_QUERY = 'query Access($teamId: String!) { team(id: $teamId) { id } }'
PAGE_QUERY = 'query Page($teamId: String!, $after: String) { team(id: $teamId) { id issues(first: 100, after: $after) { nodes { ' + FIELDS + ' } pageInfo { hasNextPage endCursor } } } }'
CURRENT_QUERY = 'query Current($teamId: ID!, $ids: [ID!]!) { issues(first: 50, filter: { team: { id: { eq: $teamId } }, id: { in: $ids } }) { nodes { ' + FIELDS + ' } } }'
IDENTIFIER = re.compile(r'[A-Z0-9]{1,16}-[1-9][0-9]{0,9}')


def _record(item, team_id):
    if not isinstance(item, dict) or not isinstance(item.get('team'), dict) or item['team'].get('id') != team_id:
        raise ValueError('Invalid issue')
    try:
        valid_team_id(item.get('id'))
    except ValueError:
        raise ValueError('Invalid issue') from None
    if not all(isinstance(item.get(field), str) for field in ('identifier', 'title', 'url', 'updatedAt')) or not IDENTIFIER.fullmatch(item['identifier']) or not isinstance(item.get('description', 0), (str, type(None))):
        raise ValueError('Invalid issue')
    url = urllib.parse.urlsplit(item['url'])
    parts = url.path.split('/')
    if url.scheme != 'https' or url.netloc != 'linear.app' or url.query or url.fragment or len(parts) not in (4, 5) or not parts[1] or parts[2] != 'issue' or parts[3] != item['identifier'] or url.geturl() != item['url']:
        raise ValueError('Invalid issue URL')
    return {'id': item['id'], 'identifier': item['identifier'], 'team_id': team_id, 'title': item['title'], 'url': item['url'], 'updated_at': item['updatedAt'], 'body': item['description'] or ''}


def _key(team_id):
    return f'private/linear/{valid_team_id(team_id)}.json'


def _require_team(data, team_id):
    team = data.get('team')
    if not isinstance(team, dict) or team.get('id') != team_id:
        raise ValueError('Team unavailable')
    return team


def collect(token, team_id):
    key = _key(team_id)
    records, seen, cursor = [], set(), None
    for _ in range(10):
        issues = _require_team(_query(token, PAGE_QUERY, {'teamId': team_id, 'after': cursor}), team_id).get('issues')
        if not isinstance(issues, dict) or not isinstance(issues.get('nodes'), list) or len(issues['nodes']) > 100 or not isinstance(issues.get('pageInfo'), dict):
            raise ValueError('Invalid issue page')
        for item in issues['nodes']:
            record = _record(item, team_id)
            if record['id'] in seen:
                raise ValueError('Repeated issue')
            seen.add(record['id'])
            records.append(record)
        if issues['pageInfo'].get('hasNextPage') is False:
            body = json.dumps({'visibility': 'private', 'team_id': team_id, 'records': records}, ensure_ascii=False).encode()
            if len(body) > MAX_BYTES:
                raise ValueError('Snapshot too large')
            s3, _ = clients()
            s3.put_object(Bucket='team-context-records', Key=key, Body=body, ContentType='application/json')
            return len(records)
        cursor = issues['pageInfo'].get('endCursor')
        if issues['pageInfo'].get('hasNextPage') is not True or not isinstance(cursor, str) or not cursor:
            raise ValueError('Invalid issue page')
    raise ValueError('Collection exceeds 10 pages')


def _snapshot(team_id):
    s3, _ = clients()
    try:
        with closing(s3.get_object(Bucket='team-context-records', Key=_key(team_id))['Body']) as stream:
            body = stream.read(MAX_BYTES + 1)
    except ClientError as error:
        if error.response['Error']['Code'] == 'NoSuchKey':
            return []
        raise
    if len(body) > MAX_BYTES:
        raise ValueError('Snapshot too large')
    snapshot = json.loads(body)
    if not isinstance(snapshot, dict) or snapshot.get('visibility') != 'private' or snapshot.get('team_id') != team_id or not isinstance(snapshot.get('records'), list) or len(snapshot['records']) > 1000:
        raise ValueError('Invalid snapshot')
    for record in snapshot['records']:
        if not isinstance(record, dict) or not isinstance(record.get('id'), str) or record.get('team_id') != team_id or not isinstance(record.get('title'), str) or not isinstance(record.get('body'), str):
            raise ValueError('Invalid snapshot')
    return snapshot['records']


def search(token, team_id, query):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError('Invalid search query')
    query = query.strip().casefold()
    valid_team_id(team_id)
    _require_team(_query(token, ACCESS_QUERY, {'teamId': team_id}), team_id)
    matches = [record for record in _snapshot(team_id) if query in (record['title'] + ' ' + record['body']).casefold()]
    results = []
    for start in range(0, len(matches), 50):
        batch = matches[start:start + 50]
        issues = _query(token, CURRENT_QUERY, {'teamId': team_id, 'ids': [record['id'] for record in batch]}).get('issues')
        if not isinstance(issues, dict) or not isinstance(issues.get('nodes'), list) or len(issues['nodes']) > len(batch):
            raise ValueError('Invalid issue page')
        current = {record['id']: record for record in (_record(item, team_id) for item in issues['nodes'])}
        for record in batch:
            # An issue that was deleted, moved, hidden from this user or edited since collection is not returned.
            if current.get(record['id']) == record:
                results.append(record)
                if len(results) == 30:
                    return results
    return results
