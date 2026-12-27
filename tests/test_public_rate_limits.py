"""Public search, cleanup and collection against a fake source API that counts anonymous calls."""
import http.client
import io
import json
import re
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import pytest
import storage
from auth.transport import rate_limited
from connectors import github, gitlab
from source_verification import statuses
from test_http import client, request  # noqa: F401 - pytest fixture


class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


def limited(url, code=403):
    return HTTPError(url, code, 'rate limit', {'x-ratelimit-remaining': '0'}, io.BytesIO(b''))


class Source:
    """GitHub and GitLab listings and single items for the given numbers, with an optional call limit."""
    def __init__(self, numbers, limit=None, gone=()):
        self.numbers, self.limit, self.gone, self.urls = sorted(numbers), limit, gone, []

    def __call__(self, request):
        url = request.full_url
        self.urls.append(url)
        assert request.get_header('Authorization') is None
        if self.limit is not None and len(self.urls) > self.limit:
            raise limited(url)
        parts, query = urlsplit(url), parse_qs(urlsplit(url).query)
        project = re.fullmatch(r'/repos/(.+?)/pulls.*|/api/v4/projects/(.+?)/merge_requests.*', parts.path)
        project = (project[1] or project[2]).replace('%2F', '/')
        make = self.pull if parts.netloc == 'api.github.com' else self.merge
        if project in self.gone:
            raise HTTPError(url, 404, 'missing', {}, None)
        if not parts.query:
            number = int(parts.path.rsplit('/', 1)[1])
            if number not in self.numbers:
                raise HTTPError(url, 404, 'missing', {}, None)
            return Response(json.dumps(make(project, number)).encode())
        numbers = self.numbers
        if 'iids[]' in query:
            numbers = [n for n in numbers if str(n) in query['iids[]']]
        elif query.get('direction', query.get('sort')) != ['asc']:
            numbers = numbers[::-1]
        start = (int(query.get('page', ['1'])[0]) - 1) * 100
        return Response(json.dumps([make(project, n) for n in numbers[start:start + 100]]).encode())

    def pull(self, project, n):
        return {'number': n, 'title': f'Change {n}', 'html_url': f'https://github.com/{project}/pull/{n}', 'updated_at': 'today', 'body': None}

    def merge(self, project, n):
        return {'iid': n, 'title': f'Change {n}', 'web_url': f'https://gitlab.com/{project}/-/merge_requests/{n}', 'updated_at': 'today', 'description': None}


def pr(n, project='a/b'):
    return {'id': f'github:{project}:pr:{n}', 'visibility': 'public', 'type': 'pull_request', 'title': f'Change {n}', 'url': f'https://github.com/{project}/pull/{n}', 'updated_at': 'today', 'body': ''}


def mr(n, project='g/p'):
    return {'id': f'gitlab:{project}:mr:{n}', 'visibility': 'public', 'type': 'merge_request', 'title': f'Change {n}', 'url': f'https://gitlab.com/{project}/-/merge_requests/{n}', 'updated_at': 'today', 'body': ''}


def check(source, records, stored=None):
    with patch('source_verification.open_url', side_effect=source):
        return [state for _, state in statuses(records, stored or [r['id'] for r in records])]


def bucket(records):
    s3, objects = Mock(), {storage._record_key(r['id']): r for r in records}
    s3.get_paginator.return_value.paginate.return_value = [{'Contents': [{'Key': k} for k in objects]}]
    s3.get_object.side_effect = lambda Bucket, Key: {'Body': io.BytesIO(json.dumps(objects[Key]).encode())}
    return s3


@pytest.mark.parametrize('make,url', [
    (pr, 'https://api.github.com/repos/a/b/pulls?state=all&sort=created&direction=asc&per_page=100&page=1'),
    (mr, 'https://gitlab.com/api/v4/projects/g%2Fp/merge_requests?scope=all&per_page=100&iids%5B%5D=1&iids%5B%5D=2&iids%5B%5D=3'),
])
def test_one_listing_call_checks_every_record_of_a_source(make, url):
    source = Source([1, 2, 3])
    records = [make(2), {**make(1), 'title': 'old'}, make(3)]
    assert check(source, records) == ['current', 'changed', 'current']
    assert source.urls == [url]


def test_single_record_uses_the_item_endpoint():
    source = Source([1, 2])
    assert check(source, [pr(2)], [pr(1)['id'], pr(2)['id']]) == ['current']
    assert source.urls == ['https://api.github.com/repos/a/b/pulls/2']


def test_listing_page_follows_the_position_among_stored_records():
    source = Source(range(1, 251))
    stored = [pr(n)['id'] for n in range(250, 0, -1)] + [pr(1, 'c/d')['id'], pr(100)['id'], None, 'linear:x']
    assert check(source, [pr(101), pr(200), pr(100), pr(1), pr(201), pr(250)], stored) == ['current'] * 6
    assert [u.rsplit('page=')[-1] for u in source.urls] == ['2', '1', '3']


@pytest.mark.parametrize('make', [pr, mr])
def test_record_missing_from_the_listing_is_checked_on_its_own(make):
    source = Source([1, 3])
    assert check(source, [make(1), make(2), make(3)]) == ['current', 'unavailable', 'current']
    assert len(source.urls) == 2 and source.urls[1].endswith('/2')


@pytest.mark.parametrize('code', [404, 410])
def test_missing_source_makes_all_its_records_unavailable_with_one_call(code):
    calls = []
    def gone(request):
        calls.append(request.full_url)
        raise HTTPError(request.full_url, code, 'missing', {}, None)
    assert check(gone, [pr(1), pr(2), pr(3)]) == ['unavailable'] * 3
    assert len(calls) == 1


def test_other_listing_errors_propagate():
    def fail(request): raise HTTPError(request.full_url, 500, 'down', {}, None)
    with pytest.raises(HTTPError): check(fail, [pr(1), pr(2)])


@pytest.mark.parametrize('payload', [{}, None, 'x'])
def test_malformed_listing_is_rejected(payload):
    with pytest.raises(ValueError, match='^Invalid source listing$'):
        check(lambda request: Response(json.dumps(payload).encode()), [pr(1), pr(2)])


def test_invalid_ids_are_reported_without_a_call():
    source = Source([1])
    assert check(source, [{'id': None}, {'id': 'linear:x'}, {}], ['linear:x']) == ['invalid'] * 3
    assert source.urls == []


def test_records_are_checked_lazily():
    source = Source([1, 2])
    records = [pr(1), pr(2), pr(1, 'c/d'), pr(2, 'c/d')]
    with patch('source_verification.open_url', side_effect=source):
        checked = statuses(records, [r['id'] for r in records])
        assert source.urls == []
        assert next(checked) == (records[0], 'current') and next(checked) == (records[1], 'current')
    assert len(source.urls) == 1


def test_repeated_searches_stay_within_the_anonymous_limit():
    records = [pr(n) for n in range(1, 101)]
    source = Source(range(1, 101), limit=60)
    with patch('storage.clients', return_value=(bucket(records), Mock())), patch('source_verification.open_url', side_effect=source):
        for _ in range(10):
            assert len(storage.search('change')) == 30
    assert len(source.urls) == 10


def test_cleanup_of_many_records_stays_within_the_anonymous_limit():
    records = [pr(n) for n in range(1, 101)] + [pr(n, 'x/gone') for n in range(1, 101)]
    s3, source = bucket(records), Source(range(2, 101), limit=60, gone=('x/gone',))
    with patch('storage.clients', return_value=(s3, Mock())), patch('source_verification.open_url', side_effect=source):
        assert storage.cleanup_unavailable() == 101
    assert len(source.urls) == 3
    deleted = {call.kwargs['Key'] for call in s3.delete_object.call_args_list}
    assert deleted == {storage._record_key(r['id']) for r in [records[0]] + records[100:]}


class Growing(Source):
    """A new item is opened after the first page is read."""
    def __call__(self, request):
        response = super().__call__(request)
        if len(self.urls) == 1:
            self.numbers.append(self.numbers[-1] + 1)
        return response


@pytest.mark.parametrize('module,config', [(github, {'repository': 'a/b'}), (gitlab, {'project': 'a/b'})])
def test_item_opened_during_collection_does_not_fail_it(module, config):
    source = Growing(range(1, 151))
    with patch(module.__name__ + '.open_url', side_effect=source):
        records = module.collect(config)
    assert [int(r['id'].rsplit(':', 1)[1]) for r in records] == list(range(1, 152))


@pytest.mark.parametrize('code,headers,body,expected', [
    (429, {}, b'', True), (403, {'x-ratelimit-remaining': '0'}, b'', True), (403, {'retry-after': '60'}, b'', True),
    (403, {}, b'{"message":"API Rate Limit exceeded"}', True), (403, {'x-ratelimit-remaining': '1'}, b'forbidden', False),
    (404, {'x-ratelimit-remaining': '0'}, b'', False), (500, {'retry-after': '1'}, b'rate limit', False),
])
def test_rate_limited(code, headers, body, expected):
    assert rate_limited(HTTPError('https://api.github.com', code, 'x', headers, io.BytesIO(body))) is expected


def test_rate_limited_ignores_other_errors():
    assert rate_limited(OSError('rate limit')) is False


LIMIT = 'The source API rate limit was reached. Try again after it resets.'
COLLECT = json.dumps({'connector': 'github', 'config': {'repository': 'a/b'}})
LOCAL = {'Host': '127.0.0.1:8765', 'Origin': 'http://127.0.0.1:8765'}


@pytest.mark.parametrize('method,path,target,body', [
    ('GET', '/api/search?q=word', 'app.search', None),
    ('POST', '/api/cleanup-unavailable', 'app.cleanup_unavailable', ''),
    ('POST', '/api/collect', 'connectors.github.collect', COLLECT),
])
def test_rate_limit_is_reported(client, method, path, target, body):  # noqa: F811
    with patch(target, side_effect=limited('https://api.github.com')):
        response, data = request(client, method, path, body, LOCAL)
    assert response.status == 503 and json.loads(data) == {'error': LIMIT}


@pytest.mark.parametrize('body', ['[]', '"x"', '1', 'null'])
def test_collect_rejects_a_payload_that_is_not_an_object(client, body):  # noqa: F811
    response, data = request(client, 'POST', '/api/collect', body)
    assert response.status == 400 and json.loads(data) == {'error': 'Invalid connector or configuration'}


@pytest.mark.parametrize('error', [KeyError('number'), AttributeError('x'), http.client.IncompleteRead(b'')])
def test_collect_reports_a_malformed_source_response(client, error):  # noqa: F811
    with patch('connectors.github.collect', side_effect=error):
        response, data = request(client, 'POST', '/api/collect', COLLECT)
    assert response.status == 502 and json.loads(data)['error'].startswith('Unable to fetch or store data.')


@pytest.mark.parametrize('method,path,target,body', [
    ('GET', '/api/search?q=word', 'app.search', None),
    ('POST', '/api/cleanup-unavailable', 'app.cleanup_unavailable', ''),
])
def test_unexpected_error_still_gets_a_response(client, capsys, method, path, target, body):  # noqa: F811
    with patch(target, side_effect=http.client.IncompleteRead(b'')):
        response, data = request(client, method, path, body, LOCAL)
    assert response.status == 502
    with patch(target, side_effect=RuntimeError('secret')):
        response, data = request(client, method, path, body, LOCAL)
    assert response.status == 500 and json.loads(data) == {'error': 'Unexpected server error'}
    logged = capsys.readouterr().err
    assert 'RuntimeError' in logged and 'secret' not in logged


def test_error_after_the_response_started_does_not_send_a_second_one(client):  # noqa: F811
    import app
    original = app.Handler.send
    calls = []
    def send(self, status, *args):
        calls.append(status)
        original(self, status, *args)
        raise RuntimeError('late')
    with patch('app.search', return_value=[]), patch.object(app.Handler, 'send', send):
        response, data = request(client, 'GET', '/api/search?q=word')
    assert response.status == 200 and json.loads(data) == {'records': []}
    assert calls == [200]


def test_mcp_reports_the_rate_limit():
    import mcp_server
    with patch('mcp_server.search', side_effect=limited('https://api.github.com')):
        assert mcp_server.search_context('word') == {'error': LIMIT}
