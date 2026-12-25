"""Private source files are stored per repository and returned only after the requester's own recheck."""
import base64
import io
import json
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import pytest
from botocore.exceptions import ClientError
from auth import source_files
from auth.gitlab_private import ResponseTooLarge

SHA = 'a' * 40


def refused(code):
    return HTTPError('https://provider.example', code, 'private', {}, None)


class Provider:
    """A repository served through each provider's real response shapes."""
    def __init__(self, provider, files, modes=None):
        self.provider, self.files, self.modes, self.calls, self.tokens = provider, dict(files), modes or {}, [], ('viewer',)

    def content(self, path):
        value = self.files[path]
        if isinstance(value, Exception): raise value
        return value if isinstance(value, bytes) else value.encode()

    def sha(self, path):
        import hashlib
        return hashlib.sha1(self.content(path)).hexdigest()

    def __call__(self, token, path, limit=None):
        self.calls.append((path, limit))
        if token not in self.tokens: raise refused(404)
        if self.provider == 'github':
            if path == 'repos/a/b': return {'id': 42, 'full_name': 'a/b'}
            if path == 'repos/a/b/git/trees/HEAD?recursive=1':
                blobs = [{'path': p, 'mode': self.modes.get(p, '100644'), 'type': 'blob', 'sha': SHA, 'size': 1 if isinstance(v, Exception) else len(self.content(p))} for p, v in self.files.items()]
                return {'truncated': False, 'tree': [{'path': 'docs', 'mode': '040000', 'type': 'tree', 'sha': SHA}, *blobs]}
            prefix, name = 'repos/a/b/contents/', path.split('contents/')[-1]
        else:
            if path == 'projects/a%2Fb': return {'id': 42, 'path_with_namespace': 'a/b'}
            if path.startswith('projects/42/repository/tree?'):
                page = int(path.split('&page=')[1].split('&')[0])
                entries = [{'path': 'docs', 'mode': '040000', 'type': 'tree', 'id': SHA}, *({'path': p, 'mode': self.modes.get(p, '100644'), 'type': 'blob', 'id': SHA} for p in self.files)]
                return entries[(page - 1) * 100:page * 100]
            assert path.endswith('?ref=HEAD')
            prefix, name = 'projects/42/repository/files/', path[len('projects/42/repository/files/'):-len('?ref=HEAD')]
        assert path.startswith(prefix)
        from urllib.parse import unquote
        name = unquote(name)
        if name not in self.files: raise refused(404)
        body = {'encoding': 'base64', 'content': base64.encodebytes(self.content(name)).decode()}
        return {'type': 'file', 'path': name, 'sha': self.sha(name), **body} if self.provider == 'github' else {'file_path': name, 'blob_id': self.sha(name), **body}


class Store:
    def __init__(self): self.objects = {}
    def put_object(self, Bucket, Key, Body, ContentType):
        assert (Bucket, ContentType) == ('team-context-records', 'application/json')
        self.objects[Key] = Body
    def get_object(self, Bucket, Key):
        assert Bucket == 'team-context-records'
        if Key not in self.objects: raise ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        return {'Body': io.BytesIO(self.objects[Key])}


@pytest.fixture(params=['github', 'gitlab'])
def world(request, monkeypatch):
    monkeypatch.delenv('GITHUB_HOST', raising=False)
    monkeypatch.delenv('GITLAB_HOST', raising=False)
    store = Store()
    def use(files, modes=None):
        api = Provider(request.param, files, modes)
        monkeypatch.setattr(f'auth.{request.param}_private._get', api)
        return api
    monkeypatch.setattr('auth.source_files.clients', lambda: (store, Mock()))
    return request.param, use, store


def saved(store, provider): return json.loads(store.objects[f'private/{provider}/files/42.json'])


def link(provider, path): return f'https://{provider}.com/a/b/' + ('' if provider == 'github' else '-/') + 'blob/HEAD/' + path


def test_collect_stores_and_search_links_to_the_matching_line(world):
    provider, use, store = world
    api = use({'docs/guide one.md': '# 안내\nfirst\nSecret Phrase here\n', 'src/app.py': 'print("other")\n'})
    assert source_files.collect(provider, 'viewer', 'a/b') == 2
    assert list(store.objects) == [f'private/{provider}/files/42.json']
    assert '안내'.encode() in store.objects[f'private/{provider}/files/42.json']
    assert saved(store, provider) == {'visibility': 'private', 'scope_id': 42, 'records': [
        {'path': 'docs/guide one.md', 'sha': api.sha('docs/guide one.md'), 'text': '# 안내\nfirst\nSecret Phrase here\n'},
        {'path': 'src/app.py', 'sha': api.sha('src/app.py'), 'text': 'print("other")\n'}]}
    api.calls.clear()
    assert source_files.search(provider, 'viewer', 'a/b', ' SECRET phrase ') == [{'title': 'docs/guide one.md', 'url': link(provider, 'docs/guide%20one.md') + '#L3'}]
    assert len(api.calls) == 2
    assert source_files.search(provider, 'viewer', 'a/b', '안내') == [{'title': 'docs/guide one.md', 'url': link(provider, 'docs/guide%20one.md') + '#L1'}]
    assert source_files.search(provider, 'viewer', 'a/b', 'APP.py') == [{'title': 'src/app.py', 'url': link(provider, 'src/app.py')}]
    assert source_files.search(provider, 'viewer', 'a/b', 'nowhere') == []


def test_requests_use_the_documented_endpoints(world):
    provider, use, _ = world
    api = use({'docs/a b.md': 'text'})
    source_files.collect(provider, 'viewer', 'a/b', 'docs')
    assert api.calls == ([('repos/a/b', None), ('repos/a/b/git/trees/HEAD?recursive=1', 8 * 1024 * 1024), ('repos/a/b/contents/docs/a%20b.md', None)] if provider == 'github' else [
        ('projects/a%2Fb', None), ('projects/42/repository/tree?recursive=true&per_page=100&page=1&path=docs', None), ('projects/42/repository/tree?recursive=true&per_page=100&page=2&path=docs', None), ('projects/42/repository/files/docs%2Fa%20b.md?ref=HEAD', None)])
    api.calls.clear()
    source_files.collect(provider, 'viewer', 'a/b')
    assert all('&path=' not in path for path, _ in api.calls)


def test_folder_selects_only_files_below_it(world):
    provider, use, store = world
    use({'docs/a.md': 'x', 'docs2/b.md': 'x', 'a.md': 'x', 'docs/deep/c.md': 'x'})
    assert source_files.collect(provider, 'viewer', 'a/b', 'docs') == 2
    assert [record['path'] for record in saved(store, provider)['records']] == ['docs/a.md', 'docs/deep/c.md']
    assert source_files.collect(provider, 'viewer', 'a/b', 'docs/deep') == 1


@pytest.mark.parametrize('folder', [None, 3, '/', '/docs', 'docs/', 'docs//a', '../x', 'docs/..', '.', 'a\\b', 'a\nb', 'a' * 1025])
def test_invalid_folder_fails_before_network(world, folder):
    provider, use, store = world
    api = use({'a.md': 'x'})
    with pytest.raises(ValueError, match='^Invalid folder$'): source_files.collect(provider, 'viewer', 'a/b', folder)
    assert api.calls == [] and store.objects == {}


def test_only_small_text_files_of_known_types_without_secrets_are_stored(world):
    provider, use, store = world
    limit = 64 * 1024
    files = {
        'ok.MD': 'x', 'edge.txt': 'a' * limit, 'run.sh': 'x', 'src/credentials.py': 'x', 'package.json': '{}',
        'big.txt': 'a' * (limit + 1), 'image.png': 'x', 'Makefile': 'x', '.env': 'x', '.md': 'x', 'secrets.yaml': 'x', 'app-Credentials.json': 'x', 'link.md': 'x',
        'binary.txt': b'\xff\xfe', 'nul.txt': b'a\0b',
        'pem.md': 'x\n-----BEGIN RSA PRIVATE KEY-----\n', 'pkcs.md': '-----BEGIN PRIVATE KEY-----', 'aws.py': 'k="AKIA' + 'A1' * 8 + '"', 'sts.py': 'ASIA' + 'B' * 16,
        'gh.py': 'ghp_' + 'a' * 36, 'app.py': 'ghu_' + 'a' * 36, 'pat.py': 'github_pat_' + 'a' * 22, 'gl.py': 'glpat-' + 'a' * 20, 'slack.py': 'xoxb-' + '1' * 10,
    }
    use(files, {'link.md': '120000', 'run.sh': '100755'})
    assert source_files.collect(provider, 'viewer', 'a/b') == 5
    assert [record['path'] for record in saved(store, provider)['records']] == ['ok.MD', 'edge.txt', 'run.sh', 'src/credentials.py', 'package.json']


def test_recollection_drops_deleted_files_and_updates_changed_ones(world):
    provider, use, store = world
    api = use({'a.md': 'old text', 'b.md': 'gone text'})
    source_files.collect(provider, 'viewer', 'a/b')
    api.files = {'a.md': 'new text'}
    assert source_files.search(provider, 'viewer', 'a/b', 'text') == []
    assert source_files.collect(provider, 'viewer', 'a/b') == 1
    assert [record['text'] for record in saved(store, provider)['records']] == ['new text']
    assert [item['title'] for item in source_files.search(provider, 'viewer', 'a/b', 'text')] == ['a.md']


def test_requester_without_repository_access_never_reaches_storage(world):
    provider, use, store = world
    use({'a.md': 'phrase'})
    source_files.collect(provider, 'viewer', 'a/b')
    with patch('auth.source_files.clients') as clients:
        with pytest.raises(HTTPError): source_files.search(provider, 'outsider', 'a/b', 'phrase')
        with pytest.raises(HTTPError): source_files.collect(provider, 'outsider', 'a/b')
        clients.assert_not_called()


@pytest.mark.parametrize('code', [403, 404, 410])
def test_hidden_file_is_skipped_and_the_rest_is_returned(world, code):
    provider, use, _ = world
    api = use({'a.md': 'phrase', 'b.md': 'phrase'})
    source_files.collect(provider, 'viewer', 'a/b')
    real = Provider.content
    with patch.object(Provider, 'content', lambda self, path: (_ for _ in ()).throw(refused(code)) if path == 'a.md' else real(self, path)):
        assert [item['title'] for item in source_files.search(provider, 'viewer', 'a/b', 'phrase')] == ['b.md']


def test_provider_error_fails_the_search_and_keeps_the_old_snapshot(world):
    provider, use, store = world
    api = use({'a.md': 'phrase'})
    source_files.collect(provider, 'viewer', 'a/b')
    before = dict(store.objects)
    api.files['a.md'] = refused(500)
    with pytest.raises(HTTPError): source_files.search(provider, 'viewer', 'a/b', 'phrase')
    with pytest.raises(HTTPError): source_files.collect(provider, 'viewer', 'a/b')
    assert store.objects == before


def test_file_count_and_total_size_limits(world):
    provider, use, store = world
    use({f'{n}.md': 'phrase' for n in range(300)})
    assert source_files.collect(provider, 'viewer', 'a/b') == 300
    assert len(source_files.search(provider, 'viewer', 'a/b', 'phrase')) == 30
    before = dict(store.objects)
    use({f'{n}.md': 'x' for n in range(301)})
    with pytest.raises(source_files.LimitError, match='^Too many files. Select a folder.$'): source_files.collect(provider, 'viewer', 'a/b')
    use({'a.md': 'x' * 60})
    source_files.collect(provider, 'viewer', 'a/b')
    size = len(store.objects[f'private/{provider}/files/42.json'])
    store.objects = dict(before)
    with patch('auth.source_files.MAX_BYTES', size - 1):
        with pytest.raises(source_files.LimitError, match='^Files are too large in total. Select a folder.$'): source_files.collect(provider, 'viewer', 'a/b')
    assert store.objects == before
    with patch('auth.source_files.MAX_BYTES', size):
        assert source_files.collect(provider, 'viewer', 'a/b') == 1
        assert len(source_files.search(provider, 'viewer', 'a/b', 'xx')) == 1
    with patch('auth.source_files.MAX_BYTES', size - 1):
        with pytest.raises(ValueError, match='^Snapshot too large$'): source_files.search(provider, 'viewer', 'a/b', 'xx')


@pytest.mark.parametrize('query', [None, 5, '', ' x ', 'a' * 101])
def test_invalid_query_fails_before_network(world, query):
    provider, use, _ = world
    api = use({'a.md': 'x'})
    with pytest.raises(ValueError, match='^Invalid search query$'): source_files.search(provider, 'viewer', 'a/b', query)
    assert api.calls == []


def test_query_length_boundaries_and_missing_snapshot(world):
    provider, use, _ = world
    use({'a.md': 'ab ' + 'z' * 100})
    assert source_files.search(provider, 'viewer', 'a/b', 'ab') == []
    source_files.collect(provider, 'viewer', 'a/b')
    assert len(source_files.search(provider, 'viewer', 'a/b', 'ab')) == 1
    assert len(source_files.search(provider, 'viewer', 'a/b', 'z' * 100)) == 1


def test_storage_failure_is_not_an_empty_result(world):
    provider, use, store = world
    use({'a.md': 'x'})
    with patch.object(Store, 'get_object', side_effect=ClientError({'Error': {'Code': 'AccessDenied'}}, 'GetObject')):
        with pytest.raises(ClientError): source_files.search(provider, 'viewer', 'a/b', 'xx')


GOOD = {'path': 'a.md', 'sha': SHA, 'text': 'x'}
@pytest.mark.parametrize('bad', [[], {}, {'visibility': 'public'}, {'scope_id': 43}, {'scope_id': True}, {'scope_id': '42'}, {'records': {}}, {'records': [GOOD] * 301}, {'records': [None]}, {'records': [{**GOOD, 'path': '../a.md'}]}, {'records': [{**GOOD, 'path': None}]}, {'records': [{**GOOD, 'text': None}]}])
def test_invalid_snapshot_is_refused(world, bad):
    provider, use, store = world
    use({})
    snapshot = bad if not isinstance(bad, dict) or not bad else {'visibility': 'private', 'scope_id': 42, 'records': [], **bad}
    store.objects[f'private/{provider}/files/42.json'] = json.dumps(snapshot).encode()
    with pytest.raises(ValueError, match='^Invalid snapshot$'): source_files.search(provider, 'viewer', 'a/b', 'nothing')


@pytest.mark.parametrize('scope', [0, -1, True, '42', None])
def test_key_requires_a_positive_id(scope):
    with pytest.raises(ValueError, match='^Invalid scope$'): source_files.key('github', scope)
    assert source_files.key('gitlab', 1) == 'private/gitlab/files/1.json'


@pytest.mark.parametrize('tree', [None, [], {'truncated': True, 'tree': []}, {'tree': []}, {'truncated': False, 'tree': None}])
def test_incomplete_github_tree_is_refused(tree):
    with patch('auth.github_private._get', side_effect=[{'id': 42, 'full_name': 'a/b'}, tree]), patch('auth.source_files.clients') as clients:
        with pytest.raises(ValueError, match='^Invalid file list$'): source_files.collect('github', 't', 'a/b')
        clients.assert_not_called()


def test_repeated_path_is_refused():
    entry = {'path': 'a.md', 'mode': '100644', 'size': 1}
    with patch('auth.github_private._get', side_effect=[{'id': 42, 'full_name': 'a/b'}, {'truncated': False, 'tree': [entry, entry]}]):
        with pytest.raises(ValueError, match='^Repeated file$'): source_files.collect('github', 't', 'a/b')


@pytest.mark.parametrize('batch', [None, {}, [{'path': 'a', 'mode': '040000'}] * 101])
def test_invalid_gitlab_page_is_refused(batch):
    with patch('auth.gitlab_private._get', side_effect=[{'id': 42, 'path_with_namespace': 'a/b'}, batch]):
        with pytest.raises(ValueError, match='^Invalid file list$'): source_files.collect('gitlab', 't', 'a/b')


def test_gitlab_page_limit():
    folder = [{'path': 'a', 'mode': '040000'}] * 100
    project = {'id': 42, 'path_with_namespace': 'a/b'}
    store = Store()
    with patch('auth.source_files.clients', return_value=(store, Mock())), patch('auth.gitlab_private._get', side_effect=[project, *[folder] * 99, []]):
        assert source_files.collect('gitlab', 't', 'a/b') == 0
    with patch('auth.gitlab_private._get', side_effect=[project, *[folder] * 100]):
        with pytest.raises(source_files.LimitError, match='^Too many files. Select a folder.$'): source_files.collect('gitlab', 't', 'a/b')


def test_github_file_list_skips_large_files_without_downloading_them():
    tree = {'truncated': False, 'tree': [{'path': 'big.md', 'mode': '100644', 'size': 64 * 1024 + 1}]}
    with patch('auth.source_files.clients', return_value=(Store(), Mock())), patch('auth.github_private._get', side_effect=[{'id': 42, 'full_name': 'a/b'}, tree]) as get:
        assert source_files.collect('github', 't', 'a/b') == 0
    assert get.call_count == 2


@pytest.mark.parametrize('provider,good', [('github', {'type': 'file', 'path': 'a.md', 'sha': SHA}), ('gitlab', {'file_path': 'a.md', 'blob_id': SHA})])
def test_file_responses(provider, good):
    scope = {'id': 42, 'full_name': 'a/b', 'path_with_namespace': 'a/b'}
    body = {'encoding': 'base64', 'content': 'eA=='}
    sha_field, path_field = ('sha', 'path') if provider == 'github' else ('blob_id', 'file_path')
    def read(data):
        with patch(f'auth.{provider}_private._get', side_effect=[scope, data]):
            return source_files._record(source_files.SOURCES[provider]('t', 'a/b'), 'a.md')
    assert read({**good, **body}) == {'path': 'a.md', 'sha': SHA, 'text': 'x'}
    assert read({**good, **body, sha_field: 'b' * 64})['sha'] == 'b' * 64
    assert read({**good, 'encoding': 'none', 'content': ''}) is None
    assert read({**good, 'encoding': 'base64', 'content': None}) is None
    assert read(ResponseTooLarge('big')) is None
    bad = [[], None, {**good, **body, path_field: 'b.md'}, {**good, **body, sha_field: None}, {**good, **body, sha_field: 'a' * 41}, {**good, **body, sha_field: 'A' * 40}]
    if provider == 'github': bad.append({**good, **body, 'type': 'symlink'})
    for data in bad:
        with pytest.raises(ValueError, match='^Invalid file$'): read(data)


def test_enterprise_host_changes_links_and_key(world, monkeypatch):
    provider, use, store = world
    monkeypatch.setenv(provider.upper() + '_HOST', 'code.example.com')
    use({'a.md': 'phrase'})
    source_files.collect(provider, 'viewer', 'a/b')
    assert list(store.objects) == [f'private/{provider}/code.example.com/files/42.json']
    assert source_files.search(provider, 'viewer', 'a/b', 'phrase')[0]['url'].startswith('https://code.example.com/a/b/')


def test_nested_and_dotted_names_are_judged_by_the_last_part(world):
    provider, use, store = world
    use({'a/b.c/deep.test.md': 'x', 'secret/deep/app.v2.json': '{}', 'my docs/Makefile': 'x', 'a/b.md/image.png': 'x', 'conf/deep/my secret.old.yaml': 'x', 'docs/.md': 'x', 'a/secrets/b/app.json': '{}'})
    source_files.collect(provider, 'viewer', 'a/b')
    assert [record['path'] for record in saved(store, provider)['records']] == ['a/b.c/deep.test.md', 'secret/deep/app.v2.json', 'a/secrets/b/app.json']


def test_path_length_boundaries(world):
    provider, use, _ = world
    longest = 'd/' + 'a' * 1019 + '.md'
    assert len(longest) == 1024
    use({longest: 'x', 'd/' + 'a' * 1020 + '.md': 'x'})
    assert source_files.collect(provider, 'viewer', 'a/b', 'd') == 1


def test_gitlab_nested_folder_is_sent_as_one_encoded_value():
    with patch('auth.source_files.clients', return_value=(Store(), Mock())), patch('auth.gitlab_private._get', side_effect=[{'id': 42, 'path_with_namespace': 'a/b'}, []]) as get:
        source_files.collect('gitlab', 't', 'a/b', 'docs/&ref=X')
    assert get.call_args.args[1].endswith('&page=1&path=docs%2F%26ref%3DX')
