"""Check that indexed public records still match an anonymously accessible source."""
from collections import defaultdict
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from auth.transport import open_url

PAGE = 100
GONE = object()


def _parse(source_id):
    """(provider, project, number) of a public record ID, or None when it is not one."""
    if not isinstance(source_id, str):
        return None
    match = re.fullmatch(r'(github):([a-z0-9_.-]+/[a-z0-9_.-]+):pr:([1-9][0-9]*)', source_id) or re.fullmatch(r'(gitlab):([a-z0-9_.-]+(?:/[a-z0-9_.-]+)+):mr:([1-9][0-9]*)', source_id)
    if not match or '..' in match.group(2):
        return None
    return match.group(1), match.group(2), int(match.group(3))


def _items_url(provider, project):
    if provider == 'github':
        return f'https://api.github.com/repos/{project}/pulls'
    return f'https://gitlab.com/api/v4/projects/{urllib.parse.quote(project, safe="")}/merge_requests'


def _fetch(url):
    """The anonymous response, or GONE when the source was removed or is no longer public."""
    request = urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'team-context-mvp'})
    try:
        with open_url(request) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code in (404, 410):
            return GONE
        raise


def _compare(record, item):
    provider, _, number = _parse(record['id'])
    github = provider == 'github'
    expected = {
        'id': record['id'],
        'visibility': 'public',
        'type': 'pull_request' if github else 'merge_request',
        'title': item['title'],
        'url': item['html_url'] if github else item['web_url'],
        'updated_at': item['updated_at'],
        'body': (item.get('body') if github else item.get('description')) or '',
    }
    if item['number' if github else 'iid'] == number and record == expected:
        return 'current'
    return 'changed'


def status(record):
    source = _parse(record.get('id'))
    if source is None:
        return 'invalid'
    provider, project, number = source
    item = _fetch(f'{_items_url(provider, project)}/{number}')
    return 'unavailable' if item is GONE else _compare(record, item)


def _listing(provider, project, page, numbers):
    """The source's items by number, or GONE when the whole source is unavailable."""
    if provider == 'github':
        query = {'state': 'all', 'sort': 'created', 'direction': 'asc', 'per_page': PAGE, 'page': page}
    else:
        query = [('scope', 'all'), ('per_page', PAGE)] + [('iids[]', number) for number in sorted(numbers)]
    items = _fetch(_items_url(provider, project) + '?' + urllib.parse.urlencode(query))
    if items is GONE:
        return GONE
    if not isinstance(items, list):
        raise ValueError('Invalid source listing')
    return {item['number' if provider == 'github' else 'iid']: item for item in items}


def statuses(records, stored_ids):
    """Yield each record with its status, reading up to 100 records of one source per call.

    Anonymous APIs allow few calls (GitHub: 60 an hour), so one call per record runs out quickly.
    GitHub lists pull requests only by page, so a record's position among all stored records of its
    source predicts the page. A record that is not on that page is read on its own.
    """
    stored = defaultdict(set)
    for source_id in stored_ids:
        source = _parse(source_id)
        if source:
            stored[source[:2]].add(source[2])
    pages = {(*key, number): index // PAGE + 1 for key, numbers in stored.items() for index, number in enumerate(sorted(numbers))}
    checks, wanted = [], defaultdict(list)
    for record in records:
        source = _parse(record.get('id'))
        group = source and (*source[:2], pages[source])
        checks.append((record, source, group))
        if source:
            wanted[group].append(source[2])
    listings = {}
    for record, source, group in checks:
        if source is None or len(wanted[group]) == 1:
            yield record, status(record)
            continue
        if group not in listings:
            listings[group] = _listing(*group, wanted[group])
        listing = listings[group]
        if listing is GONE:
            yield record, 'unavailable'
        elif source[2] in listing:
            yield record, _compare(record, listing[source[2]])
        else:
            yield record, status(record)
