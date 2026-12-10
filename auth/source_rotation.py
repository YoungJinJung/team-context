"""Refresh stored provider credentials as a Secrets Manager rotation function (issue #72).

Secrets Manager runs at most one rotation per secret at a time, so exactly one
process spends the single-use refresh token. Readers keep using AWSCURRENT until
finishSecret moves it, and a retried createSecret reuses the pending version
instead of refreshing twice. Every failure inside a step surfaces only as
``Credential rotation failed at <step>``, never with provider responses or tokens.
"""
import json
import os
import time
import urllib.parse
import urllib.request

import boto3
from botocore.exceptions import ClientError

from auth.transport import open_url, valid_secret

MAX_RESPONSE = 65536
TOKEN_URLS = {'github': 'https://github.com/login/oauth/access_token', 'gitlab': 'https://gitlab.com/oauth/token'}
USER_URLS = {'github': 'https://api.github.com/user', 'gitlab': 'https://gitlab.com/api/v4/user'}
FIELDS = {'issuer', 'subject', 'provider', 'provider_user_id', 'access_token', 'refresh_token', 'expires_at'}
IDENTITY = ('issuer', 'subject', 'provider', 'provider_user_id')
STEPS = ('createSecret', 'setSecret', 'testSecret', 'finishSecret')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate credential field')
        result[key] = value
    return result


def _credential(raw):
    data = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(data, dict) or set(data) != FIELDS or data['provider'] not in TOKEN_URLS
            or not all(isinstance(data[k], str) and data[k] for k in ('issuer', 'subject'))
            or type(data['provider_user_id']) is not int or data['provider_user_id'] <= 0
            or not valid_secret(data['access_token']) or not valid_secret(data['refresh_token'])
            or type(data['expires_at']) is not int):
        raise ValueError
    return data


def _read(request):
    with open_url(request) as response:
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError
    return json.loads(body)


class Rotation:
    """``clients`` maps provider to its OAuth client: ``client_id``, plus ``redirect_uri`` for GitLab."""

    def __init__(self, secrets_manager, clients, github_app_secret=None):
        if not isinstance(clients, dict) or not clients or set(clients) - set(TOKEN_URLS):
            raise ValueError('Invalid rotation configuration')
        for provider, client in clients.items():
            needed = {'client_id', 'redirect_uri'} if provider == 'gitlab' else {'client_id'}
            if not isinstance(client, dict) or set(client) != needed or not all(isinstance(v, str) and v for v in client.values()):
                raise ValueError('Invalid rotation configuration')
        if 'github' in clients and not (isinstance(github_app_secret, str) and github_app_secret):
            raise ValueError('Invalid rotation configuration')
        self._secrets = secrets_manager
        self._clients = clients
        self._github_app_secret = github_app_secret

    def handle(self, event):
        step = event.get('Step') if isinstance(event, dict) else None
        if step not in STEPS:
            raise ValueError('Invalid rotation step')
        try:
            secret_id, token = event['SecretId'], event['ClientRequestToken']
            metadata = self._secrets.describe_secret(SecretId=secret_id)
            if not metadata.get('RotationEnabled'):
                raise ValueError
            stages = metadata.get('VersionIdsToStages', {})
            if token not in stages:
                raise ValueError
            if 'AWSCURRENT' in stages[token]:
                return
            if 'AWSPENDING' not in stages[token]:
                raise ValueError
            if step == 'createSecret':
                self._create(secret_id, token)
            elif step == 'testSecret':
                self._test(secret_id, token)
            elif step == 'finishSecret':
                self._finish(secret_id, token, stages)
        except Exception:
            raise RuntimeError(f'Credential rotation failed at {step}') from None

    def _current(self, secret_id):
        return _credential(self._secrets.get_secret_value(SecretId=secret_id, VersionStage='AWSCURRENT')['SecretString'])

    def _create(self, secret_id, token):
        try:
            self._secrets.get_secret_value(SecretId=secret_id, VersionId=token, VersionStage='AWSPENDING')
            return  # A retried step: the refresh token is already spent.
        except ClientError as error:
            if error.response['Error']['Code'] != 'ResourceNotFoundException':
                raise
        current = self._current(secret_id)
        started = int(time.time())
        tokens = self._refresh(current)
        if self._provider_user(current['provider'], tokens['access_token']) != current['provider_user_id']:
            raise ValueError
        pending = {**current, 'access_token': tokens['access_token'], 'refresh_token': tokens['refresh_token'],
                   'expires_at': started + tokens['expires_in']}
        self._secrets.put_secret_value(SecretId=secret_id, ClientRequestToken=token,
                                       SecretString=json.dumps(pending), VersionStages=['AWSPENDING'])

    def _refresh(self, current):
        provider = current['provider']
        client = self._clients.get(provider)
        if client is None:
            raise ValueError
        fields = {'grant_type': 'refresh_token', 'client_id': client['client_id'], 'refresh_token': current['refresh_token']}
        if provider == 'github':
            secret = json.loads(self._secrets.get_secret_value(SecretId=self._github_app_secret)['SecretString'])
            if not isinstance(secret, dict) or not valid_secret(secret.get('client_secret')):
                raise ValueError
            fields['client_secret'] = secret['client_secret']
        else:
            fields['redirect_uri'] = client['redirect_uri']
        request = urllib.request.Request(TOKEN_URLS[provider], data=urllib.parse.urlencode(fields).encode(), method='POST',
                                         headers={'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json'})
        tokens = _read(request)
        if (not isinstance(tokens, dict) or not valid_secret(tokens.get('access_token')) or not valid_secret(tokens.get('refresh_token'))
                or not isinstance(tokens.get('token_type'), str) or tokens['token_type'].lower() != 'bearer'
                or type(tokens.get('expires_in')) is not int or not 0 < tokens['expires_in'] <= 86400):
            raise ValueError
        return tokens

    def _provider_user(self, provider, token):
        request = urllib.request.Request(USER_URLS[provider], headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/json', 'User-Agent': 'team-context-mvp'})
        user = _read(request)
        if not isinstance(user, dict) or type(user.get('id')) is not int or user['id'] <= 0:
            raise ValueError
        return user['id']

    def _test(self, secret_id, token):
        pending = _credential(self._secrets.get_secret_value(SecretId=secret_id, VersionId=token, VersionStage='AWSPENDING')['SecretString'])
        current = self._current(secret_id)
        if any(pending[k] != current[k] for k in IDENTITY) or not time.time() < pending['expires_at']:
            raise ValueError

    def _finish(self, secret_id, token, stages):
        current = next(version for version, labels in stages.items() if 'AWSCURRENT' in labels)
        self._secrets.update_secret_version_stage(SecretId=secret_id, VersionStage='AWSCURRENT',
                                                  MoveToVersionId=token, RemoveFromVersionId=current)


def handler(event, context):
    """Lambda entry point. Configuration comes from the function environment, never the event."""
    clients = json.loads(os.environ['TEAM_CONTEXT_ROTATION_CLIENTS'])
    Rotation(boto3.client('secretsmanager'), clients, os.environ.get('TEAM_CONTEXT_GITHUB_APP_SECRET')).handle(event)
