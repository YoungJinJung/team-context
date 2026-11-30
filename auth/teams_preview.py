"""Read-only Teams and channel previews without persisting private records."""
import json
import uuid
import urllib.request
from urllib.parse import urlsplit
from auth.transport import open_url


def _get(token, path):
    url = 'https://graph.microsoft.com/v1.0/' + path
    expected_path = urlsplit(url).path
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
    results, visited = [], set()
    for _ in range(10):
        visited.add(url)
        with open_url(urllib.request.Request(url, headers=headers)) as response:
            data = json.load(response)
        if not isinstance(data, dict) or not isinstance(data.get('value'), list):
            raise ValueError('Invalid Graph response')
        results.extend({'id': item['id'], 'name': item['displayName']} for item in data['value'])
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


def channels(token, team_id):
    try:
        if str(uuid.UUID(team_id)) != team_id:
            raise ValueError('Invalid team ID')
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid team ID') from None
    return _get(token, 'teams/' + team_id + '/channels?$select=id,displayName')
