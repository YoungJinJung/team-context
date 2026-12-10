import json
import time
from uuid import uuid4
from unittest.mock import patch

import pytest
pytest.importorskip('coa_common')
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from auth.coa_identity import CoaIdentity, Principal

TENANT = '12345678-1234-1234-1234-123456789abc'
USER = '87654321-4321-4321-4321-cba987654321'
ISSUER = f'https://login.microsoftonline.com/{TENANT}/v2.0'
AUD = 'api://team-context'
SCOPE = 'context.connect'
COGNITO = 'https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123'
WEB = '11111111-2222-3333-4444-555555555555'
MCP = '66666666-7777-8888-9999-aaaaaaaaaaaa'


@pytest.fixture(scope='module')
def private_key():
    return rsa.generate_private_key(public_exponent=65537,key_size=2048)


def configured(issuer=ISSUER,mode='entra'):
    return CoaIdentity(issuer,AUD,'us-east-1',SCOPE,mode,True,authorized_parties=(WEB,MCP) if mode=='entra' else None)


def jwks(key):
    result=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    result.update({'kid':'test-key','alg':'RS256','use':'sig'})
    return {'keys':[result]}


def claims(**changes):
    now=int(time.time())
    return {'iss':ISSUER,'sub':'user-subject','aud':AUD,'tid':TENANT,'oid':USER,'ver':'2.0','azp':WEB,
            'scp':'openid context.connect','iat':now-10,'exp':now+300,**changes}


def signed(key,payload):
    return 'Bearer '+jwt.encode(payload,key,algorithm='RS256',headers={'kid':'test-key'})


def verify(verifier,key,payload):
    with patch.object(verifier._authorizer,'_get_jwks',return_value=jwks(key)):
        return verifier.verify(signed(key,payload))


def test_real_coa_authorizer_verifies_signed_entra_user(private_key):
    principal=verify(configured(),private_key,claims())
    assert principal==Principal(ISSUER,'user-subject')


def test_issuer_qualified_subject_does_not_alias_other_tenants(private_key):
    other=str(uuid4()); issuer=f'https://login.microsoftonline.com/{other}/v2.0'
    first=verify(configured(),private_key,claims())
    second=verify(configured(issuer),private_key,claims(iss=issuer,tid=other))
    assert first != second and second==Principal(issuer,'user-subject')


@pytest.mark.parametrize('changes',[
    {'aud':'wrong'}, {'iss':'https://evil.example'}, {'tid':str(uuid4())}, {'oid':'bad'}, {'oid':None},
    {'ver':'1.0'}, {'sub':''}, {'sub':None}, {'sub':'bad\nsubject'}, {'scp':'context.connect.other'},
    {'scp':['context.connect']}, {'scp':''}, {'exp':1}, {'exp':int(time.time())-1}, {'exp':'9999999999'},
    {'nbf':int(time.time())+3600}, {'iat':int(time.time())+3600}, {'nbf':'1'}, {'iat':True},
])
def test_entra_claim_failures_are_denied(private_key,changes):
    assert verify(configured(),private_key,claims(**changes)) is None


@pytest.mark.parametrize('field',['iss','aud','tid','oid','ver','azp','sub','scp','exp'])
def test_missing_claims_are_denied(private_key,field):
    payload=claims();del payload[field]
    assert verify(configured(),private_key,payload) is None


def test_signature_and_key_failure_are_denied(private_key):
    attacker=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    verifier=configured()
    with patch.object(verifier._authorizer,'_get_jwks',return_value=jwks(private_key)):
        assert verifier.verify(signed(attacker,claims())) is None
    with patch.object(verifier._authorizer,'_get_jwks',side_effect=OSError('private')):
        assert verifier.verify(signed(private_key,claims())) is None


def test_application_token_without_delegated_scope_is_denied(private_key):
    payload=claims(roles=['context.connect']);del payload['scp']
    assert verify(configured(),private_key,payload) is None


def test_cognito_access_token_requires_user_and_scope(private_key):
    now=int(time.time())
    payload={'iss':COGNITO,'sub':'cognito-user','client_id':AUD,'token_use':'access','username':'user',
             'scope':'openid context.connect','iat':now-5,'exp':now+300}
    verifier=configured(COGNITO,'cognito')
    assert verify(verifier,private_key,payload)==Principal(COGNITO,'cognito-user')
    for changes in ({'username':''},{'username':None},{'token_use':'id'},{'scope':'openid'},{'scope':['context.connect']}):
        assert verify(verifier,private_key,{**payload,**changes}) is None
    no_user=dict(payload);del no_user['username']
    assert verify(verifier,private_key,no_user) is None


@pytest.mark.parametrize('authorization',[None,'','Basic token','Bearer ','Bearer '+'x'*16385,42])
def test_malformed_header_does_not_call_authorizer(authorization):
    verifier=configured()
    with patch.object(verifier._authorizer,'verify_claims') as auth:
        assert verifier.verify(authorization) is None
        if authorization != 'Bearer ': auth.assert_not_called()


@pytest.mark.parametrize('changes',[
    {'auth_enabled':False},{'auth_enabled':None},{'issuer':'http://login.microsoftonline.com/'+TENANT+'/v2.0'},
    {'issuer':'https://evil.example/'+TENANT+'/v2.0'},{'issuer':ISSUER+'?x=1'},{'issuer':ISSUER+'#fragment'},
    {'issuer':'https://user@login.microsoftonline.com/'+TENANT+'/v2.0'},{'issuer':'https://login.microsoftonline.com:444/'+TENANT+'/v2.0'},
    {'issuer':'https://login.microsoftonline.com/bad/v2.0'},{'mode':'other'}, {'audience':''}, {'region':''}, {'scope':''}, {'scope':'one two'},
])
def test_invalid_config_fails_closed(changes):
    config={'issuer':ISSUER,'audience':AUD,'region':'us-east-1','scope':SCOPE,'mode':'entra','auth_enabled':True,'authorized_parties':[WEB]}
    config.update(changes)
    with pytest.raises(ValueError): CoaIdentity(**config)


def test_invalid_cognito_region_or_pool_rejected():
    with pytest.raises(ValueError): CoaIdentity('https://cognito-idp.us-west-2.amazonaws.com/us-east-1_abc',AUD,'us-east-1',SCOPE,'cognito',True)
    with pytest.raises(ValueError): CoaIdentity('https://cognito-idp.us-east-1.amazonaws.com/other',AUD,'us-east-1',SCOPE,'cognito',True)


@pytest.mark.parametrize('subject,valid',[
    ('a'*255,True),('a'*256,False),('name with space',True),('bad\x1f',False),('bad\x7f',False),('name\x80',True),
])
def test_subject_length_and_control_character_boundaries(private_key,subject,valid):
    result=verify(configured(),private_key,claims(sub=subject))
    assert result == (Principal(ISSUER,subject) if valid else None)


@pytest.mark.parametrize('issuer',[
    'https:///missing',
    'https://:password@login.microsoftonline.com/'+TENANT+'/v2.0',
    'https://login.microsoftonline.com/'+TENANT,
    'https://login.microsoftonline.com/'+TENANT+'/v2.0/extra',
    'https://login.microsoftonline.com/'+TENANT+'/v1.0',
])
def test_bad_issuer_syntax_rejected(issuer):
    with pytest.raises(ValueError,match='^Invalid issuer$'):
        CoaIdentity(issuer,AUD,'us-east-1',SCOPE,'entra',True,authorized_parties=[WEB])


def test_cognito_uppercase_pool_is_supported():
    verifier=configured('https://cognito-idp.us-east-1.amazonaws.com/us-east-1_AbC123','cognito')
    assert verifier._mode == 'cognito'


def test_request_length_and_time_boundaries_are_strict():
    verifier=configured(); now=1700000000
    valid=claims(iat=now,nbf=now,exp=now+1)
    with patch('auth.coa_identity.time.time',return_value=now), patch.object(verifier._authorizer,'verify_claims',return_value=valid) as call:
        exactly='Bearer '+'x'*(16384-len('Bearer '))
        assert verifier.verify(exactly)==Principal(ISSUER,'user-subject')
        assert verifier.verify(exactly+'x') is None
        call.assert_called_once_with(exactly)
        call.reset_mock()
        call.return_value={**valid,'exp':now}
        assert verifier.verify('Bearer test') is None
        call.return_value={**valid,'iat':now+1}
        assert verifier.verify('Bearer test') is None
        call.return_value={**valid,'nbf':now+1}
        assert verifier.verify('Bearer test') is None


def test_configuration_errors_are_safe_and_actionable():
    with pytest.raises(ValueError,match='^Invalid authentication configuration$'):
        CoaIdentity(ISSUER,'','us-east-1',SCOPE,'entra',True)
    with pytest.raises(ValueError,match='^Invalid identity provider$'):
        CoaIdentity(ISSUER,AUD,'us-east-1',SCOPE,'unknown',True)
    with pytest.raises(ValueError,match='^Invalid issuer$'):
        CoaIdentity('https://evil.example/private',AUD,'us-east-1',SCOPE,'cognito',True)
    with pytest.raises(ValueError,match='^Invalid issuer$'):
        CoaIdentity('https://login.microsoftonline.com/bad/v2.0',AUD,'us-east-1',SCOPE,'entra',True,authorized_parties=[WEB])


def test_cognito_access_token_rejects_unexpected_client_even_with_matching_audience(private_key):
    now = int(time.time())
    payload = {'iss': COGNITO, 'sub': 'cognito-user', 'aud': AUD, 'client_id': 'other-client',
               'token_use': 'access', 'username': 'user', 'scope': SCOPE, 'iat': now - 5, 'exp': now + 300}
    assert verify(configured(COGNITO, 'cognito'), private_key, payload) is None
    assert verify(configured(COGNITO, 'cognito'), private_key, {**payload, 'client_id': AUD}) == Principal(COGNITO, 'cognito-user')
    del payload['client_id']
    assert verify(configured(COGNITO, 'cognito'), private_key, payload) is None
    assert verify(configured(COGNITO, 'cognito'), private_key, {**payload, 'client_id': AUD, 'aud': 'https://resource.example'}) is None


def test_resource_bound_cognito_access_token_requires_both_audience_and_client(private_key):
    now = int(time.time())
    resource = 'https://api.example.test/team-context'
    client = 'cognitoClient123'
    verifier = CoaIdentity(COGNITO, resource, 'us-east-1', SCOPE, 'cognito', True, client_id=client)
    payload = {'iss': COGNITO, 'sub': 'cognito-user', 'aud': resource, 'client_id': client,
               'token_use': 'access', 'username': 'user', 'scope': SCOPE, 'iat': now - 5, 'exp': now + 300}
    assert verify(verifier, private_key, payload) == Principal(COGNITO, 'cognito-user')
    for changes in ({'aud': 'https://other.example.test'}, {'aud': [resource]}, {'aud': None},
                    {'client_id': 'wrong-client'}, {'client_id': None}, {'token_use': 'id'},
                    {'scope': 'openid'}, {'username': ''}, {'exp': now - 1}):
        assert verify(verifier, private_key, {**payload, **changes}) is None
    for field in ('aud', 'client_id'):
        missing = dict(payload)
        del missing[field]
        assert verify(verifier, private_key, missing) is None
    attacker = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with patch.object(verifier._authorizer, '_get_jwks', return_value=jwks(private_key)):
        assert verifier.verify(signed(attacker, payload)) is None


def test_resource_bound_mode_never_falls_back_from_missing_audience_to_client(private_key):
    now = int(time.time())
    client = 'cognitoClient123'
    verifier = CoaIdentity(COGNITO, client, 'us-east-1', SCOPE, 'cognito', True, client_id=client)
    payload = {'iss': COGNITO, 'sub': 'cognito-user', 'client_id': client, 'token_use': 'access',
               'username': 'user', 'scope': SCOPE, 'iat': now - 5, 'exp': now + 300}
    assert verify(verifier, private_key, payload) is None
    assert verify(verifier, private_key, {**payload, 'aud': client}) == Principal(COGNITO, 'cognito-user')


@pytest.mark.parametrize('client_id', ['', ' ', 'a' * 129, '../bad', 'bad\nclient', 123, [], {}])
def test_resource_bound_mode_rejects_invalid_client_configuration(client_id):
    with pytest.raises(ValueError, match='^Invalid authentication configuration$'):
        CoaIdentity(COGNITO, 'https://api.example.test', 'us-east-1', SCOPE, 'cognito', True, client_id=client_id)


def test_client_configuration_is_not_silently_ignored_for_entra():
    with pytest.raises(ValueError, match='^Invalid authentication configuration$'):
        CoaIdentity(ISSUER, AUD, 'us-east-1', SCOPE, 'entra', True, client_id='client123', authorized_parties=[WEB])


@pytest.mark.parametrize('client_id', ['a', 'a' * 128, 'client_123+'])
def test_resource_bound_mode_accepts_cognito_client_id_boundaries(private_key, client_id):
    resource = 'https://api.example.test'
    verifier = CoaIdentity(COGNITO, resource, 'us-east-1', SCOPE, 'cognito', True, client_id=client_id)
    payload = {'iss': COGNITO, 'sub': 'cognito-user', 'aud': resource, 'client_id': client_id,
               'token_use': 'access', 'username': 'user', 'scope': SCOPE, 'exp': int(time.time()) + 300}
    assert verify(verifier, private_key, payload) == Principal(COGNITO, 'cognito-user')


@pytest.mark.parametrize('azp', [WEB, MCP])
def test_entra_accepts_each_authorized_party(private_key, azp):
    assert verify(configured(), private_key, claims(azp=azp)) == Principal(ISSUER, 'user-subject')


@pytest.mark.parametrize('azp', [str(uuid4()), MCP.upper(), AUD, '', None, [WEB], {'id': WEB}, 1])
def test_entra_rejects_token_from_unlisted_client(private_key, azp):
    assert verify(configured(), private_key, claims(azp=azp)) is None


def test_entra_ignores_v1_appid_when_azp_is_not_listed(private_key):
    assert verify(configured(), private_key, claims(azp=str(uuid4()), appid=WEB)) is None


@pytest.mark.parametrize('parties', [None, [], (), '', WEB, [WEB, ''], [MCP.upper()], ['not-a-uuid'], [1], [[WEB]], {WEB: 1}.values()])
def test_entra_requires_valid_authorized_parties(parties):
    with pytest.raises(ValueError, match='^Invalid authentication configuration$'):
        CoaIdentity(ISSUER, AUD, 'us-east-1', SCOPE, 'entra', True, authorized_parties=parties)


def test_entra_authorized_parties_accept_one_use_iterables(private_key):
    verifier = CoaIdentity(ISSUER, AUD, 'us-east-1', SCOPE, 'entra', True, authorized_parties=iter([WEB]))
    assert verify(verifier, private_key, claims()) == Principal(ISSUER, 'user-subject')


def test_authorized_parties_are_not_silently_ignored_for_cognito():
    with pytest.raises(ValueError, match='^Invalid authentication configuration$'):
        CoaIdentity(COGNITO, AUD, 'us-east-1', SCOPE, 'cognito', True, authorized_parties=[WEB])


def _bound_payload(client):
    now = int(time.time())
    return {'iss': COGNITO, 'sub': 'cognito-user', 'aud': 'https://api.example.test', 'client_id': client,
            'token_use': 'access', 'username': 'user', 'scope': SCOPE, 'email': 'u@example.test',
            'cognito:groups': ['team-a'], 'iat': now - 5, 'exp': now + 300}


@pytest.mark.parametrize('client_id', [['webClient', 'mcpClient'], ('webClient', 'mcpClient')])
def test_resource_bound_mode_accepts_each_listed_client(private_key, client_id):
    verifier = CoaIdentity(COGNITO, 'https://api.example.test', 'us-east-1', SCOPE, 'cognito', True, client_id=client_id)
    for client in ('webClient', 'mcpClient'):
        assert verify(verifier, private_key, _bound_payload(client)) == Principal(COGNITO, 'cognito-user')
    for client in ('otherClient', 'webclient', None):
        assert verify(verifier, private_key, _bound_payload(client)) is None


@pytest.mark.parametrize('client_id', [['webClient', ''], ['webClient', 1], ['webClient', '../bad'], [['webClient']], {'webClient'}])
def test_resource_bound_mode_rejects_invalid_client_lists(client_id):
    with pytest.raises(ValueError, match='^Invalid authentication configuration$'):
        CoaIdentity(COGNITO, 'https://api.example.test', 'us-east-1', SCOPE, 'cognito', True, client_id=client_id)


def test_verify_claims_returns_the_verified_claims(private_key):
    verifier = CoaIdentity(COGNITO, 'https://api.example.test', 'us-east-1', SCOPE, 'cognito', True, client_id=['webClient', 'mcpClient'])
    payload = _bound_payload('mcpClient')
    with patch.object(verifier._authorizer, '_get_jwks', return_value=jwks(private_key)):
        principal, verified = verifier.verify_claims(signed(private_key, payload))
        assert principal == Principal(COGNITO, 'cognito-user')
        assert verified == payload
        verified['sub'] = 'changed'
        assert verifier.verify_claims(signed(private_key, payload))[1]['sub'] == 'cognito-user'
        assert verifier.verify_claims(signed(private_key, {**payload, 'token_use': 'id'})) is None
