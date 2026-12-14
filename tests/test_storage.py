import hashlib
import io
import json
from unittest.mock import Mock, patch
from botocore.exceptions import ClientError
import pytest
import init_local
import storage


def test_clients_use_emulator_factory():
    with patch('storage.client') as client:
        storage.clients()
    assert [call.args[0] for call in client.call_args_list] == ['s3', 'dynamodb']


def key(identifier): return hashlib.sha256(identifier.encode()).hexdigest() + '.json'


def store(objects):
    """A fake bucket whose listing reflects writes and deletions made during the run."""
    s3, db = Mock(), Mock()
    s3.get_paginator.return_value.paginate.side_effect = lambda Bucket: [{'Contents': [{'Key': k} for k in list(objects)]}]
    s3.get_object.side_effect = lambda Bucket, Key: {'Body': io.BytesIO(objects[Key])}
    s3.put_object.side_effect = lambda Bucket, Key, Body, ContentType: objects.__setitem__(Key, Body)
    s3.delete_object.side_effect = lambda Bucket, Key: objects.pop(Key)
    return s3, db


def stored(*records): return {key(r['id']): json.dumps(r).encode() for r in records}


def test_persist_writes_records_before_status():
    objects = {}
    s3, db = store(objects)
    record = {'id': 'github:a/b:pr:1', 'title': '한글'}
    with patch('storage.clients', return_value=(s3, db)):
        storage.persist('github:a/b', [record])
    args = s3.put_object.call_args.kwargs
    assert args['Bucket'] == 'team-context-records'
    assert args['Key'] == key(record['id'])
    assert json.loads(args['Body']) == record
    assert '한글' in args['Body'].decode()
    assert args['ContentType'] == 'application/json'
    s3.get_paginator.assert_called_once_with('list_objects_v2')
    s3.delete_object.assert_not_called()
    db.put_item.assert_called_once_with(TableName='team-context-sync', Item={'connection_id': {'S': 'github:a/b'}, 'count': {'N': '1'}})


def test_persist_does_not_advance_after_failed_write():
    s3, db = store({})
    s3.put_object.side_effect = OSError('failed')
    with patch('storage.clients', return_value=(s3, db)):
        with pytest.raises(OSError): storage.persist('github:a/b', [{'id': 'github:a/b:pr:1'}])
    s3.delete_object.assert_not_called()
    db.put_item.assert_not_called()


def test_persist_removes_records_no_longer_in_the_source():
    old = [{'id': f'github:a/b:pr:{n}', 'visibility': 'public', 'title': 'old'} for n in (1, 2, 3)]
    others = [
        {'id': 'github:a/b2:pr:2', 'visibility': 'public'},
        {'id': 'gitlab:a/b:mr:2', 'visibility': 'public'},
        {'id': 'github:a/b:pr:9', 'visibility': 'private'},
    ]
    forged = {'id': 'github:a/b:pr:8', 'visibility': 'public'}
    objects = {'private/github/1.json': b'not json', key('github:a/b:pr:7'): b'[]', 'forged.json': json.dumps(forged).encode()}
    objects.update(stored(*old, *others))
    s3, db = store(objects)
    fresh = [{'id': 'github:a/b:pr:1', 'visibility': 'public', 'title': 'new'}, {'id': 'github:a/b:pr:4', 'visibility': 'public'}]
    with patch('storage.clients', return_value=(s3, db)):
        storage.persist('github:a/b', fresh)
    assert sorted(objects) == sorted([*stored(*fresh, *others), 'private/github/1.json', 'forged.json', key('github:a/b:pr:7')])
    assert json.loads(objects[key('github:a/b:pr:1')])['title'] == 'new'
    assert [call.kwargs for call in s3.delete_object.call_args_list] == [{'Bucket': 'team-context-records', 'Key': key(old[i]['id'])} for i in (1, 2)]
    assert all(call.kwargs['Bucket'] == 'team-context-records' for call in s3.get_object.call_args_list)
    db.put_item.assert_called_once_with(TableName='team-context-sync', Item={'connection_id': {'S': 'github:a/b'}, 'count': {'N': '2'}})


def test_persist_gitlab_source_prunes_merge_requests():
    objects = stored({'id': 'gitlab:g/sub/p:mr:5', 'visibility': 'public'}, {'id': 'gitlab:g/sub/p:pr:5', 'visibility': 'public'})
    s3, db = store(objects)
    with patch('storage.clients', return_value=(s3, db)):
        storage.persist('gitlab:g/sub/p', [])
    assert list(objects) == [key('gitlab:g/sub/p:pr:5')]


def test_interrupted_prune_keeps_status_and_a_repeated_run_finishes():
    objects = stored(*({'id': f'github:a/b:pr:{n}', 'visibility': 'public'} for n in (1, 2, 3)))
    s3, db = store(objects)
    delete = s3.delete_object.side_effect
    s3.delete_object.side_effect = OSError('failed')
    fresh = [{'id': 'github:a/b:pr:1', 'visibility': 'public'}]
    with patch('storage.clients', return_value=(s3, db)):
        with pytest.raises(OSError): storage.persist('github:a/b', fresh)
        db.put_item.assert_not_called()
        s3.delete_object.side_effect = delete
        storage.persist('github:a/b', fresh)
        storage.persist('github:a/b', fresh)
    assert list(objects) == [key('github:a/b:pr:1')]
    assert db.put_item.call_count == 2


def test_persist_rejects_invalid_source_before_writing():
    for connection in ('search:test', 'github:a', 'github:A/b', 'github:a/..', 'gitlab:a/b/'):
        s3, db = store({})
        with patch('storage.clients', return_value=(s3, db)):
            with pytest.raises(ValueError, match='Invalid public source'):
                storage.persist(connection, [{'id': connection + ':pr:1'}])
        s3.put_object.assert_not_called()
        db.put_item.assert_not_called()


def test_initialize_existing():
    s3, db = Mock(), Mock()
    with patch('init_local.clients', return_value=(s3, db)):
        init_local.initialize()
    s3.head_bucket.assert_called_once_with(Bucket='team-context-records')
    db.describe_table.assert_called_once_with(TableName='team-context-sync')
    s3.create_bucket.assert_not_called()
    db.create_table.assert_not_called()


def test_initialize_creates_missing():
    s3, db = Mock(), Mock()
    s3.head_bucket.side_effect = ClientError({'Error': {'Code': '404'}}, 'HeadBucket')
    class Missing(Exception): pass
    db.exceptions.ResourceNotFoundException = Missing
    db.describe_table.side_effect = Missing()
    with patch('init_local.clients', return_value=(s3, db)):
        init_local.initialize()
    s3.create_bucket.assert_called_once_with(Bucket='team-context-records')
    db.create_table.assert_called_once_with(TableName='team-context-sync', KeySchema=[{'AttributeName': 'connection_id', 'KeyType': 'HASH'}], AttributeDefinitions=[{'AttributeName': 'connection_id', 'AttributeType': 'S'}], BillingMode='PAY_PER_REQUEST')
    db.get_waiter.assert_called_once_with('table_exists')
    db.get_waiter.return_value.wait.assert_called_once_with(TableName='team-context-sync')


def test_initialize_propagates_permission_error():
    s3, db = Mock(), Mock()
    s3.head_bucket.side_effect = ClientError({'Error': {'Code': '403'}}, 'HeadBucket')
    with patch('init_local.clients', return_value=(s3, db)):
        try:
            init_local.initialize()
            assert False
        except ClientError as e:
            assert e.response['Error']['Code'] == '403'


def test_zero_records_updates_count():
    s3, db = store({})
    with patch('storage.clients', return_value=(s3, db)):
        storage.persist('github:a/b', [])
    s3.put_object.assert_not_called()
    assert db.put_item.call_args.kwargs['Item']['count'] == {'N': '0'}


def test_initialize_accepts_missing_bucket_codes():
    for code in ('404', 'NoSuchBucket', 'NotFound'):
        s3, db = Mock(), Mock()
        s3.head_bucket.side_effect = ClientError({'Error': {'Code': code}}, 'HeadBucket')
        with patch('init_local.clients', return_value=(s3, db)):
            init_local.initialize()
        s3.create_bucket.assert_called_once_with(Bucket='team-context-records')
