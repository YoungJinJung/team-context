import io
import json
from unittest.mock import Mock, call, patch

import pytest

from auth import coa_export
from auth.source_provenance import content_digest

GITHUB = {'number': 7, 'repository_id': 42, 'title': 'Fix', 'url': 'https://github.com/o/r/pull/7', 'updated_at': '2026-12-01T00:00:00Z', 'body': 'Details'}
GITLAB = {'iid': 3, 'project_id': 9, 'title': 'MR', 'url': 'https://gitlab.com/g/p/-/merge_requests/3', 'updated_at': '2026-12-02T00:00:00Z', 'body': ''}


def key(provider, scope_id, number, record):
    return f'team-context/v1/{provider}/{scope_id}/{number}/{content_digest(record)}.md'


def storage(snapshot, existing=(), raw=None):
    s3 = Mock()
    s3.get_object.return_value = {'Body': io.BytesIO(raw if raw is not None else json.dumps(snapshot).encode())}
    s3.get_paginator.return_value.paginate.return_value = [{'Contents': [{'Key': k} for k in existing]}, {}]
    return s3


def run(s3, provider='github', scope_id=42, bucket='coa-docs'):
    with patch('auth.coa_export.clients', return_value=(s3, Mock())), patch('auth.coa_export.boto3.client') as client:
        result = coa_export.export(provider, scope_id, bucket, documents=s3)
    client.assert_not_called()
    return result


def snapshot(records, provider='github', scope_id=42):
    return {'visibility': 'private', coa_export.FIELDS[provider][0]: scope_id, 'records': records}


def test_writes_one_markdown_document_per_pull_request():
    other = {**GITHUB, 'number': 8, 'body': 'Other'}
    s3 = storage(snapshot([GITHUB, other]))
    assert run(s3) == {'written': 2, 'deleted': 0, 'documents': 2}
    s3.get_object.assert_called_once_with(Bucket='team-context-records', Key='private/github/42.json')
    s3.get_paginator.assert_called_once_with('list_objects_v2')
    s3.get_paginator.return_value.paginate.assert_called_once_with(Bucket='coa-docs', Prefix='team-context/v1/github/42/')
    assert s3.put_object.call_args_list == [
        call(Bucket='coa-docs', Key=key('github', 42, 7, GITHUB), ContentType='text/markdown; charset=utf-8',
             Body=b'# Fix\n\nhttps://github.com/o/r/pull/7\n\nUpdated: 2026-12-01T00:00:00Z\n\nDetails\n'),
        call(Bucket='coa-docs', Key=key('github', 42, 8, other), ContentType='text/markdown; charset=utf-8',
             Body=b'# Fix\n\nhttps://github.com/o/r/pull/7\n\nUpdated: 2026-12-01T00:00:00Z\n\nOther\n'),
    ]
    s3.delete_object.assert_not_called()


def test_gitlab_keys_use_project_and_iid():
    s3 = storage(snapshot([GITLAB], 'gitlab', 9))
    assert run(s3, 'gitlab', 9) == {'written': 1, 'deleted': 0, 'documents': 1}
    s3.get_object.assert_called_once_with(Bucket='team-context-records', Key='private/gitlab/9.json')
    assert s3.put_object.call_args.kwargs['Key'] == key('gitlab', 9, 3, GITLAB)
    assert key('gitlab', 9, 3, GITLAB).startswith('team-context/v1/gitlab/9/3/')


def test_changed_item_is_rewritten_and_old_documents_deleted():
    old = {**GITHUB, 'title': 'Old'}
    current = key('github', 42, 7, GITHUB)
    stale = [key('github', 42, 7, old), key('github', 42, 99, {**GITHUB, 'number': 99}), 'team-context/v1/github/42/notes.txt']
    s3 = storage(snapshot([GITHUB]), [current, *stale][::-1])
    calls = Mock()
    s3.put_object.side_effect = lambda **kwargs: calls.put(kwargs['Key'])
    s3.delete_object.side_effect = lambda **kwargs: calls.delete(kwargs['Key'])
    assert run(s3) == {'written': 0, 'deleted': 3, 'documents': 1}
    assert calls.mock_calls == [call.delete(k) for k in sorted(stale)]
    s3.put_object.reset_mock()
    s3.get_object.return_value = {'Body': io.BytesIO(json.dumps(snapshot([old])).encode())}
    s3.get_paginator.return_value.paginate.return_value = [{'Contents': [{'Key': current}]}]
    calls.reset_mock()
    assert run(s3) == {'written': 1, 'deleted': 1, 'documents': 1}
    assert calls.mock_calls == [call.put(stale[0]), call.delete(current)]


def test_empty_snapshot_deletes_every_document():
    existing = [key('github', 42, 7, GITHUB)]
    s3 = storage(snapshot([]), existing)
    assert run(s3) == {'written': 0, 'deleted': 1, 'documents': 0}
    s3.delete_object.assert_called_once_with(Bucket='coa-docs', Key=existing[0])
    s3.put_object.assert_not_called()


@pytest.mark.parametrize('provider,scope_id,bucket', [
    ('linear', 42, 'coa-docs'), ('github', 0, 'coa-docs'), ('github', -1, 'coa-docs'), ('github', True, 'coa-docs'),
    ('github', '42', 'coa-docs'), ('github', 10 ** 18, 'coa-docs'), ('github', 42, 'Coa-docs'), ('github', 42, 'ab'),
    ('github', 42, 'a' * 64), ('github', 42, 'coa..docs'), ('github', 42, '-coa'), ('github', 42, 'coa/docs'), ('github', 42, None),
])
def test_invalid_target_rejected_before_storage(provider, scope_id, bucket):
    with patch('auth.coa_export.clients') as clients:
        with pytest.raises(ValueError, match='^Invalid export target$'):
            coa_export.export(provider, scope_id, bucket)
    clients.assert_not_called()


def test_target_boundaries():
    assert run(storage(snapshot([], scope_id=10 ** 18 - 1)), scope_id=10 ** 18 - 1)['documents'] == 0
    assert run(storage(snapshot([])), bucket='a.b')['documents'] == 0
    assert run(storage(snapshot([])), bucket='a' * 63)['documents'] == 0


@pytest.mark.parametrize('data', [
    [], {'visibility': 'public', 'repository_id': 42, 'records': []}, {'visibility': 'private', 'repository_id': 43, 'records': []},
    {'visibility': 'private', 'repository_id': 42.0, 'records': []}, {'visibility': 'private', 'project_id': 42, 'records': []},
    {'visibility': 'private', 'repository_id': 42, 'records': {}}, {'visibility': 'private', 'repository_id': 42, 'records': [], 'extra': 1},
    {'visibility': 'private', 'repository_id': 42, 'records': [{**GITHUB, 'number': n} for n in range(1, 1002)]},
    snapshot([{**GITHUB, 'number': 0}]), snapshot([{**GITHUB, 'number': True}]), snapshot([{**GITHUB, 'number': 10 ** 18}]),
    snapshot([{**GITHUB, 'repository_id': 43}]), snapshot([{**GITHUB, 'repository_id': 42.0}]), snapshot([{**GITHUB, 'title': None}]),
    snapshot([{**GITHUB, 'url': 1}]), snapshot([{**GITHUB, 'updated_at': None}]), snapshot([{**GITHUB, 'body': None}]),
    snapshot([{**GITHUB, 'extra': 1}]), snapshot([{k: v for k, v in GITHUB.items() if k != 'body'}]), snapshot([GITHUB, GITHUB]),
    snapshot([GITLAB]), snapshot(['x']),
])
def test_invalid_snapshot_writes_and_deletes_nothing(data):
    s3 = storage(data, [key('github', 42, 7, GITHUB)])
    with pytest.raises(ValueError, match='^Invalid snapshot$'):
        run(s3)
    s3.put_object.assert_not_called()
    s3.delete_object.assert_not_called()


def test_oversized_snapshot_rejected():
    s3 = storage(None, raw=b' ' * (coa_export.MAX_BYTES + 1))
    with pytest.raises(ValueError, match='^Snapshot too large$'):
        run(s3)
    s3.put_object.assert_not_called()
    assert run(storage(None, raw=json.dumps(snapshot([])).encode().ljust(coa_export.MAX_BYTES)))['documents'] == 0


def test_snapshot_stream_is_closed():
    s3 = storage(snapshot([]))
    stream = s3.get_object.return_value['Body']
    run(s3)
    assert stream.closed


@pytest.mark.filterwarnings("ignore:.*found in sys.modules:RuntimeWarning")
def test_cli_exports_and_prints_counts(capsys):
    import runpy
    s3 = storage(snapshot([GITLAB], 'gitlab', 9))
    with patch('sys.argv', ['coa_export', 'gitlab', '9', 'coa-docs']), patch('storage.clients', return_value=(s3, Mock())), patch('boto3.client', return_value=s3) as client:
        runpy.run_module('auth.coa_export', run_name='__main__')
    client.assert_called_once_with('s3')
    assert capsys.readouterr().out == '{"written": 1, "deleted": 0, "documents": 1}\n'
    assert s3.put_object.call_args.kwargs['Bucket'] == 'coa-docs'


def test_smallest_ids_and_thousand_records_accepted():
    records = [{**GITHUB, 'repository_id': 1, 'number': n} for n in range(1, 1001)]
    s3 = storage(snapshot(records, scope_id=1))
    assert run(s3, scope_id=1) == {'written': 1000, 'deleted': 0, 'documents': 1000}
    assert s3.put_object.call_args_list[0].kwargs['Key'].startswith('team-context/v1/github/1/1/')


def test_snapshot_read_is_bounded():
    s3 = storage(snapshot([]))
    stream = Mock(wraps=s3.get_object.return_value['Body'])
    s3.get_object.return_value = {'Body': stream}
    run(s3)
    stream.read.assert_called_once_with(coa_export.MAX_BYTES + 1)


def test_documents_default_to_aws_s3_while_snapshot_comes_from_store():
    store, documents = storage(snapshot([GITHUB])), storage(None)
    with patch('auth.coa_export.clients', return_value=(store, Mock())), patch('auth.coa_export.boto3.client', return_value=documents) as client:
        assert coa_export.export('github', 42, 'coa-docs') == {'written': 1, 'deleted': 0, 'documents': 1}
    client.assert_called_once_with('s3')
    store.put_object.assert_not_called()
    store.get_paginator.assert_not_called()
    documents.get_object.assert_not_called()
    assert documents.put_object.call_args.kwargs['Key'] == key('github', 42, 7, GITHUB)


def test_withdraw_deletes_the_scope_documents_without_reading_the_snapshot():
    existing = [key('github', 42, 7, GITHUB), key('github', 42, 8, {**GITHUB, 'number': 8})]
    s3 = storage(None, existing)
    with patch('auth.coa_export.clients') as clients, patch('auth.coa_export.boto3.client') as client:
        assert coa_export.withdraw('github', 42, 'coa-docs', documents=s3) == {'deleted': 2}
    clients.assert_not_called()
    client.assert_not_called()
    s3.get_object.assert_not_called()
    s3.get_paginator.assert_called_once_with('list_objects_v2')
    s3.get_paginator.return_value.paginate.assert_called_once_with(Bucket='coa-docs', Prefix='team-context/v1/github/42/')
    assert s3.delete_object.call_args_list == [call(Bucket='coa-docs', Key=k) for k in sorted(existing)]
    s3.put_object.assert_not_called()


def test_withdraw_with_nothing_exported_deletes_nothing():
    s3 = storage(None)
    assert coa_export.withdraw('gitlab', 9, 'coa-docs', documents=s3) == {'deleted': 0}
    s3.get_paginator.return_value.paginate.assert_called_once_with(Bucket='coa-docs', Prefix='team-context/v1/gitlab/9/')
    s3.delete_object.assert_not_called()


@pytest.mark.parametrize('provider,scope_id,bucket', [
    ('linear', 42, 'coa-docs'), ('github', 0, 'coa-docs'), ('github', True, 'coa-docs'), ('github', '42', 'coa-docs'),
    ('github', 10 ** 18, 'coa-docs'), ('github', 42, 'coa..docs'), ('github', 42, 'coa/docs'), ('github', 42, None),
])
def test_withdraw_rejects_invalid_target_before_storage(provider, scope_id, bucket):
    with patch('auth.coa_export.boto3.client') as client:
        with pytest.raises(ValueError, match='^Invalid export target$'):
            coa_export.withdraw(provider, scope_id, bucket)
    client.assert_not_called()


def test_withdraw_defaults_to_aws_s3():
    s3 = storage(None, [key('github', 42, 7, GITHUB)])
    with patch('auth.coa_export.boto3.client', return_value=s3) as client:
        assert coa_export.withdraw('github', 42, 'coa-docs') == {'deleted': 1}
    client.assert_called_once_with('s3')


def test_cli_withdraw_prints_count_and_never_reads_the_store(capsys):
    import runpy
    s3 = storage(None, [key('gitlab', 9, 3, GITLAB)])
    with patch('sys.argv', ['coa_export', 'gitlab', '9', 'coa-docs', '--withdraw']), patch('storage.clients') as clients, patch('boto3.client', return_value=s3):
        runpy.run_module('auth.coa_export', run_name='__main__')
    clients.assert_not_called()
    assert capsys.readouterr().out == '{"deleted": 1}\n'
    s3.delete_object.assert_called_once_with(Bucket='coa-docs', Key=key('gitlab', 9, 3, GITLAB))
