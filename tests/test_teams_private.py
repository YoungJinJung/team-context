import hashlib
import io
import json
from unittest.mock import Mock, patch
from urllib.error import HTTPError
import pytest
from botocore.exceptions import ClientError
from auth import teams_private as private

TEAM = '9cfb482a-81e3-4154-b5b9-2c805e70a02d'
OTHER = '1d7a4b0c-62f4-4f43-9a54-111111111111'
CHANNEL = '19:abc@thread.tacv2'
BASE = f'https://graph.microsoft.com/v1.0/teams/{TEAM}/channels/19%3Aabc%40thread.tacv2'
KEY = f'private/teams/{TEAM}/{hashlib.sha256(CHANNEL.encode()).hexdigest()}.json'


def message(id='100', reply_to=None, **changes):
    return {'id': id, 'replyToId': reply_to, 'messageType': 'message', 'deletedDateTime': None, 'createdDateTime': '2026-01-01T00:00:00Z', 'lastEditedDateTime': None,
            'lastModifiedDateTime': '2026-01-02T00:00:00Z', 'webUrl': f'https://teams.microsoft.com/l/message/{CHANNEL}/{id}?tenantId=t', 'body': {'contentType': 'html', 'content': '<p>Secret <b>plan</b></p>'},
            'channelIdentity': {'teamId': TEAM, 'channelId': CHANNEL}, **changes}


def record(id='100', reply_to=None, **changes):
    return {'id': id, 'reply_to': reply_to, 'team_id': TEAM, 'channel_id': CHANNEL, 'text': 'Secret  plan', 'url': f'https://teams.microsoft.com/l/message/{CHANNEL}/{id}?tenantId=t', 'updated_at': '2026-01-01T00:00:00Z', **changes}


def stored(records):
    return {'Body': io.BytesIO(json.dumps({'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': records}).encode())}


def http_error(code):
    return HTTPError('https://graph.microsoft.com', code, 'private', {}, None)


def test_record_uses_edit_time_and_plain_text():
    assert private._record(message(), TEAM, CHANNEL, None) == record()
    assert private._record(message(lastEditedDateTime='2026-03-01T00:00:00Z', lastModifiedDateTime='later'), TEAM, CHANNEL, None) == record(updated_at='2026-03-01T00:00:00Z')
    assert private._record(message('7', '100', channelIdentity=None, body={'contentType': 'text', 'content': ' hi '}), TEAM, CHANNEL, '100') == record('7', '100', text='hi')


@pytest.mark.parametrize('changes', [{'deletedDateTime': '2026-01-03T00:00:00Z'}, {'messageType': 'systemEventMessage'}, {'body': {'contentType': 'text', 'content': '  '}}])
def test_record_skips_deleted_system_and_empty_messages(changes):
    assert private._record(message(**changes), TEAM, CHANNEL, None) is None


@pytest.mark.parametrize('item, reply_to', [
    (None, None), (message(id='abc'), None), (message(id=1), None), (message(id='1' * 21), None), (message(reply_to='5'), None), (message(), '5'),
    (message(channelIdentity={'teamId': OTHER, 'channelId': CHANNEL}), None), (message(channelIdentity={'teamId': TEAM, 'channelId': '19:x@thread.tacv2'}), None), (message(channelIdentity='x'), None),
    (message(createdDateTime=None), None), (message(webUrl=None), None),
])
def test_record_rejects_unexpected_message(item, reply_to):
    with pytest.raises(ValueError, match='^Invalid Graph message$'):
        private._record(item, TEAM, CHANNEL, reply_to)


@pytest.mark.parametrize('url', ['http://teams.microsoft.com/l/message/x', 'https://teams.microsoft.com.evil/l/message/x', 'https://teams.microsoft.com/l/chat/x', 'https://teams.microsoft.com/l/message/x#y'])
def test_record_rejects_foreign_url(url):
    with pytest.raises(ValueError, match='^Invalid Graph message URL$'):
        private._record(message(webUrl=url), TEAM, CHANNEL, None)


def test_record_rejects_unknown_body():
    with pytest.raises(ValueError, match='^Invalid Graph message body$'):
        private._record(message(body={'contentType': 'markdown', 'content': 'x'}), TEAM, CHANNEL, None)


def test_collect_stores_messages_and_replies_across_pages():
    s3 = Mock()
    first = {'value': [{**message(), 'replies': [message('101', '100'), message('102', '100', deletedDateTime='x')]}], '@odata.nextLink': BASE + '/messages?$skiptoken=abc'}
    second = {'value': [message('200', messageType='systemEventMessage'), message('300')]}
    with patch('auth.teams_private.standard_channel_url', return_value=BASE) as channel, patch('auth.teams_private._request', side_effect=[first, second]) as request, patch('auth.teams_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', TEAM, CHANNEL) == 3
    channel.assert_called_once_with('token', TEAM, CHANNEL)
    assert [call.args for call in request.call_args_list] == [('token', BASE + '/messages?$top=50&$expand=replies'), ('token', BASE + '/messages?$skiptoken=abc')]
    kwargs = s3.put_object.call_args.kwargs
    assert (kwargs['Bucket'], kwargs['Key'], kwargs['ContentType']) == ('team-context-records', KEY, 'application/json')
    assert json.loads(kwargs['Body']) == {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(), record('101', '100'), record('300')]}


@pytest.mark.parametrize('pages, message_text', [
    ([[]], 'Invalid Graph response'), ([{'value': {}}], 'Invalid Graph response'), ([{'value': [message()] * 51}], 'Invalid Graph response'),
    ([{'value': [None]}], 'Invalid Graph message'), ([{'value': [{**message(), 'replies': {}}]}], 'Invalid Graph message'),
    ([{'value': [{**message(), 'replies': [], 'replies@odata.nextLink': 'x'}]}], 'Thread exceeds one reply page'),
    ([{'value': [message(), message()]}], 'Repeated Graph message'),
    ([{'value': [], '@odata.nextLink': 'https://graph.microsoft.com/v1.0/me/messages'}], 'Invalid Graph continuation URL'),
    ([{'value': [], '@odata.nextLink': 'http://graph.microsoft.com' + BASE[26:] + '/messages'}], 'Invalid Graph continuation URL'),
    ([{'value': [], '@odata.nextLink': BASE + '/messages#x'}], 'Invalid Graph continuation URL'),
    ([{'value': [], '@odata.nextLink': BASE + '/messages?a=1 b'}], 'Invalid Graph continuation URL'),
    ([{'value': [], '@odata.nextLink': None}], 'Invalid Graph continuation URL'),
    ([{'value': [], '@odata.nextLink': BASE + '/messages?$top=50&$expand=replies'}], 'Repeated Graph continuation URL'),
    ([{'value': [], '@odata.nextLink': BASE + f'/messages?p={n}'} for n in range(10)], 'Collection exceeds 10 pages'),
])
def test_collect_fails_closed_without_writing(pages, message_text):
    s3 = Mock()
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=pages), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match=f'^{message_text}$'): private.collect('token', TEAM, CHANNEL)
    s3.put_object.assert_not_called()


def test_collect_limits_are_inclusive():
    pages = [{'value': [message(str(n * 100 + i)) for i in range(50)], '@odata.nextLink': BASE + f'/messages?p={n}'} for n in range(9)] + [{'value': []}]
    s3 = Mock()
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=pages), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', TEAM, CHANNEL) == 450
    size = len(s3.put_object.call_args.kwargs['Body'])
    with patch('auth.teams_private.MAX_BYTES', size), patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=pages), patch('auth.teams_private.clients', return_value=(Mock(), Mock())):
        assert private.collect('token', TEAM, CHANNEL) == 450
    with patch('auth.teams_private.MAX_BYTES', size - 1), patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=pages), patch('auth.teams_private.clients', return_value=(Mock(), Mock())):
        with pytest.raises(ValueError, match='^Snapshot too large$'): private.collect('token', TEAM, CHANNEL)


def test_collect_keeps_non_ascii_text():
    s3 = Mock()
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', return_value={'value': [message(body={'contentType': 'text', 'content': '비밀 계획'})]}), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        private.collect('token', TEAM, CHANNEL)
    assert '비밀 계획'.encode() in s3.put_object.call_args.kwargs['Body']


def test_search_rechecks_channel_and_each_message():
    s3 = Mock()
    s3.get_object.return_value = stored([record('300', text='other'), record('400'), record(), record('101', '100')])
    with patch('auth.teams_private.standard_channel_url', return_value=BASE) as channel, patch('auth.teams_private._request', side_effect=[http_error(404), message(), message('101', '100')]) as request, patch('auth.teams_private.clients', return_value=(s3, Mock())):
        assert private.search('token', TEAM, CHANNEL, ' SECRET ') == [record(), record('101', '100')]
    channel.assert_called_once_with('token', TEAM, CHANNEL)
    assert [call.args for call in request.call_args_list] == [('token', BASE + '/messages/400'), ('token', BASE + '/messages/100'), ('token', BASE + '/messages/100/replies/101')]
    s3.get_object.assert_called_once_with(Bucket='team-context-records', Key=KEY)


@pytest.mark.parametrize('current', [http_error(403), http_error(404), http_error(410), message(deletedDateTime='x'), message(body={'contentType': 'text', 'content': 'Secret edited'}), message(lastEditedDateTime='later')])
def test_search_drops_hidden_deleted_or_edited_messages(current):
    s3 = Mock()
    s3.get_object.return_value = stored([record()])
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=[current]), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        assert private.search('token', TEAM, CHANNEL, 'secret') == []


def test_search_stops_at_thirty_and_raises_other_errors():
    s3 = Mock()
    s3.get_object.return_value = stored([record(str(n)) for n in range(1, 40)])
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=lambda token, url: message(url.rsplit('/', 1)[1])) as request, patch('auth.teams_private.clients', return_value=(s3, Mock())):
        assert len(private.search('token', TEAM, CHANNEL, 'secret')) == 30
    assert request.call_count == 30
    for error in (http_error(401), http_error(500)):
        s3.get_object.return_value = stored([record()])
        with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=error), patch('auth.teams_private.clients', return_value=(s3, Mock())):
            with pytest.raises(HTTPError): private.search('token', TEAM, CHANNEL, 'secret')


@pytest.mark.parametrize('query', [None, '', ' x ', 'x' * 101])
def test_search_rejects_query_before_network(query):
    with patch('auth.teams_private.standard_channel_url') as channel:
        with pytest.raises(ValueError, match='^Invalid search query$'): private.search('token', TEAM, CHANNEL, query)
    channel.assert_not_called()


def test_search_query_bounds_and_missing_snapshot():
    s3 = Mock()
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey', 'Message': 'private'}}, 'GetObject')
    for query in ('ab', 'a' * 100):
        with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private.clients', return_value=(s3, Mock())):
            assert private.search('token', TEAM, CHANNEL, query) == []
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'private'}}, 'GetObject')
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ClientError): private.search('token', TEAM, CHANNEL, 'secret')


def test_search_requires_standard_channel_before_reading_snapshot():
    s3 = Mock()
    with patch('auth.teams_private.standard_channel_url', side_effect=ValueError('Standard channel required')), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match='Standard channel required'): private.search('token', TEAM, CHANNEL, 'secret')
    s3.get_object.assert_not_called()


@pytest.mark.parametrize('snapshot', [
    [], {'visibility': 'public', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': []}, {'visibility': 'private', 'team_id': OTHER, 'channel_id': CHANNEL, 'records': []},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': 'x', 'records': []}, {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': {}},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [{'id': '1', 'reply_to': None, 'team_id': TEAM, 'channel_id': CHANNEL, 'text': 'x'}] * 10001},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [None]},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(id='../x')]},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(id=1)]},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(reply_to='../x')]},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(reply_to=5)]},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(team_id=OTHER)]},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(channel_id='x')]},
    {'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [record(text=None)]},
])
def test_search_rejects_tampered_snapshot(snapshot):
    s3 = Mock()
    s3.get_object.return_value = {'Body': io.BytesIO(json.dumps(snapshot).encode())}
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match='^Invalid snapshot$'): private.search('token', TEAM, CHANNEL, 'secret')


def test_snapshot_limits_are_inclusive_and_read_is_bounded():
    raw = json.dumps({'visibility': 'private', 'team_id': TEAM, 'channel_id': CHANNEL, 'records': [{'id': str(n), 'reply_to': None, 'team_id': TEAM, 'channel_id': CHANNEL, 'text': 'x'} for n in range(1, 10001)]}).encode()
    stream = Mock()
    stream.read.return_value = raw
    s3 = Mock()
    s3.get_object.return_value = {'Body': stream}
    with patch('auth.teams_private.MAX_BYTES', len(raw)), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        assert len(private._snapshot(TEAM, CHANNEL)) == 10000
    stream.read.assert_called_once_with(len(raw) + 1)
    with patch('auth.teams_private.MAX_BYTES', len(raw) - 1), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match='^Snapshot too large$'): private._snapshot(TEAM, CHANNEL)


def test_key_requires_canonical_team():
    with pytest.raises(ValueError, match='Invalid team ID'): private._key('bad', CHANNEL)
    assert private._key(TEAM, CHANNEL) == KEY


def test_continuation_url_control_characters():
    s3 = Mock()
    pages = [{'value': [], '@odata.nextLink': BASE + '/messages?$skiptoken=a!b'}, {'value': []}]
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', side_effect=pages), patch('auth.teams_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', TEAM, CHANNEL) == 0
    with patch('auth.teams_private.standard_channel_url', return_value=BASE), patch('auth.teams_private._request', return_value={'value': [], '@odata.nextLink': BASE + '/messages?a=\x7f'}), patch('auth.teams_private.clients', return_value=(Mock(), Mock())):
        with pytest.raises(ValueError, match='^Invalid Graph continuation URL$'): private.collect('token', TEAM, CHANNEL)
