"""Read-only Teams and channel previews without persisting private records."""
from html.parser import HTMLParser
import json
import re
import uuid
import urllib.request
from urllib.parse import quote, urlsplit
from auth.transport import open_url


GRAPH = 'https://graph.microsoft.com/v1.0/'


MAX_BYTES = 2 * 1024 * 1024


def _request(token, url):
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
    with open_url(urllib.request.Request(url, headers=headers)) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError('Graph response too large')
    return json.loads(body)


def _get(token, path, *, include_membership=False):
    url = GRAPH + path
    expected_path = urlsplit(url).path
    results, visited = [], set()
    for _ in range(10):
        visited.add(url)
        data = _request(token, url)
        if not isinstance(data, dict) or not isinstance(data.get('value'), list):
            raise ValueError('Invalid Graph response')
        for item in data['value']:
            result = {'id': item['id'], 'name': item['displayName']}
            if include_membership:
                result['standard'] = item.get('membershipType') == 'standard'
            results.append(result)
        if '@odata.nextLink' not in data:
            return results

        url = data['@odata.nextLink']
        if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
            raise ValueError('Invalid Graph continuation URL')
        target = urlsplit(url)
        if (target.scheme, target.netloc, target.path) != ('https', 'graph.microsoft.com', expected_path) or '#' in url:
            raise ValueError('Invalid Graph continuation URL')
        if url in visited:
            raise ValueError('Repeated Graph continuation URL')
    raise ValueError('Teams preview exceeds 10 pages')


def teams(token):
    return _get(token, 'me/joinedTeams')


def _team_path(team_id):
    try:
        if str(uuid.UUID(team_id)) != team_id:
            raise ValueError('Invalid team ID')
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid team ID') from None
    return 'teams/' + team_id + '/channels'


def channels(token, team_id):
    path = _team_path(team_id) + '?$select=id,displayName,membershipType'
    return _get(token, path, include_membership=True)


class _MessageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def standard_channel_url(token, team_id, channel_id):
    """Return the Graph URL of a channel the requester can read, only if it is a standard channel."""
    path = _team_path(team_id)
    if not isinstance(channel_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:_@.-]{0,255}', channel_id):
        raise ValueError('Invalid channel ID')
    url = GRAPH + path + '/' + quote(channel_id, safe='')
    channel = _request(token, url + '?$select=id,membershipType')
    if not isinstance(channel, dict) or channel.get('id') != channel_id or channel.get('membershipType') != 'standard':
        raise ValueError('Standard channel required')
    return url


def text(body):
    """Plain text of a Graph item body, or ValueError when it is not html or text."""
    if not isinstance(body, dict) or not isinstance(body.get('content'), str) or body.get('contentType') not in ('html', 'text'):
        raise ValueError('Invalid Graph message body')
    content = body['content']
    if body['contentType'] == 'html':
        parser = _MessageText()
        parser.feed(content)
        parser.close()
        content = ' '.join(parser.parts)
    return content.strip()[:2000]


def _valid_message_id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._~-]{0,127}', value) is not None


def _message_page(token, url, *, parent=None):
    data = _request(token, url + '?$top=20')
    if not isinstance(data, dict) or not isinstance(data.get('value'), list):
        raise ValueError('Invalid Graph response')
    items = []
    for message in data['value'][:20]:
        if not isinstance(message, dict):
            raise ValueError('Invalid Graph message')
        if message.get('messageType') != 'message' or message.get('deletedDateTime') is not None:
            continue
        if message.get('replyToId') != parent:
            raise ValueError('Graph message belongs to another thread')
        value = text(message.get('body'))
        if value:
            item = {'text': value}
            if parent is None and _valid_message_id(message.get('id')):
                item['id'] = message['id']
            items.append(item)
    return items


def messages(token, team_id, channel_id):
    url = standard_channel_url(token, team_id, channel_id)
    return _message_page(token, url + '/messages')


def replies(token, team_id, channel_id, message_id):
    if not _valid_message_id(message_id):
        raise ValueError('Invalid message ID')
    url = standard_channel_url(token, team_id, channel_id)
    return _message_page(token, url + '/messages/' + message_id + '/replies', parent=message_id)
