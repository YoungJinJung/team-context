"""Collect and revalidate a private snapshot of one standard Teams channel for one requester."""
from contextlib import closing
import hashlib
import json
import re
import urllib.error
from urllib.parse import urlsplit

from botocore.exceptions import ClientError
from auth.teams_preview import MAX_BYTES, _request, _team_path, standard_channel_url, text
from storage import clients

MESSAGE_ID = re.compile(r'[0-9]{1,20}')


def _record(item, team_id, channel_id, reply_to):
    """A searchable record, or None for a deleted, system or empty message."""
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not MESSAGE_ID.fullmatch(item['id']) or item.get('replyToId') != reply_to:
        raise ValueError('Invalid Graph message')
    identity = item.get('channelIdentity')
    if identity is not None and (not isinstance(identity, dict) or identity.get('teamId') != team_id or identity.get('channelId') != channel_id):
        raise ValueError('Invalid Graph message')
    if item.get('deletedDateTime') is not None or item.get('messageType') != 'message':
        return None
    value = text(item.get('body'))
    if not value:
        return None
    # Reactions change lastModifiedDateTime, so the edit time (or creation time) identifies the content.
    updated = item.get('lastEditedDateTime') or item.get('createdDateTime')
    url = item.get('webUrl')
    if not isinstance(updated, str) or not isinstance(url, str):
        raise ValueError('Invalid Graph message')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'teams.microsoft.com' or not parsed.path.startswith('/l/message/') or parsed.fragment:
        raise ValueError('Invalid Graph message URL')
    return {'id': item['id'], 'reply_to': reply_to, 'team_id': team_id, 'channel_id': channel_id, 'text': value, 'url': url, 'updated_at': updated}


def _key(team_id, channel_id):
    _team_path(team_id)
    return f'private/teams/{team_id}/{hashlib.sha256(channel_id.encode()).hexdigest()}.json'


def collect(token, team_id, channel_id):
    base = standard_channel_url(token, team_id, channel_id)
    url, expected, visited, records = base + '/messages?$top=50&$expand=replies', urlsplit(base + '/messages').path, set(), []
    for _ in range(10):
        visited.add(url)
        data = _request(token, url)
        if not isinstance(data, dict) or not isinstance(data.get('value'), list) or len(data['value']) > 50:
            raise ValueError('Invalid Graph response')
        for message in data['value']:
            if not isinstance(message, dict) or not isinstance(message.get('replies', []), list):
                raise ValueError('Invalid Graph message')
            if 'replies@odata.nextLink' in message:
                raise ValueError('Thread exceeds one reply page')
            for item, reply_to in [(message, None)] + [(reply, message.get('id')) for reply in message.get('replies', [])]:
                record = _record(item, team_id, channel_id, reply_to)
                if record is not None:
                    records.append(record)
        if '@odata.nextLink' not in data:
            if len({(r['reply_to'], r['id']) for r in records}) != len(records):
                raise ValueError('Repeated Graph message')
            body = json.dumps({'visibility': 'private', 'team_id': team_id, 'channel_id': channel_id, 'records': records}, ensure_ascii=False).encode()
            if len(body) > MAX_BYTES:
                raise ValueError('Snapshot too large')
            s3, _ = clients()
            s3.put_object(Bucket='team-context-records', Key=_key(team_id, channel_id), Body=body, ContentType='application/json')
            return len(records)
        url = data['@odata.nextLink']
        target = urlsplit(url) if isinstance(url, str) else None
        if target is None or any(ord(char) <= 32 or ord(char) == 127 for char in url) or (target.scheme, target.netloc, target.path) != ('https', 'graph.microsoft.com', expected) or target.fragment:
            raise ValueError('Invalid Graph continuation URL')
        if url in visited:
            raise ValueError('Repeated Graph continuation URL')
    raise ValueError('Collection exceeds 10 pages')


def _snapshot(team_id, channel_id):
    s3, _ = clients()
    try:
        with closing(s3.get_object(Bucket='team-context-records', Key=_key(team_id, channel_id))['Body']) as stream:
            body = stream.read(MAX_BYTES + 1)
    except ClientError as error:
        if error.response['Error']['Code'] == 'NoSuchKey':
            return []
        raise
    if len(body) > MAX_BYTES:
        raise ValueError('Snapshot too large')
    snapshot = json.loads(body)
    if not isinstance(snapshot, dict) or snapshot.get('visibility') != 'private' or snapshot.get('team_id') != team_id or snapshot.get('channel_id') != channel_id or not isinstance(snapshot.get('records'), list) or len(snapshot['records']) > 10000:
        raise ValueError('Invalid snapshot')
    for record in snapshot['records']:
        if not isinstance(record, dict) or not isinstance(record.get('id'), str) or not MESSAGE_ID.fullmatch(record['id']) or not (record.get('reply_to') is None or (isinstance(record['reply_to'], str) and MESSAGE_ID.fullmatch(record['reply_to']))) or record.get('team_id') != team_id or record.get('channel_id') != channel_id or not isinstance(record.get('text'), str):
            raise ValueError('Invalid snapshot')
    return snapshot['records']


def search(token, team_id, channel_id, query):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError('Invalid search query')
    query = query.strip().casefold()
    base = standard_channel_url(token, team_id, channel_id)
    results = []
    for record in _snapshot(team_id, channel_id):
        if query not in record['text'].casefold():
            continue
        path = f"/messages/{record['reply_to']}/replies/{record['id']}" if record['reply_to'] else f"/messages/{record['id']}"
        try:
            current = _record(_request(token, base + path), team_id, channel_id, record['reply_to'])
        except urllib.error.HTTPError as error:
            if error.code in (403, 404, 410):
                continue
            raise
        # A deleted, edited or no longer visible message is not returned until the channel is collected again.
        if current == record:
            results.append(current)
            if len(results) == 30:
                return results
    return results
