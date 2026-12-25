"""Collect and revalidate private GitHub or GitLab source files for one requester."""
import base64
from contextlib import closing
import json
import re
import urllib.error
import urllib.parse

from botocore.exceptions import ClientError
from auth import github_private, gitlab_private, hosts
from storage import clients

MAX_BYTES = 2 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024
MAX_FILES = 300
MAX_TREE_BYTES = 8 * 1024 * 1024
MAX_TREE_PAGES = 100
FILE_MODES = ('100644', '100755')
CONFIG = frozenset('json toml yaml yml'.split())
EXTENSIONS = CONFIG | frozenset('adoc c cc cpp cs css go graphql h hpp html java js jsx kt md php proto py rb rs rst scala sh sql swift tf ts tsx txt vue'.split())
# Best effort only: a file with a recognizable credential is not stored, but other secrets can pass.
SECRET = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:AKIA|ASIA)[0-9A-Z]{16}|gh[oprsu]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22}|glpat-[A-Za-z0-9_-]{20}|xox[a-z]-[A-Za-z0-9-]{10}')


class LimitError(ValueError):
    """The selection is too large. The message is fixed text that is safe to show."""


def _valid_path(path):
    return isinstance(path, str) and 0 < len(path) <= 1024 and path.isprintable() and '\\' not in path and not any(part in ('', '.', '..') for part in path.split('/'))


def _folder(folder):
    if folder == '':
        return ''
    if not _valid_path(folder):
        raise ValueError('Invalid folder')
    return folder + '/'


def _eligible(path, folder):
    if not _valid_path(path) or not path.startswith(folder):
        return False
    name = path.rsplit('/', 1)[-1].lower()
    stem, dot, extension = name.rpartition('.')
    if not stem or extension not in EXTENSIONS:
        return False
    return extension not in CONFIG or not re.search('secret|credential', stem)


class GitHub:
    def __init__(self, token, repository):
        self._token = token
        self.id, self._name = github_private._repository(token, repository)

    def paths(self, folder):
        data = github_private._get(self._token, f'repos/{self._name}/git/trees/HEAD?recursive=1', MAX_TREE_BYTES)
        if not isinstance(data, dict) or data.get('truncated') is not False or not isinstance(data.get('tree'), list):
            raise ValueError('Invalid file list')
        return [item['path'] for item in data['tree'] if item['mode'] in FILE_MODES and item['size'] <= MAX_FILE_BYTES]

    def read(self, path):
        data = github_private._get(self._token, f'repos/{self._name}/contents/{urllib.parse.quote(path)}')
        if not isinstance(data, dict) or data.get('type') != 'file' or data.get('path') != path:
            raise ValueError('Invalid file')
        return data['sha'], data

    def url(self, path):
        return f"{hosts.web('github')}/{self._name}/blob/HEAD/{urllib.parse.quote(path)}"


class GitLab:
    def __init__(self, token, project):
        self._token = token
        self.id, self._name = gitlab_private._project(token, project)

    def paths(self, folder):
        result = []
        within = '&path=' + urllib.parse.quote(folder.rstrip('/'), safe='') if folder else ''
        for page in range(1, MAX_TREE_PAGES + 1):
            batch = gitlab_private._get(self._token, f'projects/{self.id}/repository/tree?recursive=true&per_page=100&page={page}{within}')
            if not isinstance(batch, list) or len(batch) > 100:
                raise ValueError('Invalid file list')
            if not batch:
                return result
            result.extend(item['path'] for item in batch if item['mode'] in FILE_MODES)
        raise LimitError('Too many files. Select a folder.')

    def read(self, path):
        data = gitlab_private._get(self._token, f"projects/{self.id}/repository/files/{urllib.parse.quote(path, safe='')}?ref=HEAD")
        if not isinstance(data, dict) or data.get('file_path') != path:
            raise ValueError('Invalid file')
        return data['blob_id'], data

    def url(self, path):
        return f"{hosts.web('gitlab')}/{self._name}/-/blob/HEAD/{urllib.parse.quote(path)}"


SOURCES = {'github': GitHub, 'gitlab': GitLab}


def _record(source, path):
    """Return the file as stored in a snapshot, or None when its content must not be stored."""
    try:
        sha, data = source.read(path)
    except gitlab_private.ResponseTooLarge:
        # GitLab's file list has no sizes, so an oversized file is found only here.
        return None
    if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', sha):
        raise ValueError('Invalid file')
    if data.get('encoding') != 'base64' or not isinstance(data.get('content'), str):
        return None
    raw = base64.b64decode(data['content'])
    if len(raw) > MAX_FILE_BYTES:
        return None
    try:
        text = raw.decode()
    except UnicodeDecodeError:
        return None
    if '\0' in text or SECRET.search(text):
        return None
    return {'path': path, 'sha': sha, 'text': text}


def key(provider, scope_id):
    if type(scope_id) is not int or scope_id <= 0:
        raise ValueError('Invalid scope')
    return hosts.snapshot_prefix(provider) + f'files/{scope_id}.json'


def collect(provider, token, name, folder=''):
    folder = _folder(folder)
    source = SOURCES[provider](token, name)
    paths = [path for path in source.paths(folder) if _eligible(path, folder)]
    if len(set(paths)) != len(paths):
        raise ValueError('Repeated file')
    if len(paths) > MAX_FILES:
        raise LimitError('Too many files. Select a folder.')
    records = [record for path in paths if (record := _record(source, path)) is not None]
    body = json.dumps({'visibility': 'private', 'scope_id': source.id, 'records': records}, ensure_ascii=False).encode()
    if len(body) > MAX_BYTES:
        raise LimitError('Files are too large in total. Select a folder.')
    s3, _ = clients()
    s3.put_object(Bucket='team-context-records', Key=key(provider, source.id), Body=body, ContentType='application/json')
    return len(records)


def _load(provider, scope_id):
    s3, _ = clients()
    try:
        with closing(s3.get_object(Bucket='team-context-records', Key=key(provider, scope_id))['Body']) as stream:
            body = stream.read(MAX_BYTES + 1)
    except ClientError as error:
        if error.response['Error']['Code'] == 'NoSuchKey':
            return []
        raise
    if len(body) > MAX_BYTES:
        raise ValueError('Snapshot too large')
    snapshot = json.loads(body)
    if not isinstance(snapshot, dict) or snapshot.get('visibility') != 'private' or type(snapshot.get('scope_id')) is not int or snapshot['scope_id'] != scope_id or not isinstance(snapshot.get('records'), list) or len(snapshot['records']) > MAX_FILES:
        raise ValueError('Invalid snapshot')
    for record in snapshot['records']:
        if not isinstance(record, dict) or not _valid_path(record.get('path')) or not isinstance(record.get('text'), str):
            raise ValueError('Invalid snapshot')
    return snapshot['records']


def _line(record, query):
    """Return the first matching line number, 0 when only the path matches, or None."""
    for number, line in enumerate(record['text'].split('\n'), 1):
        if query in line.casefold():
            return number
    return 0 if query in record['path'].casefold() else None


def search(provider, token, name, query):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100:
        raise ValueError('Invalid search query')
    query = query.strip().casefold()
    # The requester's own token must reach the repository before its snapshot is even read.
    source = SOURCES[provider](token, name)
    results = []
    for record in _load(provider, source.id):
        line = _line(record, query)
        if line is None:
            continue
        try:
            current = _record(source, record['path'])
        except urllib.error.HTTPError as error:
            if error.code in (403, 404, 410):
                continue
            raise
        if current == record:
            results.append({'title': record['path'], 'url': source.url(record['path']) + (f'#L{line}' if line else '')})
            if len(results) == 30:
                break
    return results
