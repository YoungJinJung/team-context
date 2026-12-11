import io
import json
import urllib.error
from unittest.mock import Mock, patch
import pytest
from botocore.exceptions import ClientError
from auth import confluence_private as private

SITE = 'abcdef12-2222-4333-8444-555555555555'
BASE = f'https://api.atlassian.com/ex/confluence/{SITE}'
ORIGIN = 'https://acme.atlassian.net'
SITES = [{'id': SITE, 'url': ORIGIN, 'name': 'Acme', 'scopes': ['read:page:confluence']}]
SPACE = {'results': [{'id': '98304', 'key': 'TEAM'}]}
KEY = f'private/confluence/{SITE}/98304.json'
LIST = f'/wiki/api/v2/spaces/98304/pages'


def page(id='65537', **changes):
    return {'id': id, 'status': 'current', 'title': 'Secret title', 'spaceId': '98304', 'version': {'number': 3}, 'body': {'storage': {'representation': 'storage', 'value': '<p>Secret</p><p><b>body</b></p>'}}, **changes}


def record(id='65537', **changes):
    return {'id': id, 'space_id': '98304', 'title': 'Secret title', 'body': 'Secret body', 'url': f'{ORIGIN}/wiki/spaces/TEAM/pages/{id}', 'version': 3, **changes}


def http_error(code):
    return urllib.error.HTTPError('https://api.atlassian.com', code, 'error', {}, None)


def stored(items, **changes):
    return {'Body': io.BytesIO(json.dumps({'visibility': 'private', 'cloud_id': SITE, 'space_id': '98304', 'records': items, **changes}).encode())}


def provider(*pages):
    return [SITES, SPACE, *pages]


def test_record_keeps_only_validated_fields_and_plain_text():
    assert private._record({**page(), 'authorId': 'private', '_links': {'webui': '/x'}}, '98304', 'TEAM', ORIGIN) == record()
    assert private._record(page(body={'storage': {'value': 'x' * 3000}}), '98304', 'TEAM', ORIGIN)['body'] == 'x' * 2000


@pytest.mark.parametrize('item', [
    None, page(id='x'), page(id='01'), page(id=1), page(spaceId='1'), page(status='trashed'), page(status=None), page(title=None),
    page(version=None), page(version={'number': '3'}), page(version={'number': True}), page(body=None), page(body={'storage': None}), page(body={'storage': {'value': None}}),
])
def test_record_rejects_invalid_page(item):
    with pytest.raises(ValueError, match='^Invalid page$'):
        private._record(item, '98304', 'TEAM', ORIGIN)


@pytest.mark.parametrize('operation', [lambda: private.collect('token', SITE, 'TEAM'), lambda: private.search('token', SITE, 'TEAM', 'secret')])
def test_site_requires_confluence_page_scope(operation):
    with patch('auth.jira_private._get', return_value=[{**SITES[0], 'scopes': ['read:jira-work']}]), pytest.raises(ValueError, match='^Confluence site unavailable$'):
        operation()


@pytest.mark.parametrize('cloud_id', ['bad', SITE.upper(), None])
def test_cloud_id_must_be_canonical_uuid(cloud_id):
    with patch('auth.jira_private._get') as get, pytest.raises(ValueError, match='^Invalid site$'):
        private.collect('token', cloud_id, 'TEAM')
    get.assert_not_called()


@pytest.mark.parametrize('key', ['', 'A-B', '~user', 'x' * 256, None, 'TEAM&keys=OTHER'])
def test_space_key_is_validated_before_request(key):
    with patch('auth.jira_private._get', return_value=SITES) as get, pytest.raises(ValueError, match='^Invalid space$'):
        private.collect('token', SITE, key)
    assert get.call_count == 1


@pytest.mark.parametrize('space', [None, {}, {'results': None}, {'results': [{'id': '1', 'key': 'TEAM'}] * 2}, {'results': [None]}, {'results': [{'id': '1', 'key': 'OTHER'}]}, {'results': [{'id': 1, 'key': 'TEAM'}]}, {'results': [{'id': 'x', 'key': 'TEAM'}]}])
def test_space_response_is_validated(space):
    with patch('auth.jira_private._get', side_effect=[SITES, space]), pytest.raises(ValueError, match='^Invalid space$'):
        private.collect('token', SITE, 'TEAM')


def test_unlisted_space_is_unavailable():
    with patch('auth.jira_private._get', side_effect=[SITES, {'results': []}]), pytest.raises(ValueError, match='^Space unavailable$'):
        private.collect('token', SITE, 'TEAM')


def test_collect_follows_next_link_and_writes_snapshot_after_last_page():
    s3 = Mock()
    pages = [{'results': [page()], '_links': {'next': LIST + '?cursor=abc&limit=100'}}, {'results': [page('65538')], '_links': {}}]
    with patch('auth.jira_private._get', side_effect=provider(*pages)) as get, patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'TEAM') == 2
    assert [call.args for call in get.call_args_list] == [('token', 'https://api.atlassian.com/oauth/token/accessible-resources'), ('token', BASE + '/wiki/api/v2/spaces?keys=TEAM'),
        ('token', BASE + LIST + '?body-format=storage&limit=100'), ('token', BASE + LIST + '?cursor=abc&limit=100')]
    assert json.loads(s3.put_object.call_args.kwargs['Body']) == {'visibility': 'private', 'cloud_id': SITE, 'space_id': '98304', 'records': [record(), record('65538')]}
    assert s3.put_object.call_args.kwargs | {'Body': None} == {'Bucket': 'team-context-records', 'Key': KEY, 'Body': None, 'ContentType': 'application/json'}


def test_collect_accepts_full_page_without_links_and_keeps_unicode():
    s3 = Mock()
    with patch('auth.jira_private._get', side_effect=provider({'results': [page(str(65537 + n), title='비밀') for n in range(100)]})), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'TEAM') == 100
    assert '비밀'.encode() in s3.put_object.call_args.kwargs['Body']


@pytest.mark.parametrize('listing', [
    None, {'results': None}, {'results': [page()] * 101}, {'results': [], '_links': {'next': 1}}, {'results': [], '_links': {'next': ''}},
    {'results': [], '_links': {'next': 'https://evil.example' + LIST + '?cursor=a'}}, {'results': [], '_links': {'next': '/wiki/api/v2/spaces/1/pages?cursor=a'}},
    {'results': [], '_links': {'next': LIST}}, {'results': [], '_links': {'next': LIST + '?cursor=a b'}}, {'results': [], '_links': {'next': LIST + '?cursor=a\x7f'}},
    {'results': [], '_links': {'next': LIST + '?cursor=a#x'}}, {'results': [], '_links': {'next': LIST + '/../x?cursor=a'}},
])
def test_collect_rejects_invalid_listing(listing):
    s3 = Mock()
    with patch('auth.jira_private._get', side_effect=provider(listing)), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Invalid page list$'):
        private.collect('token', SITE, 'TEAM')
    s3.put_object.assert_not_called()


def test_collect_accepts_printable_next_link_characters():
    s3 = Mock()
    pages = [{'results': [], '_links': {'next': LIST + '?cursor=a!~'}}, {'results': []}]
    with patch('auth.jira_private._get', side_effect=provider(*pages)), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'TEAM') == 0


def test_collect_rejects_repeated_link_and_page():
    s3 = Mock()
    pages = [{'results': [], '_links': {'next': LIST + '?cursor=a'}}, {'results': [], '_links': {'next': LIST + '?cursor=a'}}]
    with patch('auth.jira_private._get', side_effect=provider(*pages)), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Invalid page list$'):
        private.collect('token', SITE, 'TEAM')
    with patch('auth.jira_private._get', side_effect=provider({'results': [page(), page()]})), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Repeated page$'):
        private.collect('token', SITE, 'TEAM')
    s3.put_object.assert_not_called()


def test_collect_fails_closed_after_ten_pages():
    s3 = Mock()
    pages = [{'results': [], '_links': {'next': LIST + f'?cursor={n}'}} for n in range(10)]
    with patch('auth.jira_private._get', side_effect=provider(*pages)), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Collection exceeds 10 pages$'):
        private.collect('token', SITE, 'TEAM')
    s3.put_object.assert_not_called()
    pages[-1] = {'results': []}
    with patch('auth.jira_private._get', side_effect=provider(*pages)), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'TEAM') == 0


def test_snapshot_limits_are_inclusive():
    s3 = Mock()
    size = len(json.dumps({'visibility': 'private', 'cloud_id': SITE, 'space_id': '98304', 'records': [record()]}, ensure_ascii=False).encode())
    with patch('auth.confluence_private.MAX_BYTES', size), patch('auth.jira_private._get', side_effect=provider({'results': [page()]})), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', SITE, 'TEAM') == 1
    with patch('auth.confluence_private.MAX_BYTES', size - 1), patch('auth.jira_private._get', side_effect=provider({'results': [page()]})), patch('auth.confluence_private.clients', return_value=(Mock(), Mock())), pytest.raises(ValueError, match='^Snapshot too large$'):
        private.collect('token', SITE, 'TEAM')
    body = s3.put_object.call_args.kwargs['Body']
    stream = Mock(); stream.read.return_value = body
    s3.get_object.return_value = {'Body': stream}
    with patch('auth.confluence_private.MAX_BYTES', len(body)), patch('auth.jira_private._get', side_effect=[SITES, SPACE, page()]), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'TEAM', 'secret') == [record()]
    stream.read.assert_called_once_with(len(body) + 1)
    stream.read.return_value = body
    with patch('auth.confluence_private.MAX_BYTES', len(body) - 1), patch('auth.jira_private._get', side_effect=[SITES, SPACE]), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Snapshot too large$'):
        private.search('token', SITE, 'TEAM', 'secret')


def test_search_revalidates_each_match():
    s3 = Mock()
    s3.get_object.return_value = stored([record('65539', title='other', body='other'), record('65540'), record(), record('65538'), record('65541'), record('65542')])
    current = [http_error(404), page(), page('65538', version={'number': 4}), page('65541', status='trashed'), page('65542')]
    with patch('auth.jira_private._get', side_effect=[SITES, SPACE, *current]) as get, patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.search('viewer', SITE, 'TEAM', ' SECRET ') == [record(), record('65542')]
    assert [call.args for call in get.call_args_list] == [('viewer', 'https://api.atlassian.com/oauth/token/accessible-resources'), ('viewer', BASE + '/wiki/api/v2/spaces?keys=TEAM')] + [('viewer', f'{BASE}/wiki/api/v2/pages/{n}?body-format=storage') for n in ('65540', '65537', '65538', '65541', '65542')]
    s3.get_object.assert_called_once_with(Bucket='team-context-records', Key=KEY)


def test_search_joins_title_and_body_raises_other_errors_and_caps():
    s3 = Mock()
    s3.get_object.return_value = stored([record(title='alpha', body='beta')])
    with patch('auth.jira_private._get', side_effect=[SITES, SPACE, page(title='alpha', body={'storage': {'value': 'beta'}})]), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'TEAM', 'ha be') == [record(title='alpha', body='beta')]
    s3.get_object.return_value = stored([record()])
    with patch('auth.jira_private._get', side_effect=[SITES, SPACE, http_error(500)]), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(urllib.error.HTTPError):
        private.search('token', SITE, 'TEAM', 'secret')
    records = [record(str(65537 + n)) for n in range(31)]
    s3.get_object.return_value = stored(records)
    with patch('auth.jira_private._get', side_effect=[SITES, SPACE, *[page(str(65537 + n)) for n in range(30)]]), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'TEAM', 'secret') == records[:30]


@pytest.mark.parametrize('query', ['', ' a ', 'x' * 101, None])
def test_search_rejects_invalid_query(query):
    with patch('auth.jira_private._get') as get, pytest.raises(ValueError, match='^Invalid search query$'):
        private.search('token', SITE, 'TEAM', query)
    get.assert_not_called()


def test_search_accepts_query_limits_and_missing_snapshot():
    s3 = Mock()
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
    for query in ['ab', 'x' * 100]:
        with patch('auth.jira_private._get', side_effect=[SITES, SPACE]), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
            assert private.search('token', SITE, 'TEAM', query) == []
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'AccessDenied'}}, 'GetObject')
    with patch('auth.jira_private._get', side_effect=[SITES, SPACE]), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(ClientError):
        private.search('token', SITE, 'TEAM', 'secret')


@pytest.mark.parametrize('snapshot', [
    {'visibility': 'public'}, {'cloud_id': 'other'}, {'space_id': '1'}, {'records': None}, {'records': [record()] * 1001},
    {'records': [None]}, {'records': [record(id=1)]}, {'records': [record(id='x')]}, {'records': [record(space_id='1')]}, {'records': [record(title=None)]}, {'records': [record(body=None)]},
])
def test_search_rejects_tampered_snapshot(snapshot):
    s3 = Mock()
    s3.get_object.return_value = stored([record()], **snapshot)
    with patch('auth.jira_private._get', side_effect=[SITES, SPACE]), patch('auth.confluence_private.clients', return_value=(s3, Mock())), pytest.raises(ValueError, match='^Invalid snapshot$'):
        private.search('token', SITE, 'TEAM', 'secret')


def test_search_accepts_snapshot_at_record_limit():
    s3 = Mock()
    s3.get_object.return_value = stored([record(title='x', body='y')] * 1000)
    with patch('auth.jira_private._get', side_effect=[SITES, SPACE]), patch('auth.confluence_private.clients', return_value=(s3, Mock())):
        assert private.search('token', SITE, 'TEAM', 'secret') == []


def test_key_requires_numeric_space_id():
    assert private._key(SITE, '98304') == KEY
    for value in ['x', '0', None, '1/2']:
        with pytest.raises(ValueError, match='^Invalid space$'): private._key(SITE, value)
