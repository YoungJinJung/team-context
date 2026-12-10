"""Export one private snapshot to the COA document source bucket (issue #73).

Each pull request or merge request becomes one Markdown document at
``team-context/v1/{provider}/{scope_id}/{number}/{digest}.md``, the key the COA
private-source gate parses. ``digest`` is ``content_digest`` of the record, so a
changed item lands under a new key and its previous document is deleted.
"""
from contextlib import closing
import argparse
import json
import re

import boto3

from auth.source_provenance import content_digest
from storage import clients

MAX_BYTES = 2 * 1024 * 1024
# Matches the gate's `[1-9][0-9]{0,17}`: larger IDs could never be proven.
MAX_ID = 10 ** 18
BUCKET = re.compile(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]')
FIELDS = {'github': ('repository_id', 'number'), 'gitlab': ('project_id', 'iid')}


def _id(value):
    return type(value) is int and 0 < value < MAX_ID


def _records(provider, scope_id):
    scope_field, number_field = FIELDS[provider]
    s3, _ = clients()
    with closing(s3.get_object(Bucket='team-context-records', Key=f'private/{provider}/{scope_id}.json')['Body']) as stream:
        body = stream.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError('Snapshot too large')
    snapshot = json.loads(body)
    if not isinstance(snapshot, dict) or set(snapshot) != {'visibility', scope_field, 'records'} or snapshot['visibility'] != 'private' or snapshot[scope_field] != scope_id or type(snapshot[scope_field]) is not int or not isinstance(snapshot['records'], list) or len(snapshot['records']) > 1000:
        raise ValueError('Invalid snapshot')
    keys, seen = {}, set()
    for record in snapshot['records']:
        if not isinstance(record, dict) or set(record) != {number_field, scope_field, 'title', 'url', 'updated_at', 'body'} or not _id(record[number_field]) or type(record[scope_field]) is not int or record[scope_field] != scope_id or not all(isinstance(record[field], str) for field in ('title', 'url', 'updated_at', 'body')) or record[number_field] in seen:
            raise ValueError('Invalid snapshot')
        seen.add(record[number_field])
        keys[f'team-context/v1/{provider}/{scope_id}/{record[number_field]}/{content_digest(record)}.md'] = record
    return keys


def _document(record):
    return f"# {record['title']}\n\n{record['url']}\n\nUpdated: {record['updated_at']}\n\n{record['body']}\n".encode()


def _prefix(provider, scope_id, bucket):
    if provider not in FIELDS or not _id(scope_id) or not isinstance(bucket, str) or not BUCKET.fullmatch(bucket) or '..' in bucket:
        raise ValueError('Invalid export target')
    # The trailing slash keeps scope 12 from matching scope 123.
    return f'team-context/v1/{provider}/{scope_id}/'


def _existing(s3, bucket, prefix):
    return {item['Key'] for page in s3.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix=prefix) for item in page.get('Contents', [])}


def export(provider, scope_id, bucket, documents=None):
    """Make the bucket's documents for one repository or project match its snapshot.

    The snapshot is read from the team-context store; the documents go to the COA
    bucket through ``documents``, by default S3 from the standard AWS credentials.
    """
    prefix = _prefix(provider, scope_id, bucket)
    wanted = _records(provider, scope_id)
    s3 = documents or boto3.client('s3')
    existing = _existing(s3, bucket, prefix)
    written = 0
    for key, record in wanted.items():
        if key not in existing:
            s3.put_object(Bucket=bucket, Key=key, Body=_document(record), ContentType='text/markdown; charset=utf-8')
            written += 1
    # Write before deleting so an interrupted run never drops a current item.
    stale = sorted(existing - set(wanted))
    for key in stale:
        s3.delete_object(Bucket=bucket, Key=key)
    return {'written': written, 'deleted': len(stale), 'documents': len(wanted)}


def withdraw(provider, scope_id, bucket, documents=None):
    """Delete every document of one repository or project without reading its snapshot.

    Use it when access is revoked or the snapshot was removed. It does not
    consult the provider, so a provider outage cannot trigger or block it.
    """
    prefix = _prefix(provider, scope_id, bucket)
    s3 = documents or boto3.client('s3')
    existing = sorted(_existing(s3, bucket, prefix))
    for key in existing:
        s3.delete_object(Bucket=bucket, Key=key)
    return {'deleted': len(existing)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Export a private snapshot to the COA document source bucket.')
    parser.add_argument('provider', choices=sorted(FIELDS))
    parser.add_argument('scope_id', type=int)
    parser.add_argument('bucket')
    parser.add_argument('--withdraw', action='store_true', help='delete every exported document of this repository or project')
    args = vars(parser.parse_args())
    print(json.dumps((withdraw if args.pop('withdraw') else export)(**args)))
