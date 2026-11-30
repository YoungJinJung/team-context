"""Exercise Team Context gateway mutations against a patched, disposable COA checkout."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

GATEWAY = Path('infra/lib/stacks/services/team-context-gateway-stack.ts')
SERVE = Path('infra/lib/stacks/services/serve-stack.ts')
APP = Path('infra/bin/app.ts')
MUTATIONS = {
    'gateway_any_audience': (GATEWAY, 'allowedAudience: [accessToken.resourceUrl],', 'allowedAudience: [parameter("userpool-client-id")],'),
    'gateway_any_client': (GATEWAY, '          allowedClients: [parameter("userpool-client-id"), parameter("mcp-client-id")],\n', ''),
    'gateway_any_scope': (GATEWAY, '          allowedScopes: [accessToken.scope],\n', ''),
    'gateway_accepts_id_token': (GATEWAY, 'matchValueString: "access"', 'matchValueString: "id"'),
    'gateway_mcp_protocol': (GATEWAY, '      authorizerType: "CUSTOM_JWT",\n', '      authorizerType: "CUSTOM_JWT",\n      protocolType: "MCP",\n'),
    'gateway_role_can_invoke': (GATEWAY, '    const gateway = new bedrockagentcore.CfnGateway(',
        '    role.addToPolicy(new iam.PolicyStatement({ actions: ["bedrock-agentcore:InvokeAgentRuntime"], resources: ["*"] }));\n'
        '    const gateway = new bedrockagentcore.CfnGateway('),
    'gateway_role_any_account': (GATEWAY, '          StringEquals: { "aws:SourceAccount": this.account },\n', ''),
    'target_iam_credentials': (SERVE, 'credentialProviderType: "JWT_PASSTHROUGH"', 'credentialProviderType: "GATEWAY_IAM_ROLE"'),
    'target_other_gateway': (SERVE, 'gatewayIdentifier: gatewayMatch[4],', 'gatewayIdentifier: "other-0123456789",'),
    'target_unchecked_name': (SERVE, ' || !/^(?:[0-9a-zA-Z]-?){1,100}$/.test(gatewayTarget)', ''),
    'app_services_without_gateway': (APP, '    app.synth();\n    return;\n  }\n  const guardrail', '  }\n  const guardrail'),
    'app_gateway_before_auth': (APP, '  teamContextGateway.addDependency(auth);', '  // no dependency on auth'),
    'app_serve_destroyed_after_gateway': (APP, '  serve.addDependency(teamContextGateway);\n', ''),
}


def run(checkout):
    source = Path(checkout).resolve()
    with tempfile.TemporaryDirectory(prefix='coa-team-context-gateway-mutation-') as temp:
        root = Path(temp) / 'coa'
        subprocess.run(['git', 'clone', '--shared', '--quiet', str(source), str(root)], check=True)
        patch = subprocess.run(['git', 'diff', '--binary', 'HEAD'], cwd=source, capture_output=True, check=True).stdout
        subprocess.run(['git', 'apply', '-'], cwd=root, input=patch, check=True)
        untracked = subprocess.run(['git', 'ls-files', '--others', '--exclude-standard', '-z'], cwd=source,
                                   capture_output=True, check=True).stdout.split(b'\0')
        for relative in filter(None, untracked):
            target = root / relative.decode()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((source / relative.decode()).read_bytes())
        for relative in ('.', 'infra', 'libs/ts-shared'):
            modules = source / relative / 'node_modules'
            if modules.exists():
                (root / relative / 'node_modules').symlink_to(modules, target_is_directory=True)
        command = [str(source / 'infra/node_modules/.bin/jest'), 'test/services/team-context-gateway-stack.test.ts',
                   'test/services/serve-stack.test.ts', 'test/team-context-gateway-app.test.ts', '--runInBand', '--coverage=false']
        env = os.environ.copy()
        # The tests check CloudFormation properties; Lambda asset bundling cannot run in the temp clone.
        env['CDK_CONTEXT_JSON'] = '{"aws:cdk:bundling-stacks": []}'
        baseline = subprocess.run(command, cwd=root / 'infra', env=env, capture_output=True, text=True)
        if baseline.returncode != 0:
            raise RuntimeError('COA Team Context gateway baseline failed:\n' + baseline.stdout + baseline.stderr)
        for name, (relative, old, new) in MUTATIONS.items():
            target = root / relative
            original = target.read_text()
            if original.count(old) != 1:
                raise RuntimeError(f'Cannot apply mutation {name}')
            target.write_text(original.replace(old, new))
            result = subprocess.run(command, cwd=root / 'infra', env=env, capture_output=True, text=True)
            output = re.sub(r'\x1b\[[0-9;]*m', '', result.stdout + result.stderr)
            if result.returncode != 1 or not re.search(r'Tests:\s+\d+ failed', output):
                raise RuntimeError(f'Mutation {name} was not caught by a test assertion:\n{output}')
            print(f'Caught {name}', flush=True)
            target.write_text(original)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tests/coa_team_context_gateway_mutations.py PATCHED_COA_CHECKOUT')
    run(sys.argv[1])
