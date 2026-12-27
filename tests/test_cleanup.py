import hashlib
import io
import json
from unittest.mock import Mock, patch
import pytest
import storage


def states(*values):
    def report(records, stored_ids):
        assert stored_ids == [record['id'] for record in records]
        for record, value in zip(records, values, strict=True):
            if isinstance(value, Exception):
                raise value
            yield record, value
    return report


def key(identifier): return hashlib.sha256(identifier.encode()).hexdigest() + '.json'


def backend(records):
    s3, db = Mock(), Mock()
    objects = {key(r['id']): r for r in records}
    s3.get_paginator.return_value.paginate.return_value = [{'Contents': [{'Key': k} for k in objects]}]
    s3.get_object.side_effect = lambda Bucket, Key: {'Body': io.BytesIO(json.dumps(objects[Key]).encode())}
    return s3, db


def test_cleanup_removes_only_unavailable_public_records():
    records = [{'id': 'github:a/b:pr:1', 'visibility': 'public'}, {'id': 'github:a/b:pr:2', 'visibility': 'public'}, {'id': 'github:a/b:pr:3', 'visibility': 'private'}, {'id': 'github:a/b:pr:4', 'visibility': 'public'}]
    s3, db = backend(records)
    with patch('storage.clients', return_value=(s3, db)), patch('storage.statuses', side_effect=states('unavailable', 'changed', 'current')):
        assert storage.cleanup_unavailable() == 1
    s3.delete_object.assert_called_once_with(Bucket='team-context-records', Key=key(records[0]['id']))
    db.delete_item.assert_not_called()


def test_failed_verification_keeps_the_deletions_already_confirmed():
    records = [{'id': 'github:a/b:pr:1', 'visibility': 'public'}, {'id': 'github:a/b:pr:2', 'visibility': 'public'}]
    s3, db = backend(records)
    with patch('storage.clients', return_value=(s3, db)), patch('storage.statuses', side_effect=states('unavailable', OSError('rate limited'))):
        with pytest.raises(OSError): storage.cleanup_unavailable()
    s3.delete_object.assert_called_once_with(Bucket='team-context-records', Key=key(records[0]['id']))


def test_corrupt_or_unsupported_records_are_not_deleted():
    records = [{'id': 'linear:one', 'visibility': 'public'}]
    s3, db = backend(records)
    s3.get_paginator.return_value.paginate.return_value[0]['Contents'].append({'Key': 'forged'})
    original = s3.get_object.side_effect
    s3.get_object.side_effect = lambda Bucket, Key: {'Body': io.BytesIO(b'{"id":"github:a/b:pr:1","visibility":"public"}')} if Key == 'forged' else original(Bucket, Key)
    with patch('storage.clients', return_value=(s3, db)), patch('storage.statuses', side_effect=states('invalid')):
        assert storage.cleanup_unavailable() == 0
    s3.delete_object.assert_not_called()


def test_empty_bucket():
    s3 = Mock()
    s3.get_paginator.return_value.paginate.return_value = [{}]
    with patch('storage.clients', return_value=(s3, Mock())):
        assert storage.cleanup_unavailable() == 0
    s3.delete_object.assert_not_called()


def test_cleanup_delete_failure_reports_partial_result_and_allows_retry():
    records = [{'id': 'github:a/b:pr:1', 'visibility': 'public'}, {'id': 'github:a/b:pr:2', 'visibility': 'public'}]
    s3, db = backend(records)
    s3.delete_object.side_effect = [None, OSError('unavailable')]
    with patch('storage.clients', return_value=(s3, db)), patch('storage.statuses', side_effect=states('unavailable', 'unavailable')):
        with pytest.raises(OSError): storage.cleanup_unavailable()
    assert s3.delete_object.call_count == 2
    remaining, db = backend(records[1:])
    with patch('storage.clients', return_value=(remaining, db)), patch('storage.statuses', side_effect=states('unavailable')):
        assert storage.cleanup_unavailable() == 1
