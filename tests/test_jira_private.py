import io
import json
import urllib.error
from unittest.mock import Mock, patch
import pytest
from botocore.exceptions import ClientError
from auth import jira_private as private

SITE = 'abcdef12-2222-4333-8444-555555555555'
BASE = f'https://api.atlassian.com/ex/jira/{SITE}'
ORIGIN = 'https://acme.atlassian.net'
SITES = [{'id': SITE, 'url': ORIGIN, 'name': 'Acme', 'scopes': ['read:jira-work']}]
PROJECT = {'id': '10000', 'key': 'ENG'}
KEY = f'private/jira/{SITE}/10000.json'


def issue(id='10001', number=1, **fields):
    return {'id': id, 'key': f'ENG-{number}', 'fields': {'summary': 'Secret title', 'description': 'Secret body', 'updated': '2026-01-01T00:00:00.000+0000', 'project': {'id': '10000', 'key': 'ENG'}, **fields}}


def record(id='10001', number=1, **changes):
    return {'id': id, 'key': f'ENG-{number}', 'project_id': '10000', 'title': 'Secret title', 'body': 'Secret body', 'url': f'{ORIGIN}/browse/ENG-{number}', 'updated_at': '2026-01-01T00:00:00.000+0000', **changes}


def http_error(code):
    return urllib.error.HTTPError('https://api.atlassian.com', code, 'error', {}, None)


def stored(items, **changes):
    return {'Body': io.BytesIO(json.dumps({'visibility': 'private', 'cloud_id': SITE, 'project_id': '10000', 'records': items, **changes}).encode())}


def provider(*pages):
    return [SITES, PROJECT, *pages]


def test_record_keeps_only_validated_fields():
    assert private._record({**issue(), 'self': 'x', 'fields': {**issue()['fields'], 'assignee': {'emailAddress': 'private'}}}, '10000', 'ENG', ORIGIN) == record()
    assert private._record(issue(description=None), '10000', 'ENG', ORIGIN) == record(body='')
    assert private._record({'id': '10001', 'key': 'ENG-1', 'fields': {'summary': 's', 'updated': 'u', 'project': {'id': '10000'}}}, '10000', 'ENG', ORIGIN)['body'] == ''


@pytest.mark.parametrize('item', [
    None, {**issue(), 'id': 'x'}, {**issue(), 'id': '01'}, {**issue(), 'id': 1}, {**issue(), 'key': 'OPS-1'}, {**issue(), 'key': 'ENG-0'}, {**issue(), 'key': 'ENG-1x'},
    {**issue(), 'fields': None}, issue(project=None), issue(project={'id': '10002'}), issue(summary=None), issue(updated=1), issue(description={'type': 'doc'}),
])
def test_record_rejects_invalid_issue(item):
    with pytest.raises(ValueError, match='^Invalid issue$'):
        private._record(item, '10000', 'ENG', ORIGIN)


@pytest.mark.parametrize('sites', [
    {}, [], [{'id': 'other'}], [{**SITES[0], 'scopes': []}], [{**SITES[0], 'scopes': None}], [{**SITES[0], 'url': 'http://acme.atlassian.net'}],
    [{**SITES[0], 'url': 'https://acme.atlassian.net.evil'}], [{**SITES[0], 'url': 'https://acme.atlassian.net/'}], [{**SITES[0], 'url': None}],
])
def test_site_must_be_granted_jira_site(sites):
    with patch('auth.jira_private._get', return_value=sites), pytest.raises(ValueError, match='^(Jira site unavailable|Invalid site response)$'):
        private._site('token', SITE)


def test_site_returns_origin_and_skips_other_entries():
    with patch('auth.jira_private._get', return_value=['bad', {'id': 'other'}, *SITES]) as get:
        assert private._site('token', SITE) == ORIGIN
    get.assert_called_once_with('token', 'https://api.atlassian.com/oauth/token/accessible-resources')


@pytest.mark.parametrize('cloud_id', ['bad', SITE.upper(), None, 1, SITE + '/x'])
def test_cloud_id_must_be_canonical_uuid(cloud_id):
    with pytest.raises(ValueError, match='^Invalid site$'):
        private.collect('token', cloud_id, 'ENG')


@pytest.mark.parametrize('key', ['eng', '1ENG', 'ENG-1', 'A' * 11, '', None, 'ENG/../x'])
def test_project_key_is_validated_before_request(key):
    with patch('auth.jira_private._get', return_value=SITES) as get, pytest.raises(ValueError, match='^Invalid project$'):
        private.collect('token', SITE, key)
    assert get.call_count == 1


@pytest.mark.parametrize('project', [None, {'id': '10000', 'key': 'OPS'}, {'id': 10000, 'key': 'ENG'}, {'id': 'x', 'key': 'ENG'}])
def test_project_response_is_validated(project):
    with patch('auth.jira_private._get', side_effect=[SITES, project]), pytest.raises(ValueError, match='^Invalid project$'):
        private.collect('token', SITE, 'ENG')


def test_project_not_visible_is_unavailable_and_other_errors_raise():
    with patch('auth.jira_private._get', side_effect=[SITES, http_error(404)]), pytest.raises(ValueError, match='^Project unavailable$'):
        private.collect('token', SITE, 'ENG')
    with patch('auth.jira_private._get', side_effect=[SITES, http_error(500)]), pytest.raises(urllib.error.HTTPError):
        private.collect('token', SITE, 'ENG')


def test_collect_pages_and_writes_snapshot_after_last_page():
    s3 = Mock()
    pages = [{'issues': [issue()], 'nextPageToken': 'p2', 'isLast': False}, {'issues': [issue('10002', 2)], 'isLast': True}]
    with patch('auth.jira_private._get', side_effect=provider(*pages)) as get, patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'ENG') == 2
    urls = [call.args[1] for call in get.call_args_list]
    assert urls[1] == BASE + '/rest/api/2/project/ENG'
    assert urls[2] == BASE + '/rest/api/2/search/jql?jql=project+%3D+10000+ORDER+BY+id&fields=summary%2Cdescription%2Cupdated%2Cproject&maxResults=100'
    assert urls[3] == urls[2] + '&nextPageToken=p2'
    assert all(call.args[0] == 'token' for call in get.call_args_list)
    stored_body = json.loads(s3.put_object.call_args.kwargs['Body'])
    assert stored_body == {'visibility': 'private', 'cloud_id': SITE, 'project_id': '10000', 'records': [record(), record('10002', 2)]}
    assert s3.put_object.call_args.kwargs | {'Body': None} == {'Bucket': 'team-context-records', 'Key': KEY, 'Body': None, 'ContentType': 'application/json'}


def test_collect_stops_without_next_token_and_keeps_unicode():
    s3 = Mock()
    with patch('auth.jira_private._get', side_effect=provider({'issues': [issue(summary='비밀')]})), patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'ENG') == 1
    assert '비밀'.encode() in s3.put_object.call_args.kwargs['Body']


@pytest.mark.parametrize('page', [None, {'issues': None}, {'issues': [issue()] * 101}, {'issues': [], 'nextPageToken': ''}, {'issues': [], 'nextPageToken': 1}])
def test_collect_rejects_invalid_page(page):
    s3 = Mock()
    with patch('auth.jira_private._get', side_effect=provider(page)), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Invalid issue page$'):
        private.collect('token', SITE, 'ENG')
    s3.put_object.assert_not_called()


def test_collect_rejects_repeated_token_and_issue():
    s3 = Mock()
    pages = [{'issues': [], 'nextPageToken': 'a'}, {'issues': [], 'nextPageToken': 'a'}]
    with patch('auth.jira_private._get', side_effect=provider(*pages)), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Invalid issue page$'):
        private.collect('token', SITE, 'ENG')
    with patch('auth.jira_private._get', side_effect=provider({'issues': [issue(), issue()]})), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Repeated issue$'):
        private.collect('token', SITE, 'ENG')
    s3.put_object.assert_not_called()


def test_collect_fails_closed_after_ten_pages():
    s3 = Mock()
    pages = [{'issues': [], 'nextPageToken': f'p{n}'} for n in range(10)]
    with patch('auth.jira_private._get', side_effect=provider(*pages)), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Collection exceeds 10 pages$'):
        private.collect('token', SITE, 'ENG')
    s3.put_object.assert_not_called()
    pages[-1] = {'issues': []}
    with patch('auth.jira_private._get', side_effect=provider(*pages)), patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'ENG') == 0


def test_collect_rejects_oversized_snapshot():
    s3 = Mock()
    with patch('auth.jira_private.MAX_BYTES', 300), patch('auth.jira_private._get', side_effect=provider({'issues': [issue(description='x' * 300)]})), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Snapshot too large$'):
        private.collect('token', SITE, 'ENG')
    s3.put_object.assert_not_called()


def test_get_bounds_response_and_sends_bearer():
    response = Mock(); response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
    response.read.return_value = b'[1]'
    with patch('auth.jira_private.open_url', return_value=response) as open_url:
        assert private._get('token', 'https://api.atlassian.com/x') == [1]
    request = open_url.call_args.args[0]
    assert request.full_url == 'https://api.atlassian.com/x' and request.get_header('Authorization') == 'Bearer token' and request.get_header('Accept') == 'application/json'
    response.read.assert_called_once_with(private.MAX_BYTES + 1)
    response.read.return_value = b'x' * (private.MAX_BYTES + 1)
    with patch('auth.jira_private.open_url', return_value=response), pytest.raises(ValueError, match='^Jira response too large$'):
        private._get('token', 'https://api.atlassian.com/x')
    response.read.return_value = b'"' + b'x' * (private.MAX_BYTES - 2) + b'"'
    with patch('auth.jira_private.open_url', return_value=response):
        assert len(private._get('token', 'https://api.atlassian.com/x')) == private.MAX_BYTES - 2


def test_search_revalidates_each_match():
    s3 = Mock()
    s3.get_object.return_value = stored([record('10003', 3, title='other', body='other'), record('10004', 4), record(), record('10002', 2), record('10005', 5), record('10006', 6)])
    current = [http_error(404), issue(), issue('10002', 2, summary='Secret edited'), issue('10005', 5, project={'id': '10009'}), issue('10006', 6)]
    with patch('auth.jira_private._get', side_effect=[SITES, PROJECT, *current]) as get, patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'ENG', ' SECRET ') == [record(), record('10006', 6)]
    assert [call.args for call in get.call_args_list[2:]] == [('token', f'{BASE}/rest/api/2/issue/{n}?fields=summary,description,updated,project') for n in ('10004', '10001', '10002', '10005', '10006')]
    s3.get_object.assert_called_once_with(Bucket='team-context-records', Key=KEY)


def test_search_raises_other_errors_and_caps_results():
    s3 = Mock()
    s3.get_object.return_value = stored([record()])
    with patch('auth.jira_private._get', side_effect=[SITES, PROJECT, http_error(500)]), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(urllib.error.HTTPError):
        private.search('token', SITE, 'ENG', 'secret')
    records = [record(str(10001 + n), n + 1) for n in range(31)]
    s3.get_object.return_value = stored(records)
    with patch('auth.jira_private._get', side_effect=[SITES, PROJECT, *[issue(str(10001 + n), n + 1) for n in range(30)]]), patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'ENG', 'secret') == records[:30]


@pytest.mark.parametrize('query', ['', ' a ', 'x' * 101, None])
def test_search_rejects_invalid_query(query):
    with patch('auth.jira_private._get') as get, pytest.raises(ValueError, match='^Invalid search query$'):
        private.search('token', SITE, 'ENG', query)
    get.assert_not_called()


def test_search_accepts_query_limits_and_missing_snapshot():
    s3 = Mock()
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
    for query in ['ab', 'x' * 100]:
        with patch('auth.jira_private._get', side_effect=[SITES, PROJECT]), patch('auth.jira_private.clients', return_value=(s3, Mock())):
            assert private.search('token', SITE, 'ENG', query) == []
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'AccessDenied'}}, 'GetObject')
    with patch('auth.jira_private._get', side_effect=[SITES, PROJECT]), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ClientError):
        private.search('token', SITE, 'ENG', 'secret')


@pytest.mark.parametrize('snapshot', [
    {'visibility': 'public'}, {'cloud_id': 'other'}, {'project_id': '10002'}, {'records': None}, {'records': [record()] * 1001},
    {'records': [None]}, {'records': [record(id=1)]}, {'records': [record(id='x')]}, {'records': [record(project_id='10002')]}, {'records': [record(title=None)]}, {'records': [record(body=None)]},
])
def test_search_rejects_tampered_snapshot(snapshot):
    s3 = Mock()
    s3.get_object.return_value = stored([record()], **snapshot)
    with patch('auth.jira_private._get', side_effect=[SITES, PROJECT]), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Invalid snapshot$'):
        private.search('token', SITE, 'ENG', 'secret')


def test_search_accepts_snapshot_at_limits_and_rejects_oversized():
    s3 = Mock()
    s3.get_object.return_value = stored([record(title='x', body='y')] * 1000)
    with patch('auth.jira_private._get', side_effect=[SITES, PROJECT]), patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'ENG', 'secret') == []
    s3.get_object.return_value = stored([])
    with patch('auth.jira_private.MAX_BYTES', 10), patch('auth.jira_private._get', side_effect=[SITES, PROJECT]), patch('auth.jira_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Snapshot too large$'):
        private.search('token', SITE, 'ENG', 'secret')


def test_key_requires_numeric_project_id():
    assert private._key(SITE, '10000') == KEY
    for value in ['x', '0', None, '1/2']:
        with pytest.raises(ValueError, match='^Invalid project$'): private._key(SITE, value)


def test_collect_accepts_full_page_and_stops_on_is_last():
    s3 = Mock()
    issues = [issue(str(10001 + n), n + 1) for n in range(100)]
    with patch('auth.jira_private._get', side_effect=provider({'issues': issues, 'nextPageToken': 'more', 'isLast': True})) as get, patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'ENG') == 100
    assert get.call_count == 3


def test_snapshot_limits_are_inclusive():
    s3 = Mock()
    page = {'issues': [issue()]}
    size = len(json.dumps({'visibility': 'private', 'cloud_id': SITE, 'project_id': '10000', 'records': [record()]}, ensure_ascii=False).encode())
    with patch('auth.jira_private.MAX_BYTES', size), patch('auth.jira_private._get', side_effect=provider(page)), patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'ENG') == 1
    body = s3.put_object.call_args.kwargs['Body']
    stream = Mock(); stream.read.return_value = body
    s3.get_object.return_value = {'Body': stream}
    with patch('auth.jira_private.MAX_BYTES', len(body)), patch('auth.jira_private._get', side_effect=[SITES, PROJECT, issue()]), patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'ENG', 'secret') == [record()]
    stream.read.assert_called_once_with(len(body) + 1)


def test_search_passes_token_and_joins_title_and_body():
    s3 = Mock()
    s3.get_object.return_value = stored([record(title='alpha', body='beta')])
    with patch('auth.jira_private._get', side_effect=[SITES, PROJECT, issue(summary='alpha', description='beta')]) as get, patch('auth.jira_private.clients', return_value=(s3, Mock())):
        assert private.search('viewer', SITE, 'ENG', 'ha be') == [record(title='alpha', body='beta')]
    assert [call.args for call in get.call_args_list] == [('viewer', 'https://api.atlassian.com/oauth/token/accessible-resources'), ('viewer', BASE + '/rest/api/2/project/ENG'), ('viewer', BASE + '/rest/api/2/issue/10001?fields=summary,description,updated,project')]
