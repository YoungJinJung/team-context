"""A credential, its session and its snapshots stay with the one configured host."""
import io
import json
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import pytest
from auth import github, github_preview, github_private, gitlab, gitlab_preview, gitlab_private, hosts, session_store
from scripts import private_snapshots

SESSION = 'a' * 43


class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


@pytest.fixture
def enterprise(monkeypatch):
    monkeypatch.setenv('GITHUB_HOST', 'ghe.example.com')
    monkeypatch.setenv('GITLAB_HOST', 'gitlab.example.com')


@pytest.fixture(autouse=True)
def unset(monkeypatch):
    monkeypatch.delenv('GITHUB_HOST', raising=False)
    monkeypatch.delenv('GITLAB_HOST', raising=False)


@pytest.mark.parametrize('provider,value,name,web,api,prefix,default', [
    ('github', None, 'github.com', 'https://github.com', 'https://api.github.com', 'private/github/', True),
    ('github', '', 'github.com', 'https://github.com', 'https://api.github.com', 'private/github/', True),
    ('github', 'GitHub.com', 'github.com', 'https://github.com', 'https://api.github.com', 'private/github/', True),
    ('github', 'GHE.example.com', 'ghe.example.com', 'https://ghe.example.com', 'https://ghe.example.com/api/v3', 'private/github/ghe.example.com/', False),
    ('github', 'acme.ghe.com', 'acme.ghe.com', 'https://acme.ghe.com', 'https://api.acme.ghe.com', 'private/github/acme.ghe.com/', False),
    ('gitlab', None, 'gitlab.com', 'https://gitlab.com', 'https://gitlab.com/api/v4', 'private/gitlab/', True),
    ('gitlab', 'git-lab.example.co', 'git-lab.example.co', 'https://git-lab.example.co', 'https://git-lab.example.co/api/v4', 'private/gitlab/git-lab.example.co/', False),
])
def test_host_addresses(monkeypatch, provider, value, name, web, api, prefix, default):
    if value is not None:
        monkeypatch.setenv(provider.upper() + '_HOST', value)
    assert (hosts.host(provider), hosts.web(provider), hosts.api(provider), hosts.snapshot_prefix(provider), hosts.is_default(provider)) == (name, web, api, prefix, default)


@pytest.mark.parametrize('value', [
    'https://ghe.example.com', 'ghe.example.com/', 'ghe.example.com:8443', 'user@ghe.example.com', 'localhost', 'ghe..example.com', '.example.com', 'example.com.',
    '-ghe.example.com', 'ghe-.example.com', 'ghe.example.com\n', 'ghe_x.example.com', '../x.y', ' ghe.example.com', 'a' * 64 + '.example.com', '.'.join(['a' * 63] * 4),
])
@pytest.mark.parametrize('provider', ['github', 'gitlab'])
def test_invalid_host_is_refused(monkeypatch, provider, value):
    monkeypatch.setenv(provider.upper() + '_HOST', value)
    with pytest.raises(ValueError, match=f'^{provider.upper()}_HOST must be a DNS name without a scheme, port or path$'):
        hosts.host(provider)


def test_longest_host_is_accepted(monkeypatch):
    name = '.'.join(['a' * 63] * 3 + ['a' * 61])
    assert len(name) == 253
    monkeypatch.setenv('GITLAB_HOST', name)
    assert hosts.host('gitlab') == name
    monkeypatch.setenv('GITLAB_HOST', name + 'a')
    with pytest.raises(ValueError): hosts.host('gitlab')


def test_every_credentialed_request_goes_to_the_configured_host(enterprise):
    seen = []
    def answer(body):
        def send(request):
            seen.append(request.full_url)
            return Response(json.dumps(body).encode())
        return send
    pair = {'access_token': 'a', 'refresh_token': 'r'}
    with patch('auth.github.vault.read', return_value={'client_secret': 's'}), patch('auth.github.open_url', side_effect=answer(pair)):
        github.refresh('client', 'r')
        github.revoke({**pair, 'client_id': 'client'})
    with patch('auth.gitlab.open_url', side_effect=answer(pair)), patch('auth.linear.open_url', side_effect=answer({})):
        gitlab.refresh('client', 'r')
        gitlab.revoke({'access_token': 'a', 'client_id': 'client'})
    with patch('auth.github_preview.open_url', side_effect=answer([])), patch('auth.gitlab_preview.open_url', side_effect=answer([])):
        github_preview.pull_requests('a', 'o/r')
        gitlab_preview.merge_requests('a', 'g/p')
    with patch('auth.github_private.open_url', side_effect=answer({'id': 1, 'full_name': 'o/r'})), patch('auth.gitlab_private.open_url', side_effect=answer({'id': 1, 'path_with_namespace': 'g/p'})):
        github_private._repository('a', 'o/r')
        gitlab_private._project('a', 'g/p')
    assert seen == [
        'https://ghe.example.com/login/oauth/access_token',
        'https://ghe.example.com/api/v3/applications/client/grant',
        'https://gitlab.example.com/oauth/token',
        'https://gitlab.example.com/oauth/revoke',
        'https://ghe.example.com/api/v3/repos/o/r/pulls?state=all&per_page=30&page=1',
        'https://gitlab.example.com/api/v4/projects/g%2Fp/merge_requests?scope=all&per_page=30&page=1',
        'https://ghe.example.com/api/v3/repos/o/r',
        'https://gitlab.example.com/api/v4/projects/g%2Fp',
    ]
    for module, path in ((github, '/login/oauth/authorize'), (gitlab, '/oauth/authorize')):
        url = urlsplit(module.Authorization('client', module.CALLBACK).url())
        assert (url.scheme, url.netloc, url.path) == ('https', hosts.host(module.__name__.split('.')[1]), path)


def test_records_must_link_to_the_configured_host(enterprise):
    pull = {'number': 1, 'base': {'repo': {'id': 42}}, 'title': 't', 'html_url': 'https://ghe.example.com/o/r/pull/1', 'updated_at': 'u', 'body': None}
    assert github_private._record(pull, 42, 'o/r')['url'] == pull['html_url']
    with pytest.raises(ValueError): github_private._record({**pull, 'html_url': 'https://github.com/o/r/pull/1'}, 42, 'o/r')
    merge = {'iid': 1, 'project_id': 7, 'title': 't', 'web_url': 'https://gitlab.example.com/g/p/-/merge_requests/1', 'updated_at': 'u', 'description': None}
    assert gitlab_private._record(merge, 7, 'g/p')['url'] == merge['web_url']
    with pytest.raises(ValueError): gitlab_private._record({**merge, 'web_url': 'https://gitlab.com/g/p/-/merge_requests/1'}, 7, 'g/p')


@pytest.mark.parametrize('provider,key', [('github', github_private._key), ('gitlab', gitlab_private._key)])
def test_the_same_id_on_another_host_is_another_snapshot(monkeypatch, provider, key):
    public = key(42)
    monkeypatch.setenv(provider.upper() + '_HOST', 'code.example.com')
    private = key(42)
    assert (public, private) == (f'private/{provider}/42.json', f'private/{provider}/code.example.com/42.json')
    listing = [{'Contents': [{'Key': public}, {'Key': private}, {'Key': f'private/{provider}/other.example.com/43.json'}]}]
    s3 = Mock()
    s3.get_paginator.return_value.paginate.return_value = listing
    with patch('scripts.private_snapshots.clients', return_value=(s3, Mock())):
        assert private_snapshots.list_ids(provider) == [42]
        s3.get_paginator.return_value.paginate.assert_called_with(Bucket='team-context-records', Prefix=f'private/{provider}/code.example.com/')
        private_snapshots.remove(42, provider)
        assert [call.kwargs['Key'] for call in s3.delete_object.call_args_list] == [private, f'private/{provider}/code.example.com/files/42.json']
        monkeypatch.delenv(provider.upper() + '_HOST')
        assert private_snapshots.list_ids(provider) == [42]


@pytest.mark.parametrize('provider', ['github', 'gitlab'])
def test_a_session_is_not_found_after_the_host_changes(monkeypatch, provider):
    default = session_store._key(SESSION, provider)
    keys = {default}
    for name in ('one.example.com', 'two.example.com'):
        monkeypatch.setenv(provider.upper() + '_HOST', name)
        key = session_store._key(SESSION, provider)
        assert session_store.KEY.fullmatch(key) and key.startswith(f'session:{provider}:')
        assert session_store._key(SESSION, provider) == key and session_store._key('short', provider) is None
        keys.add(key)
    assert len(keys) == 3
    monkeypatch.setenv(provider.upper() + '_HOST', provider + '.com')
    assert session_store._key(SESSION, provider) == default


def test_other_providers_ignore_the_configured_hosts(monkeypatch):
    before = [session_store._key(SESSION, namespace) for namespace in (None, 'teams', 'atlassian')]
    monkeypatch.setenv('GITHUB_HOST', 'ghe.example.com')
    monkeypatch.setenv('GITLAB_HOST', 'gitlab.example.com')
    assert [session_store._key(SESSION, namespace) for namespace in (None, 'teams', 'atlassian')] == before
