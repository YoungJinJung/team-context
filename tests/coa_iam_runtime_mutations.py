"""Exercise IAM runtime authorization mutations against a patched, disposable COA checkout."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

AUTH = Path('packages/context-manager/src/coa_serve/auth.py')
MAIN = Path('packages/context-manager/src/coa_serve/main.py')
SERVE = Path('infra/lib/stacks/services/serve-stack.ts')
GATEWAY = Path('infra/lib/stacks/services/team-context-gateway-stack.ts')
MCP = Path('packages/mcp-server/src/coa_mcp/clients/context_manager.py')
WEB = Path('packages/web-app/src/utils/invoke-agentcore.ts')
STREAM = Path('packages/web-app/src/api-hooks/use-playground-stream.ts')
MUTATIONS = {
    'cm_reads_authorization': (AUTH, 'wanted = TOKEN_HEADER.lower()', 'wanted = "authorization"'),
    'cm_accepts_repeated_header': (AUTH, 'if len(values) != 1 or', 'if not values or'),
    'cm_any_audience': (AUTH, 'client_id=audience,', 'client_id=None,'),
    'cm_accepts_id_token': (AUTH, 'claims.get("token_use") != "access"\n            or ', ''),
    'cm_any_client': (AUTH, '            or claims.get("client_id") not in rule.clients\n', ''),
    'cm_any_scope': (AUTH, '            or rule.scope not in scopes.split()\n', ''),
    'cm_accepts_m2m': (AUTH, '            or not isinstance(claims.get("username"), str)\n            or not claims["username"]\n', ''),
    'cm_audit_dropped': (MAIN, '    logger.info("invoke_requester",', '    dict(event="invoke_requester",'),
    'cm_audit_payload_user': (MAIN, 'user_id=_jwt_user_id, action=', 'user_id=(payload.get("profile") or {}).get("userId"), action='),
    'cm_unconfigured_passes': (AUTH, 'if not (issuer and audience and scope and clients):', 'if not issuer:'),
    'runtime_jwt_passthrough': (SERVE, 'credentialProviderType: "GATEWAY_IAM_ROLE"', 'credentialProviderType: "JWT_PASSTHROUGH"'),
    'runtime_allows_authorization': (SERVE, 'allowlistedHeaders: [TEAM_CONTEXT_TOKEN_HEADER],', 'allowlistedHeaders: ["Authorization"],'),
    'runtime_no_deny': (SERVE, '            { Sid: "DenyOtherPrincipals", Effect: "Deny", Principal: { AWS: "*" },\n'
        '              Action: invokeActions, Resource: runtime.agentRuntimeArn,\n'
        '              Condition: { ArnNotEquals: { "aws:PrincipalArn": gatewayRoleArn } } },\n', ''),
    'runtime_deny_skips_gateway_only': (SERVE, 'ArnNotEquals: { "aws:PrincipalArn": gatewayRoleArn }', 'ArnNotLike: { "aws:PrincipalArn": "arn:*" }'),
    'runtime_allows_anyone': (SERVE, 'Principal: { AWS: gatewayRoleArn },', 'Principal: { AWS: "*" },'),
    'runtime_wrong_token_audience': (SERVE, 'TEAM_CONTEXT_AUDIENCE: accessToken.resourceUrl,', 'TEAM_CONTEXT_AUDIENCE: clientId,'),
    'gateway_role_any_runtime': (SERVE, 'resources: [runtime.agentRuntimeArn, `${runtime.agentRuntimeArn}/runtime-endpoint/DEFAULT`],', 'resources: ["*"],'),
    'gateway_role_trusts_any_gateway': (GATEWAY, ':gateway/${gatewayName}-*`', ':gateway/*`'),
    'mcp_drops_user_token': (MCP, '            TEAM_CONTEXT_TOKEN_HEADER: bearer_token,\n', ''),
    'web_drops_user_token': (WEB, '          [TEAM_CONTEXT_TOKEN_HEADER]: token,\n', ''),
    'stream_drops_user_token': (STREAM, '            [TEAM_CONTEXT_TOKEN_HEADER]: token,\n', ''),
}
CM_DEPS = ['pytest-asyncio>=0.23,<2', 'regex==2026.5.9', 'bedrock-agentcore==1.18.1', 'httpx>=0.27,<1',
           'opensearch-py>=2.8,<4', 'requests-aws4auth>=1.3,<2', 'sqlglot>=25,<30', 'cedarpy>=4.8,<5',
           'python-ulid>=3,<4', 'rdflib>=7,<8', 'sqlalchemy[asyncio]>=2,<3', 'asyncpg>=0.30,<1', 'aiomysql>=0.2,<1',
           'python-tds>=1.15,<2', 'strands-agents>=1.48,<2', 'retryhttp>=1.4,<2']
MCP_DEPS = ['mcp>=1.30,<2', 'pytest-asyncio>=0.23,<2', 'httpx>=0.27,<1', 'httpx-sse>=0.4,<1']


def run(checkout):
    source = Path(checkout).resolve()
    project = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory(prefix='coa-iam-runtime-mutation-') as temp:
        root = Path(temp) / 'coa'
        subprocess.run(['git', 'clone', '--shared', '--quiet', str(source), str(root)], check=True)
        patch = subprocess.run(['git', 'diff', '--binary', 'HEAD'], cwd=source, capture_output=True, check=True).stdout
        subprocess.run(['git', 'apply', '-'], cwd=root, input=patch, check=True)
        # Patches add new files, which `git diff HEAD` leaves out.
        untracked = subprocess.run(['git', 'ls-files', '--others', '--exclude-standard', '-z'], cwd=source,
                                   capture_output=True, check=True).stdout.split(b'\0')
        for relative in filter(None, untracked):
            target = root / relative.decode()
            # Locally linked node_modules show up as untracked symlinks; they are linked below.
            if not target.exists() and not (source / relative.decode()).is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((source / relative.decode()).read_bytes())
        for relative in ('.', 'infra', 'libs/ts-shared', 'packages/web-app'):
            modules = source / relative / 'node_modules'
            if modules.exists():
                (root / relative / 'node_modules').symlink_to(modules, target_is_directory=True)

        def pytest(src, deps, tests):
            command = ['uv', 'run', '--no-sync', *[a for d in deps for a in ('--with', d)], 'pytest', '-q',
                       *[str(root / t) for t in tests]]
            env = {**os.environ, 'PYTHONPATH': os.pathsep.join(str(root / p) for p in src)}
            return command, project, env, r'(?m)^\d+ failed(?:,|\s)'

        cm_unit = 'packages/context-manager/tests/unit/'
        suites = {
            'cm': pytest(['packages/context-manager/src'], CM_DEPS,
                         [cm_unit + 'test_auth.py', cm_unit + 'test_jwt_subject_gate.py']),
            'mcp': pytest(['packages/mcp-server/src', 'packages/context-manager/src'], MCP_DEPS,
                          ['packages/mcp-server/tests/unit/test_context_manager.py']),
            'infra': ([str(source / 'infra/node_modules/.bin/jest'), 'test/services/serve-stack.test.ts',
                       'test/services/team-context-gateway-stack.test.ts', '--runInBand', '--coverage=false'],
                      root / 'infra', {**os.environ, 'CDK_CONTEXT_JSON': '{"aws:cdk:bundling-stacks": []}'},
                      r'Tests:\s+\d+ failed'),
            'web': ([str(source / 'packages/web-app/node_modules/.bin/vitest'), 'run',
                     'tests/unit/utils/gateway-requests.test.tsx'], root / 'packages/web-app', os.environ.copy(),
                    r'Tests\s+\d+ failed'),
        }
        suite_for = {AUTH: 'cm', MAIN: 'cm', MCP: 'mcp', SERVE: 'infra', GATEWAY: 'infra', WEB: 'web', STREAM: 'web'}
        for name, (command, cwd, env, _) in suites.items():
            baseline = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
            if baseline.returncode != 0:
                raise RuntimeError(f'COA IAM runtime {name} baseline failed:\n' + baseline.stdout + baseline.stderr)
        for name, (relative, old, new) in MUTATIONS.items():
            target = root / relative
            original = target.read_text()
            if original.count(old) != 1:
                raise RuntimeError(f'Cannot apply mutation {name}')
            target.write_text(original.replace(old, new))
            command, cwd, env, failed = suites[suite_for[relative]]
            result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
            output = re.sub(r'\x1b\[[0-9;]*m', '', result.stdout + result.stderr)
            if result.returncode != 1 or not re.search(failed, output):
                raise RuntimeError(f'Mutation {name} was not caught by a test assertion:\n{output}')
            print(f'Caught {name}', flush=True)
            target.write_text(original)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tests/coa_iam_runtime_mutations.py PATCHED_COA_CHECKOUT')
    run(sys.argv[1])
