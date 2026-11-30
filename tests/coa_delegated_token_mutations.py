"""Exercise delegated access-token mutations against a patched, disposable COA checkout."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CLAIMS = Path('packages/mcp-server/src/coa_mcp/auth/claims.py')
ACCESS = Path('infra/lib/stacks/services/team-context-access-token.ts')
SERVE = Path('infra/lib/stacks/services/serve-stack.ts')
MCP = Path('infra/lib/stacks/services/mcp-stack.ts')
WEB_STACK = Path('infra/lib/stacks/foundation/web-stack.ts')
CLIENT = Path('packages/web-app/src/utils/invoke-agentcore.ts')
STREAM = Path('packages/web-app/src/api-hooks/use-playground-stream.ts')
OIDC = Path('packages/web-app/src/auth/OIDCProvider.ts')
RUNTIME = Path('packages/web-app/src/components/RuntimeContext/index.tsx')
PROXY_AUTH = Path('packages/mcp-proxy/src/auth.ts')
PROXY_CONFIG = Path('packages/mcp-proxy/src/config.ts')
MUTATIONS = {
    'mcp_accepts_id_token': (CLAIMS, '        claims.get("token_use") != "access"\n        or claims.get("aud")', '        claims.get("aud")'),
    'mcp_audience_fallback': (CLAIMS, '        or claims.get("aud") != os.environ["JWT_AUDIENCE"]\n', ''),
    'mcp_any_client': (CLAIMS, '        or claims.get("client_id") != os.environ["JWT_CLIENT_ID"]\n', ''),
    'mcp_any_scope': (CLAIMS, '        or os.environ["JWT_SCOPE"] not in scopes.split()\n', ''),
    'mcp_substring_scope': (CLAIMS, 'os.environ["JWT_SCOPE"] not in scopes.split()', 'os.environ["JWT_SCOPE"] not in scopes'),
    'mcp_client_as_audience': (CLAIMS, 'client_id=os.environ["JWT_AUDIENCE"],', 'client_id=os.environ["JWT_CLIENT_ID"],'),
    'authorizer_no_token_use': (ACCESS, '[bedrockagentcore.RuntimeCustomClaim.withStringValue("token_use", "access")]', '[]'),
    'authorizer_no_scope': (ACCESS, '    [scope],\n', '    undefined,\n'),
    'authorizer_no_audience': (ACCESS, '    [resourceUrl],\n', '    undefined,\n'),
    'authorizer_no_clients': (ACCESS, '    clients,\n', '    undefined,\n'),
    'unchecked_resource_url': (ACCESS, ' || !RESOURCE_URL.test(resourceUrl)', ''),
    'unchecked_scope': (ACCESS, ' || !SCOPE.test(scope)', ''),
    'serve_drops_mcp_client': (SERVE, '[clientId, mcpClientId],', '[clientId],'),
    'mcp_runtime_extra_client': (MCP, 'delegatedAccessTokenAuthorizer(this.node, issuerUrl, [mcpClientId])',
        'delegatedAccessTokenAuthorizer(this.node, issuerUrl, [mcpClientId, "web-client"])'),
    'mcp_env_client_audience': (MCP, 'JWT_AUDIENCE: accessToken.resourceUrl,', 'JWT_AUDIENCE: mcpClientId,'),
    'mcp_ssm_wrong_scope': (MCP, 'stringValue: accessToken.scope,', 'stringValue: "openid",'),
    'web_stack_no_resource': (WEB_STACK, 'accessTokenResource: accessToken?.resourceUrl,', 'accessTokenResource: undefined,'),
    'web_client_id_token': (CLIENT, 'provider.getAccessToken()', 'provider.getIdToken()'),
    'web_stream_id_token': (STREAM, 'token = await provider.getAccessToken();', 'token = await provider.getIdToken();'),
    'web_no_resource_param': (OIDC, '      ...(config.resource && { extraQueryParams: { resource: config.resource } }),\n', ''),
    'web_no_scope': (OIDC, '`email openid profile ${config.scope}`', '"email openid profile"'),
    'runtime_drops_resource': (RUNTIME, '          ...(config.accessTokenResource && { resource: config.accessTokenResource }),\n', ''),
    'proxy_refresh_id_token': (PROXY_AUTH, '      return data.access_token;\n    }', '      return data.id_token || data.access_token;\n    }'),
    'proxy_no_resource': (PROXY_AUTH, '    resource: access.resource,\n', ''),
    'proxy_no_scope': (PROXY_AUTH, 'scope: `openid email profile ${access.scope}`,', 'scope: "openid email profile",'),
    'proxy_http_resource': (PROXY_CONFIG, '!resource.startsWith("https://")', '!resource'),
}


def run(checkout):
    source = Path(checkout).resolve()
    project = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory(prefix='coa-delegated-token-mutation-') as temp:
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
        for relative in ('.', 'infra', 'libs/ts-shared', 'packages/web-app', 'packages/mcp-proxy'):
            modules = source / relative / 'node_modules'
            if modules.exists():
                (root / relative / 'node_modules').symlink_to(modules, target_is_directory=True)
        env = os.environ.copy()
        env['PYTHONPATH'] = os.pathsep.join(str(root / p) for p in ('packages/mcp-server/src', 'packages/context-manager/src'))
        unit = root / 'packages/mcp-server/tests/unit'
        runners = {
            'python': (['uv', 'run', '--no-sync', '--with', 'mcp>=1.30,<2', '--with', 'pytest-asyncio', '--with', 'httpx',
                        '--with', 'httpx-sse', 'pytest', '-q', '-p', 'no:cacheprovider', str(unit / 'test_claims.py'),
                        str(unit / 'test_server.py')], project, r'(?m)^\d+ failed(?:,|\s)'),
            'infra': ([str(source / 'infra/node_modules/.bin/jest'), 'test/services/serve-stack.test.ts',
                       'test/services/mcp-stack.test.ts', 'test/foundation/web-stack.test.ts', '--runInBand',
                       '--coverage=false', '--testNamePattern=delegated access|access tokens|gateway routing|McpStack'],
                      root / 'infra', r'Tests:\s+\d+ failed'),
            'web': ([str(source / 'packages/web-app/node_modules/.bin/vitest'), 'run',
                     'tests/unit/utils/gateway-requests.test.tsx', 'tests/unit/auth/oidc-access-token.test.ts',
                     'tests/unit/components/runtime-access-token.test.tsx', 'src/api-hooks/use-sessions.test.ts'],
                    root / 'packages/web-app', r'Tests\s+\d+ failed'),
            'proxy': ([str(source / 'packages/mcp-proxy/node_modules/.bin/vitest'), 'run'],
                      root / 'packages/mcp-proxy', r'Tests\s+\d+ failed'),
        }
        for name, (command, cwd, _) in runners.items():
            baseline = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
            if baseline.returncode != 0:
                raise RuntimeError(f'COA delegated token {name} baseline failed:\n' + baseline.stdout + baseline.stderr)
        for name, (relative, old, new) in MUTATIONS.items():
            target = root / relative
            original = target.read_text()
            if original.count(old) != 1:
                raise RuntimeError(f'Cannot apply mutation {name}')
            target.write_text(original.replace(old, new))
            kind = ('python' if relative == CLAIMS else 'infra' if relative.parts[0] == 'infra'
                    else 'proxy' if relative.parts[1] == 'mcp-proxy' else 'web')
            command, cwd, pattern = runners[kind]
            result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
            output = re.sub(r'\x1b\[[0-9;]*m', '', result.stdout + result.stderr)
            if result.returncode != 1 or not re.search(pattern, output):
                raise RuntimeError(f'Mutation {name} was not caught by a test assertion:\n{output}')
            print(f'Caught {name}', flush=True)
            target.write_text(original)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tests/coa_delegated_token_mutations.py PATCHED_COA_CHECKOUT')
    run(sys.argv[1])
