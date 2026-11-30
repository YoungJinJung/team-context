"""Inspect the COA Context Manager's gateway-only perimeter; this does not authorize private data."""
import argparse
import json
import re

import boto3

_RUNTIME = re.compile(r'arn:(aws(?:-[a-z]+)*):bedrock-agentcore:([a-z0-9-]+):([0-9]{12}):runtime/([A-Za-z][A-Za-z0-9_]{0,47}-[A-Za-z0-9]{10})')
_GATEWAY_ID = re.compile(r'((?:[0-9a-z]-?){1,100})-[0-9a-z]{10}')
_ENDPOINT = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,47}')
_VERSION = re.compile(r'[1-9][0-9]{0,4}')
TOKEN_HEADER = 'X-Amzn-Bedrock-AgentCore-Runtime-Custom-Team-Context-Token'
_INVOKE = {'bedrock-agentcore:InvokeAgentRuntime', 'bedrock-agentcore:InvokeAgentRuntime*', 'bedrock-agentcore:*', '*'}
_NEGATED = {'NotAction', 'NotPrincipal', 'NotResource'}


def _endpoints(client, runtime_id, runtime_arn):
    endpoints, seen_tokens, token = {}, set(), None
    for _ in range(10):
        params = {'agentRuntimeId': runtime_id, 'maxResults': 100}
        if token is not None:
            params['nextToken'] = token
        page = client.list_agent_runtime_endpoints(**params)
        rows = page['runtimeEndpoints']
        if not isinstance(rows, list):
            raise ValueError('Invalid runtime endpoints')
        for row in rows:
            name = row['name']
            version = row.get('liveVersion')
            if not isinstance(name, str) or not _ENDPOINT.fullmatch(name) or name in endpoints or not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise ValueError('Invalid runtime endpoint')
            if row.get('agentRuntimeArn') != runtime_arn or row.get('agentRuntimeEndpointArn') != runtime_arn + '/runtime-endpoint/' + name or row.get('status') != 'READY' or row.get('targetVersion', version) != version:
                raise ValueError('Unstable runtime endpoint')
            endpoints[name] = version
        token = page.get('nextToken')
        if token is None:
            if 'DEFAULT' not in endpoints:
                raise ValueError('Missing default endpoint')
            return endpoints
        if not isinstance(token, str) or not token or token in seen_tokens:
            raise ValueError('Invalid pagination')
        seen_tokens.add(token)
    raise ValueError('Too many pages')


def _statements(document):
    statements = document['Statement']
    statements = [statements] if isinstance(statements, dict) else statements
    if not isinstance(statements, list) or not statements or any(not isinstance(s, dict) or _NEGATED & set(s) for s in statements):
        raise ValueError
    return statements


def _listed(value):
    return [value] if isinstance(value, str) else value


def _check_resource_policy(document, runtime_arn, role_arn):
    """Only the gateway role may be allowed, and every other principal must be denied invoke."""
    statements = _statements(document)
    denied = False
    for statement in statements:
        if statement.get('Effect') == 'Allow':
            if statement.get('Principal') != {'AWS': role_arn}:
                raise ValueError
        elif statement.get('Effect') == 'Deny':
            denied = denied or (
                statement.get('Principal') in ({'AWS': '*'}, '*')
                and bool(_INVOKE & set(_listed(statement.get('Action', ()))))
                and set(_listed(statement.get('Resource', ()))) <= {runtime_arn, '*'}
                and bool(_listed(statement.get('Resource', ())))
                and statement.get('Condition') == {'ArnNotEquals': {'aws:PrincipalArn': role_arn}})
        else:
            raise ValueError
    if not denied:
        raise ValueError


def _check_role_trust(document, gateway_pattern, account):
    """Every allowed assumer must be AgentCore acting for a gateway with this name in this account."""
    allows = [s for s in _statements(document) if s.get('Effect') != 'Deny']
    expected = {'StringEquals': {'aws:SourceAccount': account}, 'ArnLike': {'aws:SourceArn': gateway_pattern}}
    if not allows or any(s.get('Effect') != 'Allow' or s.get('Principal') != {'Service': 'bedrock-agentcore.amazonaws.com'}
                         or _listed(s.get('Action')) != ['sts:AssumeRole'] or s.get('Condition') != expected for s in allows):
        raise ValueError


def check(client, iam, runtime_arn, gateway_arn):
    """Check the runtime's endpoints, authorization, resource policy and gateway role trust, not private-data safety."""
    try:
        match = _RUNTIME.fullmatch(runtime_arn) if isinstance(runtime_arn, str) else None
        if not match:
            raise ValueError('Invalid runtime')
        partition, region, account, runtime_id = match.groups()
        prefix = f'arn:{partition}:bedrock-agentcore:{region}:{account}:gateway/'
        gateway = _GATEWAY_ID.fullmatch(gateway_arn[len(prefix):]) if isinstance(gateway_arn, str) and gateway_arn.startswith(prefix) else None
        if not gateway or client.meta.region_name != region:
            raise ValueError('Invalid gateway')
        # The gateway stack names the gateway and its role alike; an ID is that name plus a random suffix.
        name = gateway.group(1)
        role_arn = f'arn:{partition}:iam::{account}:role/{name}'
        endpoints = _endpoints(client, runtime_id, runtime_arn)
        if set(endpoints) != {'DEFAULT'}:
            raise ValueError('Runtime has endpoints besides DEFAULT')
        runtime = client.get_agent_runtime(agentRuntimeId=runtime_id, agentRuntimeVersion=endpoints['DEFAULT'])
        if runtime.get('agentRuntimeArn') != runtime_arn or runtime.get('agentRuntimeId') != runtime_id or runtime.get('agentRuntimeVersion') != endpoints['DEFAULT'] or runtime.get('status') != 'READY':
            raise ValueError('Invalid runtime version')
        # No JWT authorizer means IAM authorization; only the user-token header reaches the runtime.
        if runtime.get('authorizerConfiguration') or runtime.get('requestHeaderConfiguration') != {'requestHeaderAllowlist': [TOKEN_HEADER]}:
            raise ValueError('Runtime is not IAM-authorized with the token header')
        _check_resource_policy(json.loads(client.get_resource_policy(resourceArn=runtime_arn)['policy']), runtime_arn, role_arn)
        role = iam.get_role(RoleName=name)['Role']
        if role.get('Arn') != role_arn:
            raise ValueError('Unexpected gateway role')
        _check_role_trust(role['AssumeRolePolicyDocument'], f'{prefix}{name}-*', account)
        if _endpoints(client, runtime_id, runtime_arn) != endpoints:
            raise ValueError('Runtime endpoints changed')
    except Exception:
        raise ValueError('Unable to verify gateway-only runtime configuration') from None
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-arn', required=True)
    parser.add_argument('--gateway-arn', required=True)
    parser.add_argument('--region', required=True)
    args = parser.parse_args()
    try:
        client = boto3.client('bedrock-agentcore-control', region_name=args.region)
        iam = boto3.client('iam', region_name=args.region)
        check(client, iam, args.runtime_arn, args.gateway_arn)
    except Exception:
        parser.exit(1, 'Unable to verify gateway-only runtime configuration.\n')
    print('Gateway-only runtime configuration observed. This does not establish private-data safety.')


if __name__ == '__main__':
    main()
