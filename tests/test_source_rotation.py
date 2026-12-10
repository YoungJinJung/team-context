import io
import json
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs

import pytest
from botocore.exceptions import ClientError

from auth import source_rotation
from auth.source_rotation import Rotation

CURRENT = {'issuer': 'https://issuer.example', 'subject': 'user-a', 'provider': 'github', 'provider_user_id': 42,
           'access_token': 'old-access', 'refresh_token': 'old-refresh', 'expires_at': 1000}
TOKENS = {'access_token': 'new-access', 'refresh_token': 'new-refresh', 'expires_in': 28800, 'token_type': 'bearer'}
CLIENTS = {'github': {'client_id': 'gh-client'}, 'gitlab': {'client_id': 'gl-client', 'redirect_uri': 'https://link.example/oauth/gitlab/callback'}}
EVENT = {'SecretId': 'secret-arn', 'ClientRequestToken': 'v2'}
STAGES = {'v1': ['AWSCURRENT'], 'v2': ['AWSPENDING']}


class Response(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *args): self.close()


def missing(operation='GetSecretValue'):
    return ClientError({'Error': {'Code': 'ResourceNotFoundException', 'Message': 'none'}}, operation)


def secrets(current=CURRENT, pending=None, stages=STAGES, enabled=True):
    def get(SecretId, VersionStage=None, VersionId=None):
        if SecretId == 'app-secret':
            assert VersionStage is None and VersionId is None
            return {'SecretString': '{"client_secret":"app-secret-value"}'}
        assert SecretId == 'secret-arn' and (VersionStage, VersionId) in (('AWSCURRENT', None), ('AWSPENDING', 'v2'))
        if VersionStage == 'AWSPENDING':
            if pending is None:
                raise missing()
            return {'SecretString': json.dumps(pending)}
        return {'SecretString': json.dumps(current)}
    s3 = Mock()
    s3.describe_secret.side_effect = lambda SecretId: {'RotationEnabled': enabled, 'VersionIdsToStages': stages} if SecretId == 'secret-arn' else None
    s3.get_secret_value.side_effect = get
    return s3


def rotate(sm, step, user=b'{"id":42}', tokens=TOKENS, clients=CLIENTS):
    with patch('auth.source_rotation.open_url', side_effect=[Response(json.dumps(tokens).encode()), Response(user)]) as send, \
            patch('auth.source_rotation.time.time', return_value=500):
        Rotation(sm, clients, 'app-secret').handle({**EVENT, 'Step': step})
    return [c.args[0] for c in send.call_args_list]


def test_create_refreshes_once_and_stores_pending_version():
    sm = secrets()
    token_request, user_request = rotate(sm, 'createSecret')
    assert token_request.full_url == 'https://github.com/login/oauth/access_token' and token_request.method == 'POST'
    assert token_request.get_header('Content-type') == 'application/x-www-form-urlencoded' and token_request.get_header('Accept') == 'application/json'
    assert parse_qs(token_request.data.decode()) == {'grant_type': ['refresh_token'], 'client_id': ['gh-client'],
                                                     'refresh_token': ['old-refresh'], 'client_secret': ['app-secret-value']}
    assert user_request.full_url == 'https://api.github.com/user' and user_request.get_header('Authorization') == 'Bearer new-access'
    assert user_request.get_header('Accept') == 'application/json' and user_request.get_header('User-agent') == 'team-context-mvp'
    sm.put_secret_value.assert_called_once()
    saved = sm.put_secret_value.call_args.kwargs
    assert saved['SecretId'] == 'secret-arn' and saved['ClientRequestToken'] == 'v2' and saved['VersionStages'] == ['AWSPENDING']
    assert json.loads(saved['SecretString']) == {**CURRENT, 'access_token': 'new-access', 'refresh_token': 'new-refresh', 'expires_at': 500 + 28800}
    sm.get_secret_value.assert_any_call(SecretId='secret-arn', VersionId='v2', VersionStage='AWSPENDING')
    sm.get_secret_value.assert_any_call(SecretId='secret-arn', VersionStage='AWSCURRENT')


def test_gitlab_refresh_sends_redirect_uri_without_app_secret():
    sm = secrets({**CURRENT, 'provider': 'gitlab'})
    token_request, user_request = rotate(sm, 'createSecret')
    assert token_request.full_url == 'https://gitlab.com/oauth/token' and user_request.full_url == 'https://gitlab.com/api/v4/user'
    assert parse_qs(token_request.data.decode()) == {'grant_type': ['refresh_token'], 'client_id': ['gl-client'], 'refresh_token': ['old-refresh'],
                                                     'redirect_uri': ['https://link.example/oauth/gitlab/callback']}
    assert call(SecretId='app-secret') not in sm.get_secret_value.call_args_list


def test_retried_create_never_spends_the_refresh_token_twice():
    sm = secrets(pending={**CURRENT, 'refresh_token': 'new-refresh'})
    with patch('auth.source_rotation.open_url') as send:
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'createSecret'})
    send.assert_not_called()
    sm.put_secret_value.assert_not_called()


def test_create_fails_closed_when_the_pending_lookup_errors_otherwise():
    sm = secrets()
    sm.get_secret_value.side_effect = ClientError({'Error': {'Code': 'ThrottlingException', 'Message': 'slow'}}, 'GetSecretValue')
    with patch('auth.source_rotation.open_url') as send, pytest.raises(RuntimeError, match='^Credential rotation failed at createSecret$'):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'createSecret'})
    send.assert_not_called()


def test_refreshed_token_for_another_account_is_not_stored():
    sm = secrets()
    with pytest.raises(RuntimeError, match='^Credential rotation failed at createSecret$'):
        rotate(sm, 'createSecret', user=b'{"id":43}')
    sm.put_secret_value.assert_not_called()


@pytest.mark.parametrize('tokens', [
    {**TOKENS, 'access_token': ''}, {**TOKENS, 'refresh_token': None}, {**TOKENS, 'refresh_token': 'has space'},
    {**TOKENS, 'token_type': 'mac'}, {**TOKENS, 'token_type': None}, {**TOKENS, 'expires_in': 0}, {**TOKENS, 'expires_in': 86401},
    {**TOKENS, 'expires_in': '3600'}, ['not', 'an', 'object'],
])
def test_bad_token_responses_are_not_stored(tokens):
    sm = secrets()
    with pytest.raises(RuntimeError, match='^Credential rotation failed at createSecret$'):
        rotate(sm, 'createSecret', tokens=tokens)
    sm.put_secret_value.assert_not_called()


def test_token_type_is_case_insensitive_and_bounds_are_inclusive():
    sm = secrets()
    rotate(sm, 'createSecret', tokens={**TOKENS, 'token_type': 'Bearer', 'expires_in': 86400})
    assert json.loads(sm.put_secret_value.call_args.kwargs['SecretString'])['expires_at'] == 500 + 86400


@pytest.mark.parametrize('user', [b'{"id":0}', b'{"id":"42"}', b'{"id":true}', b'[]', b'{}'])
def test_bad_provider_user_responses_are_not_stored(user):
    sm = secrets()
    with pytest.raises(RuntimeError):
        rotate(sm, 'createSecret', user=user)
    sm.put_secret_value.assert_not_called()


def test_oversized_provider_response_rejected():
    sm = secrets()
    with patch('auth.source_rotation.open_url', return_value=Response(b' ' * (source_rotation.MAX_RESPONSE + 1))), \
            pytest.raises(RuntimeError):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'createSecret'})
    sm.put_secret_value.assert_not_called()


def test_response_at_the_size_limit_is_read():
    body = json.dumps(TOKENS).encode()
    body += b' ' * (source_rotation.MAX_RESPONSE - len(body))
    response = Response(body)
    with patch('auth.source_rotation.open_url', return_value=response):
        assert source_rotation._read(object()) == TOKENS
    assert response.closed


@pytest.mark.parametrize('current', [
    {**CURRENT, 'extra': 1}, {k: v for k, v in CURRENT.items() if k != 'expires_at'}, {**CURRENT, 'provider': 'linear'},
    {**CURRENT, 'issuer': ''}, {**CURRENT, 'subject': None}, {**CURRENT, 'provider_user_id': 0}, {**CURRENT, 'provider_user_id': True},
    {**CURRENT, 'access_token': ''}, {**CURRENT, 'refresh_token': 'a b'}, {**CURRENT, 'expires_at': '1000'},
])
def test_invalid_current_credential_is_never_refreshed(current):
    sm = secrets(current)
    with patch('auth.source_rotation.open_url') as send, pytest.raises(RuntimeError):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'createSecret'})
    send.assert_not_called()


def test_duplicate_credential_fields_rejected():
    with pytest.raises(ValueError, match='^Duplicate credential field$'):
        source_rotation._credential('{"issuer":"a","issuer":"b"}')


def test_provider_without_configured_client_is_not_refreshed():
    sm = secrets({**CURRENT, 'provider': 'gitlab'})
    with patch('auth.source_rotation.open_url') as send, pytest.raises(RuntimeError):
        Rotation(sm, {'github': CLIENTS['github']}, 'app-secret').handle({**EVENT, 'Step': 'createSecret'})
    send.assert_not_called()


@pytest.mark.parametrize('app_secret', ['{"client_secret":""}', '{}', '[]'])
def test_invalid_github_app_secret_stops_refresh(app_secret):
    sm = secrets()
    get = sm.get_secret_value.side_effect
    sm.get_secret_value.side_effect = lambda **kw: {'SecretString': app_secret} if kw.get('SecretId') == 'app-secret' else get(**kw)
    with patch('auth.source_rotation.open_url') as send, pytest.raises(RuntimeError):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'createSecret'})
    send.assert_not_called()


def test_set_step_changes_nothing():
    sm = secrets()
    Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'setSecret'})
    sm.get_secret_value.assert_not_called()
    sm.put_secret_value.assert_not_called()
    sm.update_secret_version_stage.assert_not_called()


def test_test_step_accepts_a_fresh_pending_credential_for_the_same_identity():
    sm = secrets(pending={**CURRENT, 'access_token': 'new-access', 'expires_at': 501})
    with patch('auth.source_rotation.time.time', return_value=500):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'testSecret'})


@pytest.mark.parametrize('pending', [
    {**CURRENT, 'expires_at': 500}, {**CURRENT, 'expires_at': 501, 'subject': 'user-b'}, {**CURRENT, 'expires_at': 501, 'issuer': 'https://other'},
    {**CURRENT, 'expires_at': 501, 'provider': 'gitlab'}, {**CURRENT, 'expires_at': 501, 'provider_user_id': 43},
])
def test_test_step_rejects_expired_or_different_identity(pending):
    sm = secrets(pending=pending)
    with patch('auth.source_rotation.time.time', return_value=500), pytest.raises(RuntimeError, match='^Credential rotation failed at testSecret$'):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'testSecret'})


def test_finish_moves_current_from_the_old_version():
    sm = secrets()
    Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'finishSecret'})
    sm.update_secret_version_stage.assert_called_once_with(SecretId='secret-arn', VersionStage='AWSCURRENT', MoveToVersionId='v2', RemoveFromVersionId='v1')


def test_finished_version_is_left_alone():
    sm = secrets(stages={'v1': ['AWSPREVIOUS'], 'v2': ['AWSCURRENT', 'AWSPENDING']})
    for step in ('createSecret', 'testSecret', 'finishSecret'):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': step})
    sm.get_secret_value.assert_not_called()
    sm.update_secret_version_stage.assert_not_called()


@pytest.mark.parametrize('enabled,stages', [
    (False, STAGES), (None, STAGES), (True, {'v1': ['AWSCURRENT']}), (True, {'v1': ['AWSCURRENT'], 'v2': ['AWSPREVIOUS']}), (True, {}),
])
def test_disabled_or_unstaged_rotation_does_nothing(enabled, stages):
    sm = secrets(stages=stages, enabled=enabled)
    with pytest.raises(RuntimeError):
        Rotation(sm, CLIENTS, 'app-secret').handle({**EVENT, 'Step': 'createSecret'})
    sm.get_secret_value.assert_not_called()
    sm.put_secret_value.assert_not_called()


@pytest.mark.parametrize('event', [{**EVENT, 'Step': 'other'}, EVENT, None, {'Step': ['createSecret']}])
def test_unknown_steps_fail_before_storage(event):
    sm = secrets()
    with pytest.raises(ValueError, match='^Invalid rotation step$'):
        Rotation(sm, CLIENTS, 'app-secret').handle(event)
    sm.describe_secret.assert_not_called()


def test_errors_never_carry_secrets():
    sm = secrets()
    with pytest.raises(RuntimeError) as error:
        rotate(sm, 'createSecret', user=b'{"id":43}')
    assert error.value.__cause__ is None and error.value.__suppress_context__
    assert 'old-refresh' not in str(error.value) and 'new-access' not in str(error.value)


@pytest.mark.parametrize('clients,app_secret', [
    ({}, 'app-secret'), ([], 'app-secret'), ({'linear': {'client_id': 'x'}}, 'app-secret'), ({'github': {'client_id': ''}}, 'app-secret'),
    ({'github': {'client_id': 'x', 'redirect_uri': 'y'}}, 'app-secret'), ({'gitlab': {'client_id': 'x'}}, None),
    ({'github': {'client_id': 'x'}}, None), ({'github': {'client_id': 'x'}}, ''), ({'github': 'x'}, 'app-secret'),
])
def test_invalid_configuration_rejected(clients, app_secret):
    with pytest.raises(ValueError, match='^Invalid rotation configuration$'):
        Rotation(Mock(), clients, app_secret)


def test_gitlab_only_configuration_needs_no_app_secret():
    Rotation(Mock(), {'gitlab': CLIENTS['gitlab']})


def test_lambda_handler_reads_configuration_from_the_environment(monkeypatch):
    monkeypatch.setenv('TEAM_CONTEXT_ROTATION_CLIENTS', json.dumps(CLIENTS))
    monkeypatch.setenv('TEAM_CONTEXT_GITHUB_APP_SECRET', 'app-secret')
    sm = secrets()
    with patch('auth.source_rotation.boto3.client', return_value=sm) as client:
        source_rotation.handler({**EVENT, 'Step': 'finishSecret'}, None)
    client.assert_called_once_with('secretsmanager')
    sm.update_secret_version_stage.assert_called_once()


def test_smallest_user_id_and_token_lifetime_are_accepted():
    sm = secrets({**CURRENT, 'provider_user_id': 1})
    rotate(sm, 'createSecret', user=b'{"id":1}', tokens={**TOKENS, 'expires_in': 1})
    saved = json.loads(sm.put_secret_value.call_args.kwargs['SecretString'])
    assert saved['provider_user_id'] == 1 and saved['expires_at'] == 501


def test_float_user_id_equal_to_the_stored_one_is_rejected():
    sm = secrets({**CURRENT, 'provider_user_id': 5})
    with pytest.raises(RuntimeError):
        rotate(sm, 'createSecret', user=b'{"id":5.0}')
    sm.put_secret_value.assert_not_called()


class Recording(Response):
    def read(self, size=-1):
        self.sizes = getattr(self, 'sizes', []) + [size]
        return super().read(size)


def test_provider_response_read_is_bounded_to_one_byte_over_the_limit():
    body = b' ' * (source_rotation.MAX_RESPONSE - len(json.dumps(TOKENS))) + json.dumps(TOKENS).encode()
    response = Recording(body)
    with patch('auth.source_rotation.open_url', return_value=response):
        assert source_rotation._read(object()) == TOKENS
    assert response.sizes == [source_rotation.MAX_RESPONSE + 1]
