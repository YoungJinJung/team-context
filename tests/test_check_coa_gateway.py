import json
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import Mock

import boto3
import pytest
from botocore.stub import Stubber

from scripts.check_coa_gateway import check
from scripts import check_coa_gateway

RUNTIME='arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/CoaRuntime-0123456789'
GATEWAY='arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/gateway-0123456789'
RID='CoaRuntime-0123456789'
TIME=datetime(2026,1,1,tzinfo=timezone.utc)


def endpoint(name='DEFAULT', version='1'):
    return {'name':name,'agentRuntimeArn':RUNTIME,'agentRuntimeEndpointArn':RUNTIME+'/runtime-endpoint/'+name,
            'status':'READY','liveVersion':version,'targetVersion':version,'id':'Test-0123456789',
            'createdAt':TIME,'lastUpdatedAt':TIME}


ROLE='arn:aws:iam::123456789012:role/gateway'
HEADER='X-Amzn-Bedrock-AgentCore-Runtime-Custom-Team-Context-Token'


def runtime(version='1'):
    return {'agentRuntimeArn':RUNTIME,'agentRuntimeId':RID,'agentRuntimeVersion':version,'status':'READY',
            'agentRuntimeName':'CoaRuntime','createdAt':TIME,'lastUpdatedAt':TIME,
            'roleArn':'arn:aws:iam::123456789012:role/runtime','lifecycleConfiguration':{},
            'requestHeaderConfiguration':{'requestHeaderAllowlist':[HEADER]}}


def allow(principal=None):
    return {'Sid':'AllowTeamContextGateway','Effect':'Allow','Principal':principal or {'AWS':ROLE},
            'Action':['bedrock-agentcore:InvokeAgentRuntime*'],'Resource':RUNTIME}


def deny(**change):
    return {'Sid':'DenyOtherPrincipals','Effect':'Deny','Principal':{'AWS':'*'},'Action':['bedrock-agentcore:InvokeAgentRuntime*'],
            'Resource':RUNTIME,'Condition':{'ArnNotEquals':{'aws:PrincipalArn':ROLE}},**change}


def resource_policy(*statements):
    return {'policy':json.dumps({'Version':'2012-10-17','Statement':list(statements or (allow(),deny()))})}


def trust(**change):
    return {'Effect':'Allow','Principal':{'Service':'bedrock-agentcore.amazonaws.com'},'Action':'sts:AssumeRole',
            'Condition':{'StringEquals':{'aws:SourceAccount':'123456789012'},
                         'ArnLike':{'aws:SourceArn':'arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/gateway-*'}},**change}


def role(*statements, arn=ROLE):
    return {'Role':{'Arn':arn,'RoleName':'gateway','AssumeRolePolicyDocument':{'Version':'2012-10-17','Statement':list(statements or (trust(),))}}}


def client():
    value=Mock();value.meta.region_name='us-east-1'
    value.list_agent_runtime_endpoints.return_value={'runtimeEndpoints':[endpoint()]}
    value.get_agent_runtime.return_value=runtime()
    value.get_resource_policy.return_value=resource_policy()
    return value


def iam():
    value=Mock();value.get_role.return_value=role()
    return value


def test_checks_endpoint_runtime_policy_and_role_trust():
    api,identity=client(),iam()
    assert check(api,identity,RUNTIME,GATEWAY) is True
    assert api.list_agent_runtime_endpoints.call_count==2
    api.get_agent_runtime.assert_called_once_with(agentRuntimeId=RID,agentRuntimeVersion='1')
    api.get_resource_policy.assert_called_once_with(resourceArn=RUNTIME)
    identity.get_role.assert_called_once_with(RoleName='gateway')


def test_uses_real_botocore_api_contract_without_aws_credentials():
    api=boto3.client('bedrock-agentcore-control',region_name='us-east-1',aws_access_key_id='fake',aws_secret_access_key='fake')
    identity=boto3.client('iam',region_name='us-east-1',aws_access_key_id='fake',aws_secret_access_key='fake')
    with Stubber(api) as stub, Stubber(identity) as iam_stub:
        page={'runtimeEndpoints':[endpoint()]}
        expected={'agentRuntimeId':RID,'maxResults':100}
        stub.add_response('list_agent_runtime_endpoints',page,expected)
        stub.add_response('get_agent_runtime',runtime(),{'agentRuntimeId':RID,'agentRuntimeVersion':'1'})
        stub.add_response('get_resource_policy',resource_policy(),{'resourceArn':RUNTIME})
        stub.add_response('list_agent_runtime_endpoints',page,expected)
        document=role()['Role']
        iam_stub.add_response('get_role',{'Role':{**document,'Path':'/','RoleId':'AROAEXAMPLEEXAMPLE01','CreateDate':TIME,
            'AssumeRolePolicyDocument':json.dumps(document['AssumeRolePolicyDocument'])}},{'RoleName':'gateway'})
        assert check(api,identity,RUNTIME,GATEWAY) is True
        stub.assert_no_pending_responses()
        iam_stub.assert_no_pending_responses()


def test_rejects_endpoints_besides_default():
    api=client();api.list_agent_runtime_endpoints.return_value={'runtimeEndpoints':[endpoint(),endpoint('PROD','2')]}
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)
    api.get_agent_runtime.assert_not_called()


@pytest.mark.parametrize('change',[
    {'authorizerConfiguration':{'customJWTAuthorizer':{'discoveryUrl':'https://issuer.example/.well-known/openid-configuration'}}},
    {'requestHeaderConfiguration':{'requestHeaderAllowlist':[HEADER,'Authorization']}},
    {'requestHeaderConfiguration':{'requestHeaderAllowlist':['Authorization']}},
    {'requestHeaderConfiguration':None},
])
def test_rejects_jwt_authorization_or_other_headers(change):
    api=client();api.get_agent_runtime.return_value={**runtime(),**change}
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)


@pytest.mark.parametrize('statements',[
    (allow(),),
    (allow(),deny(Condition={'ArnNotEquals':{'aws:PrincipalArn':ROLE+'-other'}})),
    (allow(),deny(Condition={'ArnNotLike':{'aws:PrincipalArn':'arn:*'}})),
    (allow(),deny(Condition={'ArnNotEquals':{'aws:PrincipalArn':ROLE},'Bool':{'aws:SecureTransport':'false'}})),
    (allow(),deny(Principal={'AWS':'arn:aws:iam::123456789012:root'})),
    (allow(),deny(Action=['bedrock-agentcore:GetAgentRuntime'])),
    (allow(),deny(Resource='arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/Other-0123456789')),
    (allow(),deny(Resource=[])),
    (allow(),{**deny(),'NotPrincipal':{'AWS':ROLE}}),
    (allow({'AWS':'*'}),deny()),
    (allow({'AWS':[ROLE,'arn:aws:iam::123456789012:role/other']}),deny()),
    (allow({'Service':'bedrock-agentcore.amazonaws.com'}),deny()),
    (allow(),deny(),{'Effect':'Audit'}),
])
def test_rejects_resource_policies_that_admit_others(statements):
    api=client();api.get_resource_policy.return_value=resource_policy(*statements)
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)


@pytest.mark.parametrize('statements',[
    (deny(Principal='*',Action='bedrock-agentcore:InvokeAgentRuntime',Resource=[RUNTIME]),allow()),
    (allow(),deny(Action='*',Resource='*')),
])
def test_accepts_equivalent_resource_policy_forms(statements):
    api=client();api.get_resource_policy.return_value=resource_policy(*statements)
    assert check(api,iam(),RUNTIME,GATEWAY) is True


def test_accepts_single_statement_object_in_trust_policy():
    identity=iam();identity.get_role.return_value['Role']['AssumeRolePolicyDocument']['Statement']=trust()
    assert check(client(),identity,RUNTIME,GATEWAY) is True


@pytest.mark.parametrize('statements',[
    (trust(Condition={'StringEquals':{'aws:SourceAccount':'123456789012'},'ArnLike':{'aws:SourceArn':'arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/*'}}),),
    (trust(Condition={'StringEquals':{'aws:SourceAccount':'123456789012'}}),),
    (trust(Condition={'ArnLike':{'aws:SourceArn':'arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/gateway-*'}}),),
    (trust(Principal={'Service':'lambda.amazonaws.com'}),),
    (trust(Principal={'AWS':'arn:aws:iam::123456789012:root'}),),
    (trust(Action=['sts:AssumeRole','sts:TagSession']),),
    (trust(),{'Effect':'Allow','Principal':{'AWS':'*'},'Action':'sts:AssumeRole'}),
    ({**trust(),'NotPrincipal':{'AWS':ROLE}},),
    (),
])
def test_rejects_wider_gateway_role_trust(statements):
    identity=iam()
    identity.get_role.return_value={'Role':{'Arn':ROLE,'AssumeRolePolicyDocument':{'Statement':list(statements)}}}
    with pytest.raises(ValueError): check(client(),identity,RUNTIME,GATEWAY)


def test_ignores_deny_statements_in_trust_policy():
    identity=iam();identity.get_role.return_value=role(trust(),{'Effect':'Deny','Principal':{'AWS':'*'},'Action':'sts:AssumeRole'})
    assert check(client(),identity,RUNTIME,GATEWAY) is True


def test_rejects_role_with_another_arn():
    identity=iam();identity.get_role.return_value=role(arn='arn:aws:iam::123456789012:role/path/gateway')
    with pytest.raises(ValueError): check(client(),identity,RUNTIME,GATEWAY)


@pytest.mark.parametrize('resource,gateway',[(None,GATEWAY),(RUNTIME,'bad'),(RUNTIME,GATEWAY.replace('123456789012','999999999999')),(RUNTIME,GATEWAY.replace('us-east-1','us-west-2')),(RUNTIME,GATEWAY+'*')])
def test_rejects_untrusted_arns_without_aws_calls(resource,gateway):
    api=client()
    with pytest.raises(ValueError,match='^Unable to verify gateway-only runtime configuration$'): check(api,iam(),resource,gateway)
    api.list_agent_runtime_endpoints.assert_not_called()


@pytest.mark.parametrize('change',[
    {'status':'UPDATING'}, {'liveVersion':'0'}, {'targetVersion':'2'},
    {'agentRuntimeArn':'other'}, {'agentRuntimeEndpointArn':'other'}, {'name':'PROD/../DEFAULT'},
])
def test_rejects_unstable_or_wrong_endpoints(change):
    api=client();api.list_agent_runtime_endpoints.return_value={'runtimeEndpoints':[{**endpoint(),**change}]}
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)
    api.get_agent_runtime.assert_not_called()


@pytest.mark.parametrize('change',[{'status':'UPDATING'},{'agentRuntimeArn':'other'},{'agentRuntimeId':'other'},{'agentRuntimeVersion':'2'}])
def test_rejects_wrong_runtime_version(change):
    api=client();api.get_agent_runtime.return_value={**runtime(),**change}
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)


def test_rejects_endpoint_changes_during_check():
    api=client();api.list_agent_runtime_endpoints.side_effect=[{'runtimeEndpoints':[endpoint()]},{'runtimeEndpoints':[endpoint(version='2')]}]
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)


def test_pagination_checks_second_page_and_rejects_repeated_tokens():
    api=client();pages=[{'runtimeEndpoints':[endpoint()],'nextToken':'next'}, {'runtimeEndpoints':[]}]
    api.list_agent_runtime_endpoints.side_effect=deepcopy(pages)*2
    assert check(api,iam(),RUNTIME,GATEWAY) is True
    assert api.list_agent_runtime_endpoints.call_args_list[1].kwargs == {'agentRuntimeId':RID,'maxResults':100,'nextToken':'next'}
    assert api.list_agent_runtime_endpoints.call_args_list[3].kwargs == {'agentRuntimeId':RID,'maxResults':100,'nextToken':'next'}
    api=client();api.list_agent_runtime_endpoints.return_value={'runtimeEndpoints':[],'nextToken':'repeat'}
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)


def test_sdk_failures_are_sanitized():
    api=client();api.list_agent_runtime_endpoints.side_effect=RuntimeError('sensitive data')
    with pytest.raises(ValueError,match='^Unable to verify gateway-only runtime configuration$') as error: check(api,iam(),RUNTIME,GATEWAY)
    assert 'sensitive data' not in str(error.value)


def test_rejects_wrong_region_before_querying():
    api=client();api.meta.region_name='us-west-2'
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)
    api.list_agent_runtime_endpoints.assert_not_called()


@pytest.mark.parametrize('page',[
    {'runtimeEndpoints':[]},
    {'runtimeEndpoints':None},
    {'runtimeEndpoints':[endpoint(),endpoint()]},
    {'runtimeEndpoints':[endpoint('PROD')]},
    {'runtimeEndpoints':[endpoint()],'nextToken':''},
])
def test_rejects_incomplete_or_ambiguous_endpoint_lists(page):
    api=client();api.list_agent_runtime_endpoints.return_value=page
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)
    api.get_agent_runtime.assert_not_called()


def test_allows_optional_target_version_when_absent():
    api=client();row=endpoint();del row['targetVersion']
    api.list_agent_runtime_endpoints.return_value={'runtimeEndpoints':[row]}
    assert check(api,iam(),RUNTIME,GATEWAY) is True


def test_pagination_limit_does_not_accept_unbounded_empty_pages():
    api=client()
    pages=[{'runtimeEndpoints':[endpoint()],'nextToken':'1'}]
    pages.extend({'runtimeEndpoints':[],'nextToken':str(i)} for i in range(2,12))
    api.list_agent_runtime_endpoints.side_effect=pages
    with pytest.raises(ValueError): check(api,iam(),RUNTIME,GATEWAY)
    assert api.list_agent_runtime_endpoints.call_count==10


def test_cli_reports_only_scoped_result_and_uses_sdk_credentials(monkeypatch,capsys):
    clients={'bedrock-agentcore-control':client(),'iam':iam()};factory=Mock(side_effect=lambda name,region_name: clients[name])
    monkeypatch.setattr(check_coa_gateway.boto3,'client',factory)
    monkeypatch.setattr('sys.argv',['check','--region','us-east-1','--runtime-arn',RUNTIME,'--gateway-arn',GATEWAY])
    check_coa_gateway.main()
    assert [call.args for call in factory.call_args_list]==[('bedrock-agentcore-control',),('iam',)]
    assert {call.kwargs['region_name'] for call in factory.call_args_list}=={'us-east-1'}
    assert capsys.readouterr().out=='Gateway-only runtime configuration observed. This does not establish private-data safety.\n'


def test_cli_returns_nonzero_and_sanitizes_sdk_errors(monkeypatch,capsys):
    factory=Mock(side_effect=RuntimeError('sensitive detail'))
    monkeypatch.setattr(check_coa_gateway.boto3,'client',factory)
    monkeypatch.setattr('sys.argv',['check','--region','us-east-1','--runtime-arn',RUNTIME,'--gateway-arn',GATEWAY])
    with pytest.raises(SystemExit) as error: check_coa_gateway.main()
    assert error.value.code==1
    assert capsys.readouterr().err=='Unable to verify gateway-only runtime configuration.\n'
