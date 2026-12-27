import base64
import hashlib
import io
import json
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, quote, urlparse
import pytest

from auth import teams, teams_preview
from auth.sessions import Sessions


class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


def test_pkce_authorize_and_exchange_once():
    auth = teams.Authorization('client', 'http://127.0.0.1/callback')
    url = urlparse(auth.url())
    assert url.scheme == 'https' and url.netloc == 'login.microsoftonline.com'
    assert url.path == '/organizations/oauth2/v2.0/authorize'
    assert parse_qs(url.query) == {'client_id': ['client'], 'redirect_uri': ['http://127.0.0.1/callback'], 'response_type': ['code'], 'scope': [teams.SCOPES], 'state': [auth._state], 'code_challenge_method': ['S256'], 'code_challenge': [base64.urlsafe_b64encode(hashlib.sha256(auth._verifier.encode()).digest()).rstrip(b'=').decode()]}
    with patch('auth.teams.open_url', return_value=Response(b'{"access_token":"a","refresh_token":"r"}')) as send:
        assert auth.exchange(auth._state, 'code') == {'access_token': 'a', 'refresh_token': 'r'}
    req = send.call_args.args[0]
    assert req.full_url == teams.BASE + '/token' and req.method == 'POST'
    assert req.get_header('Content-type') == 'application/x-www-form-urlencoded'
    assert req.get_header('Accept') == 'application/json'
    assert parse_qs(req.data.decode()) == {'grant_type': ['authorization_code'], 'client_id': ['client'], 'redirect_uri': ['http://127.0.0.1/callback'], 'code': ['code'], 'code_verifier': [auth._verifier]}
    with pytest.raises(ValueError): auth.exchange(auth._state, 'code')


def test_refresh_uses_fixed_endpoint_and_scopes():
    with patch('auth.teams.open_url', return_value=Response(b'{"access_token":"new","refresh_token":"next"}')) as send:
        assert teams.refresh('client', 'old') == {'access_token': 'new', 'refresh_token': 'next'}
    assert parse_qs(send.call_args.args[0].data.decode()) == {'grant_type': ['refresh_token'], 'client_id': ['client'], 'refresh_token': ['old'], 'scope': [teams.SCOPES]}


@pytest.mark.parametrize('payload', [[], {}, {'access_token': '', 'refresh_token': 'r'}, {'access_token': 1, 'refresh_token': 'r'}, {'access_token': 'a', 'refresh_token': ''}, {'access_token': 'a', 'refresh_token': 1}])
def test_reject_invalid_tokens(payload):
    with patch('auth.teams.open_url', return_value=Response(json.dumps(payload).encode())):
        with pytest.raises(ValueError, match='Invalid token response'): teams.refresh('client', 'r')


def test_session_namespace_is_separate():
    microsoft = Sessions(teams.Authorization, teams.refresh, 'teams')
    session = 'a' * 43
    with patch('auth.sessions.session_store.get', return_value=None) as get:
        assert not microsoft.connected(session)
    get.assert_called_once_with(session, namespace='teams')
    with patch('auth.sessions.secrets.token_urlsafe', return_value=session):
        _, url = microsoft.start('client', 'http://127.0.0.1/callback')
    assert url.startswith(teams.BASE + '/authorize?')


def test_graph_previews_use_fixed_urls_and_bearer():
    team = '12345678-1234-1234-1234-123456789abc'
    previews = [
        (lambda: teams_preview.teams('token'), 'https://graph.microsoft.com/v1.0/me/joinedTeams', {}),
        (lambda: teams_preview.channels('token', team),
         'https://graph.microsoft.com/v1.0/teams/' + team + '/channels?$select=id,displayName,membershipType',
         {'standard': True}),
    ]
    body = b'{"value":[{"id":"id","displayName":"name","secret":"ignored","membershipType":"standard"}]}'
    for fn, expected, extra in previews:
        with patch('auth.teams_preview.open_url', return_value=Response(body)) as send:
            assert fn() == [{'id': 'id', 'name': 'name', **extra}]
        req = send.call_args.args[0]
        assert req.full_url == expected and req.get_header('Authorization') == 'Bearer token'
        assert req.get_header('Accept') == 'application/json'


@pytest.mark.parametrize('team', ['', 'bad', None, '12345678-1234-1234-1234-123456789ABC', '../me'])
def test_reject_team_path_injection(team):
    with patch('auth.teams_preview.open_url') as send:
        with pytest.raises(ValueError, match='Invalid team ID'): teams_preview.channels('token', team)
        send.assert_not_called()


@pytest.mark.parametrize('payload', [[], {}, {'value': None}, {'value': {}}])
def test_reject_invalid_graph_response(payload):
    with patch('auth.teams_preview.open_url', return_value=Response(json.dumps(payload).encode())):
        with pytest.raises(ValueError, match='^Invalid Graph response$'): teams_preview.teams('token')


def test_provider_sessions_use_provider_refresh_and_isolated_references():
    from urllib.error import HTTPError
    session = 'a' * 43
    fake_auth = Mock()
    fake_auth.url.return_value = 'url'
    fake_auth.exchange.return_value = {'access_token': 'old', 'refresh_token': 'old-refresh'}
    fake_auth.client_id = 'client'
    renew = Mock(return_value={'access_token': 'new', 'refresh_token': 'next'})
    sessions = Sessions(lambda *_: fake_auth, renew, 'teams')
    with patch('auth.sessions.secrets.token_urlsafe', return_value=session), patch('auth.sessions.session_store.put') as put, patch('auth.sessions.session_store.get', return_value='id') as get, patch('auth.sessions.session_store.remove') as remove, patch('auth.sessions.vault.create', return_value='id'), patch('auth.sessions.vault.read', return_value={'client_id':'client', 'access_token':'old', 'refresh_token':'old-refresh'}), patch('auth.sessions.vault.replace') as replace, patch('auth.sessions.vault.delete') as delete:
        sessions.start('client', 'uri')
        sessions.complete(session, 'state', 'code')
        put.assert_called_once_with(session, 'id', namespace='teams')
        op = Mock(side_effect=[HTTPError('https://graph.microsoft.com', 401, 'expired', {}, None), 'ok'])
        assert sessions.use(session, op) == 'ok'
        renew.assert_called_once_with('client', 'old-refresh')
        replace.assert_called_once_with('id', {'client_id':'client', 'access_token':'new', 'refresh_token':'next'})
        assert [c.args for c in op.call_args_list] == [('old',), ('new',)]
        sessions.disconnect(session)
        assert all(c.args == (session,) and c.kwargs == {'namespace':'teams'} for c in get.call_args_list)
        remove.assert_called_once_with(session, namespace='teams')
        delete.assert_called_once_with('id')


def test_teams_asks_for_only_preview_permissions():
    assert teams.SCOPES.split() == ['offline_access', 'https://graph.microsoft.com/Team.ReadBasic.All', 'https://graph.microsoft.com/Channel.ReadBasic.All']


@pytest.mark.parametrize('team_id', [None, '01234567-89ab-cdef-0123-456789abcdef'])
def test_graph_preview_follows_continuation_with_original_query_and_token(team_id):
    endpoint = 'me/joinedTeams' if team_id is None else f'teams/{team_id}/channels'
    next_url = f'https://graph.microsoft.com/v1.0/{endpoint}?$skiptoken=a%2Bb!&$select=id,displayName'
    pages = [
        {'value': [{'id': 'first', 'displayName': 'First'}], '@odata.nextLink': next_url},
        {'value': [{'id': 'second', 'displayName': 'Second'}]},
    ]
    with patch('auth.teams_preview.open_url', side_effect=[Response(json.dumps(page).encode()) for page in pages]) as send:
        result = teams_preview.teams('token') if team_id is None else teams_preview.channels('token', team_id)
    extra = {} if team_id is None else {'standard': False}
    assert result == [{'id': 'first', 'name': 'First', **extra}, {'id': 'second', 'name': 'Second', **extra}]
    request = send.call_args.args[0]
    assert request.full_url == next_url
    assert request.get_header('Authorization') == 'Bearer token'


@pytest.mark.parametrize('target', [
    'http://graph.microsoft.com/v1.0/me/joinedTeams',
    'https://example.invalid/v1.0/me/joinedTeams',
    'https://graph.microsoft.com/v1.0/me/messages',
    'https://graph.microsoft.com/v1.0/me/joinedTeams?#fragment',
    'https://graph.microsoft.com/v1.0/me/joinedTeams?bad=\nvalue',
    'https://graph.microsoft.com/v1.0/me/joinedTeams?bad= value',
    'https://graph.microsoft.com/v1.0/me/joinedTeams?bad=\x7fvalue',
    123,
])
def test_graph_preview_rejects_invalid_continuation(target):
    body = json.dumps({'value': [], '@odata.nextLink': target}).encode()
    with patch('auth.teams_preview.open_url', return_value=Response(body)) as send:
        with pytest.raises(ValueError, match='^Invalid Graph continuation URL$'):
            teams_preview.teams('token')
    assert send.call_count == 1


def test_graph_preview_rejects_repeated_continuation():
    url = 'https://graph.microsoft.com/v1.0/me/joinedTeams'
    body = json.dumps({'value': [], '@odata.nextLink': url}).encode()
    with patch('auth.teams_preview.open_url', return_value=Response(body)) as send:
        with pytest.raises(ValueError, match='^Repeated Graph continuation URL$'):
            teams_preview.teams('token')
    send.assert_called_once()


def test_graph_preview_fails_when_tenth_page_has_continuation():
    pages = [
        Response(json.dumps({
            'value': [], '@odata.nextLink': f'https://graph.microsoft.com/v1.0/me/joinedTeams?$skip={page}',
        }).encode())
        for page in range(1, 11)
    ]
    with patch('auth.teams_preview.open_url', side_effect=pages) as send:
        with pytest.raises(ValueError, match='^Teams preview exceeds 10 pages$'):
            teams_preview.teams('token')
    assert send.call_count == 10


def test_message_preview_permission_is_opt_in(monkeypatch):
    env = 'TEAMS_ENABLE_MESSAGE_PREVIEW'
    auth = teams.Authorization('client', 'http://127.0.0.1/callback')
    with patch('auth.teams._token', return_value={}) as token:
        monkeypatch.setenv(env, 'true')
        assert parse_qs(urlparse(auth.url()).query)['scope'] == [teams.SCOPES]
        teams.refresh('client', 'refresh')
        assert token.call_args.args[0]['scope'] == teams.SCOPES

        monkeypatch.setenv(env, '1')
        expected = teams.SCOPES + ' https://graph.microsoft.com/ChannelMessage.Read.All'
        assert parse_qs(urlparse(auth.url()).query)['scope'] == [expected]
        teams.refresh('client', 'refresh')
        assert token.call_args.args[0]['scope'] == expected


TEAM_ID = '01234567-89ab-cdef-0123-456789abcdef'
CHANNEL_ID = '19:abc@thread.tacv2'


def test_standard_channel_message_previews_strip_markup_and_skip_non_messages():
    normal = {'messageType': 'message', 'deletedDateTime': None}
    page = [
        {**normal, 'body': {'contentType': 'html', 'content': '<p>Hi &amp; welcome</p><img src="ignored">'}},
        {**normal, 'body': {'contentType': 'text', 'content': 'a' * 2001}},
        {**normal, 'deletedDateTime': 'deleted'},
        {'messageType': 'systemEventMessage'},
        {**normal, 'body': {'contentType': 'text', 'content': '  '}},
        *[{**normal, 'deletedDateTime': 'deleted'}] * 15,
        {**normal, 'body': {'contentType': 'text', 'content': 'beyond 20'}},
    ]
    responses = [
        {'id': CHANNEL_ID, 'membershipType': 'standard'},
        {'value': page, '@odata.nextLink': 'unused'},
    ]
    with patch('auth.teams_preview.open_url', side_effect=[Response(json.dumps(page).encode()) for page in responses]) as send:
        assert teams_preview.messages('token', TEAM_ID, CHANNEL_ID) == [
            {'text': 'Hi & welcome'}, {'text': 'a' * 2000},
        ]
    metadata, listing = [call.args[0] for call in send.call_args_list]
    base = f'https://graph.microsoft.com/v1.0/teams/{TEAM_ID}/channels/19%3Aabc%40thread.tacv2'
    assert metadata.full_url == base + '?$select=id,membershipType'
    assert listing.full_url == base + '/messages?$top=20'
    assert all(request.get_header('Authorization') == 'Bearer token' for request in (metadata, listing))


@pytest.mark.parametrize('channel', [
    [], {'id': CHANNEL_ID, 'membershipType': 'private'},
    {'id': CHANNEL_ID, 'membershipType': 'shared'},
    {'id': 'another-channel', 'membershipType': 'standard'},
])
def test_messages_require_requested_standard_channel(channel):
    with patch('auth.teams_preview.open_url', return_value=Response(json.dumps(channel).encode())) as send:
        with pytest.raises(ValueError, match='^Standard channel required$'):
            teams_preview.messages('token', TEAM_ID, CHANNEL_ID)
    send.assert_called_once()


@pytest.mark.parametrize('channel_id', ['', '..', 'a/b', 'a%2Fb', 'a?q', 'a#b', ' a', None, 'a' * 257])
def test_invalid_channel_ids_never_call_graph(channel_id):
    with patch('auth.teams_preview.open_url') as send:
        with pytest.raises(ValueError, match='^Invalid channel ID$'):
            teams_preview.messages('token', TEAM_ID, channel_id)
    send.assert_not_called()


@pytest.mark.parametrize('page', [
    [], {'value': {}}, {'value': [None]},
    {'value': [{'messageType': 'message', 'body': {'contentType': 'html', 'content': None}}]},
    {'value': [{'messageType': 'message', 'body': {'contentType': 'unknown', 'content': 'text'}}]},
])
def test_messages_fail_on_malformed_graph_responses(page):
    channel = {'id': CHANNEL_ID, 'membershipType': 'standard'}
    responses = [Response(json.dumps(payload).encode()) for payload in (channel, page)]
    with patch('auth.teams_preview.open_url', side_effect=responses):
        with pytest.raises(ValueError, match='^Invalid Graph'):
            teams_preview.messages('token', TEAM_ID, CHANNEL_ID)


def test_graph_response_size_is_bounded():
    from unittest.mock import MagicMock
    with patch('auth.teams_preview.MAX_BYTES', 3), patch('auth.teams_preview.open_url', return_value=Response(b'1234')):
        with pytest.raises(ValueError, match='^Graph response too large$'): teams_preview.teams('token')
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'{"value":[]}'
    with patch('auth.teams_preview.open_url', return_value=response):
        assert teams_preview.teams('token') == []
    response.__enter__.return_value.read.assert_called_once_with(teams_preview.MAX_BYTES + 1)


def test_standard_channel_url_returns_encoded_channel_url():
    with patch('auth.teams_preview.open_url', return_value=Response(json.dumps({'id': CHANNEL_ID, 'membershipType': 'standard'}).encode())):
        assert teams_preview.standard_channel_url('token', TEAM_ID, CHANNEL_ID) == teams_preview.GRAPH + 'teams/' + TEAM_ID + '/channels/' + quote(CHANNEL_ID, safe='')


@pytest.mark.parametrize('body', [None, {'contentType': 'text'}, {'contentType': 'text', 'content': 1}, {'contentType': 'markdown', 'content': 'x'}])
def test_text_rejects_unknown_body(body):
    with pytest.raises(ValueError, match='^Invalid Graph message body$'): teams_preview.text(body)


def test_text_caps_plain_text():
    assert teams_preview.text({'contentType': 'text', 'content': ' ' + 'x' * 2001 + ' '}) == 'x' * 2000
    assert teams_preview.text({'contentType': 'html', 'content': '<p>a</p><p>b</p>'}) == 'a b'


def test_graph_response_at_limit_is_accepted():
    with patch('auth.teams_preview.MAX_BYTES', len(b'{"value":[]}')), patch('auth.teams_preview.open_url', return_value=Response(b'{"value":[]}')):
        assert teams_preview.teams('token') == []


@pytest.mark.parametrize('team', ['bad', TEAM_ID.upper(), None])
def test_team_path_error_message(team):
    with pytest.raises(ValueError, match='^Invalid team ID$'): teams_preview.channels('token', team)


def test_channel_id_may_start_with_uppercase():
    with patch('auth.teams_preview.open_url', return_value=Response(json.dumps({'id': 'Ab:c@thread.tacv2', 'membershipType': 'standard'}).encode())):
        assert teams_preview.standard_channel_url('token', TEAM_ID, 'Ab:c@thread.tacv2').endswith('/Ab%3Ac%40thread.tacv2')


def test_message_preview_skips_system_message_before_text():
    pages = [{'id': CHANNEL_ID, 'membershipType': 'standard'}, {'value': [{'messageType': 'systemEventMessage'}, {'messageType': 'message', 'deletedDateTime': None, 'body': {'contentType': 'text', 'content': 'hello'}}]}]
    with patch('auth.teams_preview.open_url', side_effect=[Response(json.dumps(page).encode()) for page in pages]):
        assert teams_preview.messages('token', TEAM_ID, CHANNEL_ID) == [{'text': 'hello'}]


def test_root_messages_include_only_safe_reply_ids():
    body = {'contentType': 'text', 'content': 'Original'}
    root = {'messageType': 'message', 'body': body}
    channel = {'id': CHANNEL_ID, 'membershipType': 'standard'}
    page = {'value': [{**root, 'id': '1616989510408'}, {**root, 'id': 'a/b'}]}
    responses = [Response(json.dumps(payload).encode()) for payload in (channel, page)]
    with patch('auth.teams_preview.open_url', side_effect=responses):
        assert teams_preview.messages('token', TEAM_ID, CHANNEL_ID) == [
            {'text': 'Original', 'id': '1616989510408'}, {'text': 'Original'},
        ]


def test_thread_replies_use_selected_parent_and_preserve_preview_limits():
    parent = '1616989510408'
    reply = {'id': '1616989753153', 'replyToId': parent, 'messageType': 'message',
             'body': {'contentType': 'html', 'content': '<p>Reply &amp; follow-up</p>'}}
    deleted = {**reply, 'deletedDateTime': '2026-11-30'}
    channel = {'id': CHANNEL_ID, 'membershipType': 'standard'}
    page = {'value': [reply, *[deleted] * 19, reply], '@odata.nextLink': 'unused'}
    responses = [Response(json.dumps(payload).encode()) for payload in (channel, page)]
    with patch('auth.teams_preview.open_url', side_effect=responses) as send:
        assert teams_preview.replies('token', TEAM_ID, CHANNEL_ID, parent) == [
            {'text': 'Reply & follow-up'},
        ]
    metadata, listing = [call.args[0] for call in send.call_args_list]
    base = f'https://graph.microsoft.com/v1.0/teams/{TEAM_ID}/channels/19%3Aabc%40thread.tacv2'
    assert metadata.full_url == base + '?$select=id,membershipType'
    assert listing.full_url == f'{base}/messages/{parent}/replies?$top=20'
    assert listing.get_header('Authorization') == 'Bearer token'


@pytest.mark.parametrize('reply_parent', [None, 'another-parent'])
def test_thread_replies_reject_records_from_a_different_thread(reply_parent):
    channel = {'id': CHANNEL_ID, 'membershipType': 'standard'}
    page = {'value': [{'messageType': 'message', 'replyToId': reply_parent}]}
    responses = [Response(json.dumps(payload).encode()) for payload in (channel, page)]
    with patch('auth.teams_preview.open_url', side_effect=responses):
        with pytest.raises(ValueError, match='^Graph message belongs to another thread$'):
            teams_preview.replies('token', TEAM_ID, CHANNEL_ID, 'parent')


@pytest.mark.parametrize('message_id', [None, 123, '', 'a/b', '..', 'a%2fb', 'a?b', 'a#b', 'a' * 129])
def test_invalid_parent_never_calls_graph(message_id):
    with patch('auth.teams_preview.open_url') as send:
        with pytest.raises(ValueError, match='^Invalid message ID$'):
            teams_preview.replies('token', TEAM_ID, CHANNEL_ID, message_id)
    send.assert_not_called()


def test_thread_replies_do_not_read_nonstandard_channels():
    channel = {'id': CHANNEL_ID, 'membershipType': 'private'}
    with patch('auth.teams_preview.open_url', return_value=Response(json.dumps(channel).encode())) as send:
        with pytest.raises(ValueError, match='^Standard channel required$'):
            teams_preview.replies('token', TEAM_ID, CHANNEL_ID, 'parent')
    send.assert_called_once()
