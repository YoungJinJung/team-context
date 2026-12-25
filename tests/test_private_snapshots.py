from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
import argparse
import pytest
from scripts import private_snapshots as snapshots


def test_list_only_valid_gitlab_snapshot_keys_across_pages():
    s3=Mock()
    s3.get_paginator.return_value.paginate.return_value=[{'Contents':[{'Key':'private/gitlab/10.json'},{'Key':'private/github/5.json'},{'Key':'private/gitlab/0.json'},{'Key':'private/gitlab/../2.json'}]}, {'Contents':[{'Key':'private/gitlab/2.json'},{'Key':'private/gitlab/01.json'},{'Key':'private/gitlab/3.json.bak'}]}, {}]
    with patch('scripts.private_snapshots.clients',return_value=(s3,Mock())):
        assert snapshots.list_ids() == [2,10]
    s3.get_paginator.assert_called_once_with('list_objects_v2')
    s3.get_paginator.return_value.paginate.assert_called_once_with(Bucket='team-context-records',Prefix='private/gitlab/')
    s3.get_object.assert_not_called()


@pytest.mark.parametrize('value', ['', '0', '-1', '+1', '01', '../1', ' 1', '１', '1'*20])
def test_bad_project_ids_rejected(value):
    with pytest.raises(argparse.ArgumentTypeError,match='^Project ID must be a positive integer$'): snapshots.project_id(value)


def test_project_id_boundaries():
    assert snapshots.project_id('1') == 1
    assert snapshots.project_id('9'*19) == int('9'*19)


def test_remove_targets_only_exact_private_snapshot():
    s3=Mock()
    with patch('scripts.private_snapshots.clients',return_value=(s3,Mock())):
        snapshots.remove(42)
    assert [item.kwargs for item in s3.delete_object.call_args_list] == [{'Bucket':'team-context-records','Key':'private/gitlab/42.json'},{'Bucket':'team-context-records','Key':'private/gitlab/files/42.json'}]
    s3.get_paginator.assert_not_called()


@pytest.mark.parametrize('identifier',[None,0,-1,True,'42'])
def test_remove_rejects_invalid_id_before_storage(identifier):
    with patch('scripts.private_snapshots.clients') as clients:
        with pytest.raises(ValueError,match='Invalid project'): snapshots.remove(identifier)
    clients.assert_not_called()


def test_cli_list_and_remove(capsys):
    with patch('scripts.private_snapshots.list_ids',return_value=[2,10]) as list_ids:
        snapshots.main(['list'])
    list_ids.assert_called_once_with('gitlab')
    assert capsys.readouterr().out == '2\n10\n'
    with patch('scripts.private_snapshots.remove') as remove:
        snapshots.main(['remove','42','--confirm'])
    remove.assert_called_once_with(42, 'gitlab')
    assert capsys.readouterr().out == 'Local snapshot removal requested.\n'


@pytest.mark.parametrize('arguments', [[],['remove','42'],['remove','-1','--confirm'],['remove','42','--confirm','unexpected'],['list','--confirm']])
def test_cli_invalid_args_never_access_storage(arguments):
    with patch('scripts.private_snapshots.clients') as clients, patch('scripts.private_snapshots.remove') as remove, patch('scripts.private_snapshots.list_ids') as listing:
        with pytest.raises(SystemExit) as error: snapshots.main(arguments)
        assert error.value.code == 2
        clients.assert_not_called();remove.assert_not_called();listing.assert_not_called()


def test_list_and_remove_propagate_storage_failures():
    s3=Mock()
    s3.get_paginator.side_effect=OSError('failure')
    with patch('scripts.private_snapshots.clients',return_value=(s3,Mock())):
        with pytest.raises(OSError): snapshots.list_ids()
    s3.delete_object.side_effect=OSError('failure')
    with patch('scripts.private_snapshots.clients',return_value=(s3,Mock())):
        with pytest.raises(OSError): snapshots.remove(42)


def test_cli_help_explains_local_scope_and_confirmation(capsys):
    with pytest.raises(SystemExit) as error:
        snapshots.main(['--help'])
    assert error.value.code == 0
    output=capsys.readouterr().out
    assert 'Manage local GitHub and GitLab private snapshots.' in output
    assert 'List local project or repository IDs.' in output
    assert 'Remove a local private snapshot.' in output
    with pytest.raises(SystemExit) as error:
        snapshots.main(['remove','--help'])
    assert error.value.code == 0
    assert 'Confirm removal of this local snapshot.' in capsys.readouterr().out


def test_github_listing_only_accepts_exact_github_keys():
    s3=Mock()
    s3.get_paginator.return_value.paginate.return_value=[{'Contents':[{'Key':'private/github/10.json'}, {'Key':'private/gitlab/11.json'}, {'Key':'private/github/01.json'}, {'Key':'private/github/../2.json'}, {'Key':'private/github/3.json.bak'}]}, {'Contents':[{'Key':'private/github/2.json'}]}]
    with patch('scripts.private_snapshots.clients',return_value=(s3,Mock())):
        assert snapshots.list_ids('github') == [2,10]
    s3.get_paginator.return_value.paginate.assert_called_once_with(Bucket='team-context-records',Prefix='private/github/')
    s3.get_object.assert_not_called()


def test_github_remove_targets_only_exact_key():
    s3=Mock()
    with patch('scripts.private_snapshots.clients',return_value=(s3,Mock())):
        snapshots.remove(42,'github')
    assert [item.kwargs for item in s3.delete_object.call_args_list] == [{'Bucket':'team-context-records','Key':'private/github/42.json'},{'Bucket':'team-context-records','Key':'private/github/files/42.json'}]


@pytest.mark.parametrize('provider',[None,'','GitHub','github/../gitlab','other'])
def test_invalid_provider_fails_before_storage(provider):
    with patch('scripts.private_snapshots.clients') as clients:
        with pytest.raises(ValueError,match='^Invalid provider$'): snapshots.list_ids(provider)
        with pytest.raises(ValueError,match='^Invalid provider$'): snapshots.remove(42,provider)
        clients.assert_not_called()


@pytest.mark.parametrize('identifier',[None,0,-1,True,'42'])
def test_github_invalid_id_fails_before_storage(identifier):
    with patch('scripts.private_snapshots.clients') as clients:
        with pytest.raises(ValueError,match='Invalid repository'): snapshots.remove(identifier,'github')
        clients.assert_not_called()


def test_cli_github_requires_confirmation_and_selects_provider(capsys):
    with patch('scripts.private_snapshots.list_ids',return_value=[2]) as listing:
        snapshots.main(['list','--provider','github'])
    listing.assert_called_once_with('github')
    assert capsys.readouterr().out=='2\n'
    with patch('scripts.private_snapshots.remove') as remove:
        with pytest.raises(SystemExit): snapshots.main(['remove','42','--provider','github'])
        remove.assert_not_called()
        snapshots.main(['remove','42','--provider','github','--confirm'])
        remove.assert_called_once_with(42,'github')
    assert capsys.readouterr().out=='Local snapshot removal requested.\n'


def test_cli_unknown_provider_never_accesses_storage():
    with patch('scripts.private_snapshots.clients') as clients:
        with pytest.raises(SystemExit): snapshots.main(['list','--provider','invalid'])
        with pytest.raises(SystemExit): snapshots.main(['remove','42','--provider','invalid','--confirm'])
        clients.assert_not_called()


def test_cli_explicit_gitlab_provider_for_listing_and_removal():
    with patch('scripts.private_snapshots.list_ids',return_value=[]) as listing:
        snapshots.main(['list','--provider','gitlab'])
        listing.assert_called_once_with('gitlab')
    with patch('scripts.private_snapshots.remove') as remove:
        snapshots.main(['remove','42','--provider','gitlab','--confirm'])
        remove.assert_called_once_with(42,'gitlab')


@pytest.mark.parametrize("conflict_status", [409, 412])
def test_prune_preview_and_conditional_removal(capsys, conflict_status):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import call

    from botocore.exceptions import ClientError

    now = datetime.now(timezone.utc)
    old = now - timedelta(days=31)
    s3 = Mock()
    s3.get_paginator.return_value.paginate.return_value = [
        {'Contents': [
            {'Key': 'private/github/8.json', 'LastModified': old, 'ETag': '"first"'},
            {'Key': 'private/github/9.json', 'LastModified': now},
            {'Key': 'private/gitlab/1.json'},
            {'Key': 'private/github/8.json.bak'},
            {'Key': 'public.json'},
        ]},
        {'Contents': [{'Key': 'private/github/10.json', 'LastModified': old, 'ETag': '"second"'}]},
    ]
    s3.delete_object.side_effect = [
        ClientError({'ResponseMetadata': {'HTTPStatusCode': conflict_status}}, 'DeleteObject'),
        {},
    ]

    with patch.object(snapshots, 'clients', return_value=(s3, Mock())):
        snapshots.main(['prune', '--provider', 'github', '--older-than-days', '30'])
        assert capsys.readouterr().out == '8\n10\n'
        s3.delete_object.assert_not_called()
        snapshots.main(['prune', '--provider', 'github', '--older-than-days', '30', '--confirm'])

    assert s3.delete_object.call_args_list == [
        call(Bucket='team-context-records', Key='private/github/8.json', IfMatch='"first"'),
        call(Bucket='team-context-records', Key='private/github/10.json', IfMatch='"second"'),
    ]
    assert capsys.readouterr().out.splitlines() == [
        'Skipped 8: snapshot changed.', 'Removal requested for 10.',
    ]
    s3.get_object.assert_not_called()


@pytest.mark.parametrize('days', ['0', '-1', '36501', '1.5', '00030', '9'*20])
def test_bad_prune_retention_never_accesses_storage(days):
    with patch.object(snapshots, 'clients') as clients, pytest.raises(SystemExit):
        snapshots.main(['prune', '--provider', 'github', '--older-than-days', days, '--confirm'])
    clients.assert_not_called()


def test_prune_does_not_delete_if_listing_fails_partway():
    from datetime import datetime, timedelta, timezone

    def pages():
        yield {'Contents': [{
            'Key': 'private/gitlab/8.json',
            'LastModified': datetime.now(timezone.utc) - timedelta(days=2),
            'ETag': '"first"',
        }]}
        raise OSError('listing failed')

    s3 = Mock()
    s3.get_paginator.return_value.paginate.return_value = pages()
    with patch.object(snapshots, 'clients', return_value=(s3, Mock())), pytest.raises(OSError):
        snapshots.prune(1, 'gitlab', confirm=True)
    s3.delete_object.assert_not_called()


@pytest.mark.parametrize('days', [False, '30', 0, 36501])
def test_prune_rejects_invalid_retention_before_accessing_storage(days):
    with patch.object(snapshots, 'clients') as clients:
        with pytest.raises(ValueError, match='^Retention must be between 1 and 36500 days$'):
            snapshots.prune(days, 'github')
    clients.assert_not_called()


@pytest.mark.parametrize('argv', [
    ['prune', '--older-than-days', '30'],
    ['prune', '--provider', 'github'],
    ['prune', '--provider', 'other', '--older-than-days', '30'],
])
def test_prune_requires_explicit_provider_and_retention(argv):
    with patch.object(snapshots, 'clients') as clients, pytest.raises(SystemExit) as error:
        snapshots.main(argv)
    assert error.value.code == 2
    clients.assert_not_called()


def test_prune_defaults_to_preview_and_excludes_exact_retention_boundary(capsys):
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    cutoff = now - timedelta(days=36500)
    s3 = Mock()
    s3.get_paginator.return_value.paginate.return_value = [{'Contents': [
        {'Key': 'private/github/8.json', 'LastModified': cutoff, 'ETag': '"boundary"'},
        {'Key': 'private/github/9.json', 'LastModified': cutoff - timedelta(seconds=1), 'ETag': '"old"'},
    ]}]
    with patch.object(snapshots, 'clients', return_value=(s3, Mock())), patch.object(snapshots, 'datetime') as clock:
        clock.now.return_value = now
        snapshots.prune(36500, 'github')

    clock.now.assert_called_once_with(timezone.utc)
    assert capsys.readouterr().out == '9\n'
    s3.delete_object.assert_not_called()


def test_source_file_snapshots_are_listed_and_pruned_with_their_repository():
    s3=Mock()
    old=datetime.now(timezone.utc)-timedelta(days=9)
    s3.get_paginator.return_value.paginate.return_value=[{'Contents':[
        {'Key':'private/github/8.json','LastModified':old,'ETag':'"pulls"'},
        {'Key':'private/github/files/8.json','LastModified':old,'ETag':'"files"'},
        {'Key':'private/github/files/9.json','LastModified':old,'ETag':'"only"'},
        {'Key':'private/github/other/7.json','LastModified':old,'ETag':'"other"'},
        {'Key':'private/github/files/files/6.json','LastModified':old,'ETag':'"nested"'},
    ]}]
    with patch('scripts.private_snapshots.clients',return_value=(s3,Mock())):
        assert snapshots.list_ids('github') == [8,9]
        snapshots.prune(7,'github',confirm=True)
    assert [item.kwargs['Key'] for item in s3.delete_object.call_args_list] == ['private/github/8.json','private/github/files/8.json','private/github/files/9.json']
