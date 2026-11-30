"""Exercise Team Context Cognito scope mutations against a patched, disposable COA checkout."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

IDP = Path('infra/lib/stacks/foundation/idp-authentication-stack.ts')
WEB = Path('infra/lib/stacks/foundation/web-stack.ts')
ACCESS = Path('infra/lib/stacks/services/team-context-access-token.ts')
MUTATIONS = {
    'web_client_without_scope': (IDP, '          teamContextScope,\n        ],\n        callbackUrls,', '        ],\n        callbackUrls,'),
    'mcp_client_without_scope': (IDP, '          teamContextScope,\n        ],\n        callbackUrls: ["http://localhost',
        '        ],\n        callbackUrls: ["http://localhost'),
    'identifier_not_resource_url': (IDP, 'identifier: accessToken.resourceUrl,', 'identifier: "team-context",'),
    'scope_outside_resource_server': (IDP, 'accessToken.scope.startsWith(scopePrefix) ? accessToken.scope.slice(scopePrefix.length) : ""',
        'accessToken.scope.split("/").pop() ?? ""'),
    'id_token_only_trigger': (IDP, 'cognito.LambdaVersion.V2_0,', 'cognito.LambdaVersion.V1_0,'),
    'long_web_access_token': (IDP, 'accessTokenValidity: cdk.Duration.minutes(15),', 'accessTokenValidity: cdk.Duration.hours(1),'),
    'unverified_email': (ACCESS, 'attributes.email_verified === "true" && ', ''),
    'email_in_id_token_only': (ACCESS, 'accessTokenGeneration', 'idTokenGeneration'),
    'web_update_drops_scope': (WEB, ', delegatedAccessToken(this.node).scope]', ']'),
    'web_update_resets_lifetime': (WEB, '            AccessTokenValidity: 15,\n', ''),
    'classic_hosted_ui': (IDP, '      managedLoginVersion: cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,\n', ''),
    'mcp_client_without_branding': (IDP, ', ["McpLoginBranding", this.mcpClient]', ''),
}


def run(checkout):
    source = Path(checkout).resolve()
    with tempfile.TemporaryDirectory(prefix='coa-cognito-scope-mutation-') as temp:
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
        command = [str(source / 'infra/node_modules/.bin/jest'), 'test/foundation/auth-stack.test.ts',
                   'test/foundation/web-stack.test.ts', '--runInBand', '--coverage=false']
        env = os.environ.copy()
        # The tests check CloudFormation properties; Lambda asset bundling cannot run in the temp clone.
        env['CDK_CONTEXT_JSON'] = '{"aws:cdk:bundling-stacks": []}'
        baseline = subprocess.run(command, cwd=root / 'infra', env=env, capture_output=True, text=True)
        if baseline.returncode != 0:
            raise RuntimeError('COA Cognito scope baseline failed:\n' + baseline.stdout + baseline.stderr)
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
        raise SystemExit('Usage: python tests/coa_cognito_scope_mutations.py PATCHED_COA_CHECKOUT')
    run(sys.argv[1])
