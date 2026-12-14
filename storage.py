"""Persist collected records and synchronization status to AWS-compatible services."""
import hashlib
import json
import re
from local_aws import client
from source_verification import current, status


def clients():
    return client('s3'), client('dynamodb')


def _record_key(record_id):
    return hashlib.sha256(record_id.encode()).hexdigest() + '.json'


def _source_pattern(connection):
    match = re.fullmatch(r'(github|gitlab):([a-z0-9_.-]+(?:/[a-z0-9_.-]+)+)', connection)
    if not match or '..' in match.group(2):
        raise ValueError('Invalid public source')
    kind = 'pr' if match.group(1) == 'github' else 'mr'
    return re.compile(re.escape(connection + ':' + kind + ':') + r'[1-9][0-9]*')


def _source_keys(pattern):
    s3, _ = clients()
    keys = []
    for page in s3.get_paginator('list_objects_v2').paginate(Bucket='team-context-records'):
        for item in page.get('Contents', []):
            key = item['Key']
            if key.startswith('private/'):
                continue
            record = json.loads(s3.get_object(Bucket='team-context-records', Key=key)['Body'].read())
            if not isinstance(record, dict):
                continue
            record_id = record.get('id')
            if record.get('visibility') == 'public' and isinstance(record_id, str) and pattern.fullmatch(record_id) and key == _record_key(record_id):
                keys.append(key)
    return keys


def persist(connection, records):
    """Replace a public source's records; the count is written only after a complete run."""
    pattern = _source_pattern(connection)
    s3, dynamodb = clients()
    kept = set()
    for record in records:
        key = _record_key(record['id'])
        s3.put_object(Bucket='team-context-records', Key=key, Body=json.dumps(record, ensure_ascii=False).encode(), ContentType='application/json')
        kept.add(key)
    for key in _source_keys(pattern):
        if key not in kept:
            s3.delete_object(Bucket='team-context-records', Key=key)
    dynamodb.put_item(TableName='team-context-sync', Item={'connection_id': {'S': connection}, 'count': {'N': str(len(records))}})


def search(query):
    query = query.strip().casefold()
    if len(query) < 2 or len(query) > 100:
        raise ValueError('Search query must contain 2 to 100 characters')
    s3, _ = clients()
    results = []
    pages = s3.get_paginator('list_objects_v2').paginate(Bucket='team-context-records')
    for page in pages:
        for item in page.get('Contents', []):
            if item['Key'].startswith('private/'):
                continue
            body = s3.get_object(Bucket='team-context-records', Key=item['Key'])['Body'].read()
            record = json.loads(body)
            if record.get('visibility') != 'public':
                continue
            if query in (record.get('title', '') + ' ' + record.get('body', '')).casefold() and current(record):
                results.append(record)
                if len(results) == 30:
                    return results
    return results


def remove_public_source(connection):
    keys = _source_keys(_source_pattern(connection))
    s3, db = clients()
    for key in keys:
        s3.delete_object(Bucket='team-context-records', Key=key)
    db.delete_item(TableName='team-context-sync', Key={'connection_id': {'S': connection}})
    return len(keys)


def cleanup_unavailable():
    s3, _ = clients()
    candidates = []
    for page in s3.get_paginator('list_objects_v2').paginate(Bucket='team-context-records'):
        for item in page.get('Contents', []):
            key = item['Key']
            if key.startswith('private/'):
                continue
            record = json.loads(s3.get_object(Bucket='team-context-records', Key=key)['Body'].read())
            record_id = record.get('id')
            if record.get('visibility') != 'public' or not isinstance(record_id, str):
                continue
            if key != _record_key(record_id):
                continue
            if status(record) == 'unavailable':
                candidates.append(key)
    for key in candidates:
        s3.delete_object(Bucket='team-context-records', Key=key)
    return len(candidates)


def list_public_sources():
    _, db = clients()
    results = []
    pages = db.get_paginator('scan').paginate(
        TableName='team-context-sync',
        ProjectionExpression='#connection, #count',
        ExpressionAttributeNames={'#connection': 'connection_id', '#count': 'count'},
    )
    for page in pages:
        for item in page.get('Items', []):
            connection = item.get('connection_id', {}).get('S', '')
            if not isinstance(connection, str):
                continue
            github = re.fullmatch(r'github:([a-z0-9_.-]+/[a-z0-9_.-]+)', connection)
            gitlab = re.fullmatch(r'gitlab:([a-z0-9_.-]+(?:/[a-z0-9_.-]+)+)', connection)
            match = github or gitlab
            if not match or '..' in match.group(1):
                continue
            try:
                count = int(item['count']['N'])
            except (KeyError, TypeError, ValueError):
                continue
            if count < 0:
                continue
            results.append({'connector': 'github' if github else 'gitlab', 'source': match.group(1), 'count': count})
    return sorted(results, key=lambda item: (item['connector'], item['source']))
