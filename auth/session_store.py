"""Local-only, hashed browser-session references in DynamoDB."""
import hashlib
import re
import time
from storage import clients
from auth import hosts
from auth.providers import PROVIDERS

KEY = re.compile(r'session:(?:[a-z][a-z0-9-]*:)?[0-9a-f]{64}')


def _key(session, namespace=None):
    if namespace not in {provider.namespace for provider in PROVIDERS.values()}:
        raise ValueError('Invalid namespace')
    if not isinstance(session, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', session):
        return None
    if namespace in hosts.DEFAULTS and not hosts.is_default(namespace):
        # A credential belongs to the host that issued it, so another configured host never finds it.
        session = hosts.host(namespace) + ':' + session
    prefix = 'session:' if namespace is None else 'session:' + namespace + ':'
    return prefix + hashlib.sha256(session.encode()).hexdigest()


def put(session, secret_id, namespace=None):
    key = _key(session, namespace)
    if key is None:
        raise ValueError('Invalid session')
    _, db = clients()
    db.put_item(TableName='team-context-sync', Item={'connection_id': {'S': key}, 'secret_id': {'S': secret_id}, 'expires_at': {'N': str(int(time.time()) + 2592000)}})


def get(session, namespace=None):
    key = _key(session, namespace)
    if key is None:
        return None
    _, db = clients()
    item = db.get_item(TableName='team-context-sync', Key={'connection_id': {'S': key}}, ConsistentRead=True).get('Item')
    if not item or int(item['expires_at']['N']) <= time.time():
        return None
    return item['secret_id']['S']


def remove(session, namespace=None):
    key = _key(session, namespace)
    if key is None:
        raise ValueError('Invalid session')
    _, db = clients()
    db.delete_item(TableName='team-context-sync', Key={'connection_id': {'S': key}})


def expired(now):
    """Yield (key, secret_id) for every session reference that expired at or before now."""
    _, db = clients()
    pages = db.get_paginator('scan').paginate(TableName='team-context-sync', FilterExpression='begins_with(connection_id, :prefix) AND expires_at <= :now', ExpressionAttributeValues={':prefix': {'S': 'session:'}, ':now': {'N': str(int(now))}}, ProjectionExpression='connection_id, secret_id', ConsistentRead=True)
    for page in pages:
        for item in page.get('Items', []):
            if KEY.fullmatch(item['connection_id']['S']) and 'secret_id' in item:
                yield item['connection_id']['S'], item['secret_id']['S']


def drop(key):
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError('Invalid session key')
    _, db = clients()
    db.delete_item(TableName='team-context-sync', Key={'connection_id': {'S': key}})
