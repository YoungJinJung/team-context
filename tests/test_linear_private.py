import io
import json
from unittest.mock import Mock, patch
import pytest
from botocore.exceptions import ClientError
from auth import linear_private as private

TEAM = '9cfb482a-81e3-4154-b5b9-2c805e70a02d'
OTHER = '1d7a4b0c-62f4-4f43-9a54-111111111111'
ISSUE = '5b2f1c4e-0a3d-4e8b-9f61-222222222222'
KEY = f'private/linear/{TEAM}.json'


def issue(id=ISSUE, number=1, **changes):
    return {'id': id, 'identifier': f'ENG-{number}', 'title': 'Secret title', 'url': f'https://linear.app/acme/issue/ENG-{number}/secret-title', 'updatedAt': '2026-01-01', 'description': 'Secret body', 'team': {'id': TEAM}, **changes}


def record(id=ISSUE, number=1, **changes):
    return {'id': id, 'identifier': f'ENG-{number}', 'team_id': TEAM, 'title': 'Secret title', 'url': f'https://linear.app/acme/issue/ENG-{number}/secret-title', 'updated_at': '2026-01-01', 'body': 'Secret body', **changes}


def page(nodes, more=False, cursor='next'):
    return {'team': {'id': TEAM, 'issues': {'nodes': nodes, 'pageInfo': {'hasNextPage': more, 'endCursor': cursor}}}}


def body(value):
    return {'Body': io.BytesIO(json.dumps(value).encode())}


def test_record_keeps_only_validated_fields():
    assert private._record({**issue(), 'assignee': {'email': 'private'}}, TEAM) == record()
    assert private._record(issue(description=None, url='https://linear.app/acme/issue/ENG-1'), TEAM) == record(body='', url='https://linear.app/acme/issue/ENG-1')


@pytest.mark.parametrize('changes', [
    {'team': {'id': OTHER}}, {'team': None}, {'id': 'not-a-uuid'}, {'id': ISSUE.upper()}, {'identifier': 'eng-1'}, {'identifier': 'ENG-0'}, {'title': None},
    {'updatedAt': 1}, {'description': 1}, {'url': 'http://linear.app/acme/issue/ENG-1'}, {'url': 'https://linear.app.evil/acme/issue/ENG-1'},
    {'url': 'https://linear.app/acme/issue/ENG-2'}, {'url': 'https://linear.app/acme/project/ENG-1'}, {'url': 'https://linear.app//issue/ENG-1'},
    {'url': 'https://linear.app/acme/issue/ENG-1/a/b'}, {'url': 'https://linear.app/acme/issue/ENG-1?x=1'}, {'url': 'https://linear.app/acme/issue/ENG-1#x'},
])
def test_record_rejects_unexpected_issue(changes):
    message = '^Invalid issue URL$' if 'url' in changes else '^Invalid issue$'
    with pytest.raises(ValueError, match=message):
        private._record(issue(**changes), TEAM)


def test_record_requires_description_and_mapping():
    item = issue()
    del item['description']
    for value in (item, None, []):
        with pytest.raises(ValueError, match='^Invalid issue$'): private._record(value, TEAM)


def test_collect_follows_cursor_and_stores_private_snapshot():
    s3 = Mock()
    second = '7c9e6679-7425-40de-944b-e07fc1f90ae7'
    with patch('auth.linear_private._query', side_effect=[page([issue()], True, 'cursor-1'), page([issue(second, 2)])]) as query, patch('auth.linear_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', TEAM) == 2
    assert [call.args for call in query.call_args_list] == [('token', private.PAGE_QUERY, {'teamId': TEAM, 'after': None}), ('token', private.PAGE_QUERY, {'teamId': TEAM, 'after': 'cursor-1'})]
    kwargs = s3.put_object.call_args.kwargs
    assert (kwargs['Bucket'], kwargs['Key'], kwargs['ContentType']) == ('team-context-records', KEY, 'application/json')
    assert json.loads(kwargs['Body']) == {'visibility': 'private', 'team_id': TEAM, 'records': [record(), record(second, 2)]}


@pytest.mark.parametrize('pages, message', [
    ([{'team': None}], 'Team unavailable'),
    ([{'team': {'id': OTHER}}], 'Team unavailable'),
    ([{'team': {'id': TEAM}}], 'Invalid issue page'),
    ([{'team': {'id': TEAM, 'issues': {'nodes': {}, 'pageInfo': {}}}}], 'Invalid issue page'),
    ([{'team': {'id': TEAM, 'issues': {'nodes': [], 'pageInfo': None}}}], 'Invalid issue page'),
    ([page([issue()] * 101)], 'Invalid issue page'),
    ([page([issue(), issue()])], 'Repeated issue'),
    ([page([], True, '')], 'Invalid issue page'),
    ([page([], True, None)], 'Invalid issue page'),
    ([page([], None)], 'Invalid issue page'),
    ([page([], True)] * 10, 'Collection exceeds 10 pages'),
])
def test_collect_fails_closed_without_writing(pages, message):
    s3 = Mock()
    with patch('auth.linear_private._query', side_effect=pages), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match=f'^{message}$'): private.collect('token', TEAM)
    s3.put_object.assert_not_called()


def test_collect_rejects_bad_team_and_oversized_snapshot():
    with patch('auth.linear_private._query') as query:
        with pytest.raises(ValueError, match='^Invalid team ID$'): private.collect('token', '../x')
    query.assert_not_called()
    s3 = Mock()
    with patch('auth.linear_private.MAX_BYTES', 10), patch('auth.linear_private._query', return_value=page([issue()])), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match='^Snapshot too large$'): private.collect('token', TEAM)
    s3.put_object.assert_not_called()


def test_collect_accepts_ten_full_pages():
    ids = [f'00000000-0000-4000-8000-{n:012d}' for n in range(10)]
    pages = [page([issue(ids[n], n + 1)], n < 9, f'c{n}') for n in range(10)]
    with patch('auth.linear_private._query', side_effect=pages), patch('auth.linear_private.clients', return_value=(Mock(), Mock())):
        assert private.collect('token', TEAM) == 10


def test_search_checks_team_then_revalidates_matches():
    s3 = Mock()
    s3.get_object.return_value = body({'visibility': 'private', 'team_id': TEAM, 'records': [record(), record('7c9e6679-7425-40de-944b-e07fc1f90ae7', 2, title='Other', body='')]})
    access = {'team': {'id': TEAM}}
    with patch('auth.linear_private._query', side_effect=[access, {'issues': {'nodes': [issue()]}}]) as query, patch('auth.linear_private.clients', return_value=(s3, Mock())):
        assert private.search('token', TEAM, '  SECRET ') == [record()]
    assert [call.args for call in query.call_args_list] == [('token', private.ACCESS_QUERY, {'teamId': TEAM}), ('token', private.CURRENT_QUERY, {'teamId': TEAM, 'ids': [ISSUE]})]
    s3.get_object.assert_called_once_with(Bucket='team-context-records', Key=KEY)


def test_search_drops_removed_moved_or_changed_issues():
    ids = ['00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-000000000002', '00000000-0000-4000-8000-000000000003']
    s3 = Mock()
    s3.get_object.return_value = body({'visibility': 'private', 'team_id': TEAM, 'records': [record(ids[0], 1), record(ids[1], 2), record(ids[2], 3)]})
    with patch('auth.linear_private._query', side_effect=[{'team': {'id': TEAM}}, {'issues': {'nodes': [issue(ids[1], 2, title='Secret changed'), issue(ids[2], 3)]}}]), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        assert private.search('token', TEAM, 'secret') == [record(ids[2], 3)]


def test_search_batches_fifty_and_stops_at_thirty():
    ids = [f'00000000-0000-4000-8000-{n:012d}' for n in range(80)]
    s3 = Mock()
    s3.get_object.return_value = body({'visibility': 'private', 'team_id': TEAM, 'records': [record(i, n + 1) for n, i in enumerate(ids)]})
    def provider(token, query, variables):
        if query == private.ACCESS_QUERY: return {'team': {'id': TEAM}}
        return {'issues': {'nodes': [issue(i, ids.index(i) + 1) for i in variables['ids'] if ids.index(i) % 2]}}
    with patch('auth.linear_private._query', side_effect=provider) as query, patch('auth.linear_private.clients', return_value=(s3, Mock())):
        results = private.search('token', TEAM, 'secret')
    assert [r['id'] for r in results] == [i for n, i in enumerate(ids) if n % 2][:30]
    assert [len(call.args[2]['ids']) for call in query.call_args_list[1:]] == [50, 30]


def test_search_without_snapshot_or_matches_returns_nothing():
    s3 = Mock()
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'NoSuchKey', 'Message': 'private'}}, 'GetObject')
    with patch('auth.linear_private._query', return_value={'team': {'id': TEAM}}) as query, patch('auth.linear_private.clients', return_value=(s3, Mock())):
        assert private.search('token', TEAM, 'secret') == []
    assert query.call_count == 1
    s3.get_object.side_effect = ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'private'}}, 'GetObject')
    with patch('auth.linear_private._query', return_value={'team': {'id': TEAM}}), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ClientError): private.search('token', TEAM, 'secret')


@pytest.mark.parametrize('query', [None, '', ' x ', 'x' * 101])
def test_search_rejects_query_before_network(query):
    with patch('auth.linear_private._query') as provider:
        with pytest.raises(ValueError, match='^Invalid search query$'): private.search('token', TEAM, query)
    provider.assert_not_called()


def test_search_denies_lost_team_access_before_reading_snapshot():
    s3 = Mock()
    for data in ({'team': None}, {'team': {'id': OTHER}}):
        with patch('auth.linear_private._query', return_value=data), patch('auth.linear_private.clients', return_value=(s3, Mock())):
            with pytest.raises(ValueError, match='Team unavailable'): private.search('token', TEAM, 'secret')
    with patch('auth.linear_private._query') as provider:
        with pytest.raises(ValueError, match='^Invalid team ID$'): private.search('token', 'bad', 'secret')
    provider.assert_not_called()
    s3.get_object.assert_not_called()


@pytest.mark.parametrize('snapshot', [
    [], {'visibility': 'public', 'team_id': TEAM, 'records': []}, {'visibility': 'private', 'team_id': OTHER, 'records': []},
    {'visibility': 'private', 'team_id': TEAM, 'records': {}}, {'visibility': 'private', 'team_id': TEAM, 'records': [record()] * 1001},
    {'visibility': 'private', 'team_id': TEAM, 'records': [None]}, {'visibility': 'private', 'team_id': TEAM, 'records': [record(id=1)]},
    {'visibility': 'private', 'team_id': TEAM, 'records': [record(team_id=OTHER)]}, {'visibility': 'private', 'team_id': TEAM, 'records': [record(title=None)]},
    {'visibility': 'private', 'team_id': TEAM, 'records': [record(body=None)]},
])
def test_search_rejects_tampered_snapshot(snapshot):
    s3 = Mock()
    s3.get_object.return_value = body(snapshot)
    with patch('auth.linear_private._query', return_value={'team': {'id': TEAM}}), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match='^Invalid snapshot$'): private.search('token', TEAM, 'secret')


def test_search_rejects_oversized_snapshot_and_bad_revalidation():
    s3 = Mock()
    s3.get_object.return_value = body({'visibility': 'private', 'team_id': TEAM, 'records': [record()]})
    with patch('auth.linear_private.MAX_BYTES', 10), patch('auth.linear_private._query', return_value={'team': {'id': TEAM}}), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        with pytest.raises(ValueError, match='^Snapshot too large$'): private.search('token', TEAM, 'secret')
    for current in ({}, {'issues': None}, {'issues': {'nodes': {}}}, {'issues': {'nodes': [issue(), issue()]}}, {'issues': {'nodes': [issue(team={'id': OTHER})]}}):
        s3.get_object.return_value = body({'visibility': 'private', 'team_id': TEAM, 'records': [record()]})
        message = '^Invalid issue$' if current.get('issues', {}) and len(current['issues']['nodes']) == 1 else '^Invalid issue page$'
        with patch('auth.linear_private._query', side_effect=[{'team': {'id': TEAM}}, current]), patch('auth.linear_private.clients', return_value=(s3, Mock())):
            with pytest.raises(ValueError, match=message): private.search('token', TEAM, 'secret')


def test_collect_limits_are_inclusive_and_text_stays_utf8():
    ids = [f'00000000-0000-4000-8000-{n:012d}' for n in range(100)]
    s3 = Mock()
    with patch('auth.linear_private._query', return_value=page([issue(i, n + 1, title='한글 제목') for n, i in enumerate(ids)])), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        assert private.collect('token', TEAM) == 100
    stored = s3.put_object.call_args.kwargs['Body']
    assert '한글 제목'.encode() in stored
    with patch('auth.linear_private.MAX_BYTES', len(stored)), patch('auth.linear_private._query', return_value=page([issue(i, n + 1, title='한글 제목') for n, i in enumerate(ids)])), patch('auth.linear_private.clients', return_value=(Mock(), Mock())):
        assert private.collect('token', TEAM) == 100


def test_snapshot_limits_are_inclusive_and_read_is_bounded():
    ids = [f'00000000-0000-4000-8000-{n:012d}' for n in range(1000)]
    raw = json.dumps({'visibility': 'private', 'team_id': TEAM, 'records': [record(i, n + 1, title='x', body='') for n, i in enumerate(ids)]}).encode()
    stream = Mock()
    stream.read.return_value = raw
    s3 = Mock()
    s3.get_object.return_value = {'Body': stream}
    with patch('auth.linear_private.MAX_BYTES', len(raw)), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        assert len(private._snapshot(TEAM)) == 1000
    stream.read.assert_called_once_with(len(raw) + 1)


def test_query_length_bounds_and_field_separator():
    s3 = Mock()
    s3.get_object.return_value = body({'visibility': 'private', 'team_id': TEAM, 'records': [record(title='ab', body='cd')]})
    with patch('auth.linear_private._query', side_effect=[{'team': {'id': TEAM}}, {'issues': {'nodes': [issue(title='ab', description='cd')]}}]), patch('auth.linear_private.clients', return_value=(s3, Mock())):
        assert private.search('token', TEAM, 'b c') == [record(title='ab', body='cd')]
    for query in ('ab', 'a' * 100):
        s3.get_object.return_value = body({'visibility': 'private', 'team_id': TEAM, 'records': []})
        with patch('auth.linear_private._query', return_value={'team': {'id': TEAM}}), patch('auth.linear_private.clients', return_value=(s3, Mock())):
            assert private.search('token', TEAM, query) == []
