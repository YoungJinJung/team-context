"""Inspect or remove local GitHub and GitLab private snapshots as a local operator."""
import argparse
import re
from datetime import datetime, timedelta, timezone

from botocore.exceptions import ClientError

from auth import hosts, source_files
from auth.gitlab_private import _key as gitlab_key
from auth.github_private import _key as github_key
from storage import clients

BUCKET = 'team-context-records'


def project_id(value):
    if not re.fullmatch(r'[1-9][0-9]{0,18}', value):
        raise argparse.ArgumentTypeError('Project ID must be a positive integer')
    return int(value)


def _provider(value):
    if value not in ('gitlab', 'github'):
        raise ValueError('Invalid provider')
    return value


def _snapshots(s3, provider):
    prefix = hosts.snapshot_prefix(provider)
    pattern = re.compile(re.escape(prefix) + r'(?:files/)?([1-9][0-9]{0,18})\.json')
    pages = s3.get_paginator('list_objects_v2').paginate(Bucket=BUCKET, Prefix=prefix)
    for page in pages:
        for item in page.get('Contents', []):
            match = pattern.fullmatch(item['Key'])
            if match:
                yield int(match.group(1)), item


def list_ids(provider='gitlab'):
    provider = _provider(provider)
    s3, _ = clients()
    return sorted({identifier for identifier, _ in _snapshots(s3, provider)})


def prune(older_than_days, provider, *, confirm=False):
    provider = _provider(provider)
    if type(older_than_days) is not int or not 1 <= older_than_days <= 36500:
        raise ValueError('Retention must be between 1 and 36500 days')
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
    s3, _ = clients()
    candidates = sorted(
        (identifier, item['Key'], item['ETag'])
        for identifier, item in _snapshots(s3, provider)
        if item['LastModified'] < cutoff
    )
    for identifier, key, etag in candidates:
        if not confirm:
            print(identifier)
            continue
        try:
            s3.delete_object(Bucket=BUCKET, Key=key, IfMatch=etag)
        except ClientError as error:
            if error.response['ResponseMetadata']['HTTPStatusCode'] not in (409, 412):
                raise
            print(f'Skipped {identifier}: snapshot changed.')
        else:
            print(f'Removal requested for {identifier}.')


def remove(identifier, provider='gitlab'):
    provider = _provider(provider)
    keys = ((gitlab_key if provider == 'gitlab' else github_key)(identifier), source_files.key(provider, identifier))
    s3, _ = clients()
    for key in keys:
        s3.delete_object(Bucket=BUCKET, Key=key)


def retention_days(value):
    if not re.fullmatch(r'[1-9][0-9]{0,4}', value) or int(value) > 36500:
        raise argparse.ArgumentTypeError('Retention must be between 1 and 36500 days')
    return int(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Manage local GitHub and GitLab private snapshots.')
    commands = parser.add_subparsers(dest='action', required=True)
    listing = commands.add_parser('list', help='List local project or repository IDs.')
    listing.add_argument('--provider', choices=('gitlab', 'github'), default='gitlab')
    delete = commands.add_parser('remove', help='Remove a local private snapshot.')
    delete.add_argument('project_id', type=project_id)
    delete.add_argument('--provider', choices=('gitlab', 'github'), default='gitlab')
    delete.add_argument('--confirm', action='store_true', required=True, help='Confirm removal of this local snapshot.')
    cleanup = commands.add_parser('prune', help='Preview or remove expired local snapshots.')
    cleanup.add_argument('--provider', choices=('gitlab', 'github'), required=True)
    cleanup.add_argument('--older-than-days', type=retention_days, required=True)
    cleanup.add_argument('--confirm', action='store_true', help='Apply removal after stopping snapshot writers.')
    args = parser.parse_args(argv)
    if args.action == 'list':
        for identifier in list_ids(args.provider):
            print(identifier)
    elif args.action == 'prune':
        prune(args.older_than_days, args.provider, confirm=args.confirm)
    else:
        remove(args.project_id, args.provider)
        print('Local snapshot removal requested.')


if __name__ == '__main__':
    main()
