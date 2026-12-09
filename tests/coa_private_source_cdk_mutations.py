"""Exercise private-source CDK mutations against a patched, disposable COA checkout."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SERVE = Path('infra/lib/stacks/services/serve-stack.ts')
MODE = Path('infra/lib/stacks/services/team-context-private-sources.ts')
MUTATIONS = {
    'environment_dropped': (SERVE, '          ...privateSources.environment,\n', ''),
    'grant_dropped': (SERVE, '      privateSources.grant(runtime);\n', ''),
    'invalid_flag_accepted': (MODE, 'if (![undefined, false, "false", true, "true"].includes(flag)) {', 'if (false) {'),
    'string_flag_ignored': (MODE, 'if (flag !== true && flag !== "true") {', 'if (flag !== true) {'),
    'doc_source_unchecked': (MODE, 'typeof docSourceId !== "string" || !DOC_SOURCE_ID.test(docSourceId)', 'typeof docSourceId !== "string"'),
    'prefix_without_slash': (MODE, r'(\/[A-Za-z0-9_+=.@-]+)*\/$/;', r'(\/[A-Za-z0-9_+=.@-]+)*\/?$/;'),
    'prefix_overlaps_coa_secrets': (MODE, '    credentialPrefix.startsWith(`${resourcePrefix}-`)\n', '    false\n'),
    'key_any_account': (MODE, ' || key[3] !== account', ''),
    'key_any_region': (MODE, ' || key[2] !== region', ''),
    'secret_grant_wide': (MODE, 'secret:${credentialPrefix}*`', 'secret:*`'),
    'key_grant_wide': (MODE, 'resources: [kmsKeyArn],', 'resources: ["*"],'),
    'key_outside_secrets_manager': (MODE,
        '        conditions: { StringEquals: { "kms:ViaService": `secretsmanager.${region}.amazonaws.com` } },\n', ''),
    'lockdown_dropped': (SERVE, '      privateSources.lockDown(runtime, agentCoreSg, props.vpc, aossProxyFn);\n', ''),
    'neptune_allowed': (MODE, '  "neptune-db:*",\n', ''),
    'objects_allowed': (MODE, '  "s3:*",\n', ''),
    'direct_aoss_allowed': (MODE, '  "aoss:*",\n', ''),
    'data_deny_becomes_allow': (MODE, '        sid: "DenyTeamContextUngatedData",\n        effect: iam.Effect.DENY,',
                                '        sid: "DenyTeamContextUngatedData",\n        effect: iam.Effect.ALLOW,'),
    'any_function_invocable': (MODE, 'notResources: [vectorProxy.functionArn, `${vectorProxy.functionArn}:*`],',
                               'notResources: ["*"],'),
    'proxy_denied': (MODE, 'notResources: [vectorProxy.functionArn, `${vectorProxy.functionArn}:*`],',
                     'resources: ["*"],'),
    'egress_kept': (MODE, '      (securityGroup.node.defaultChild as ec2.CfnSecurityGroup).addPropertyOverride(',
                    '      void (securityGroup.node.defaultChild as ec2.CfnSecurityGroup).addMetadata('),
    'vkg_port_open': (MODE, '        https("0.0.0.0/0", "HTTPS to external services via NAT"),\n',
                      '        https("0.0.0.0/0", "HTTPS to external services via NAT"),\n'
                      '        { CidrIp: vpc.vpcCidrBlock, IpProtocol: "tcp", FromPort: 8080, ToPort: 8080 },\n'),
}


def run(checkout):
    source = Path(checkout).resolve()
    with tempfile.TemporaryDirectory(prefix='coa-private-source-cdk-mutation-') as temp:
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
        for relative in ('.', 'infra', 'libs/ts-shared'):
            modules = source / relative / 'node_modules'
            if modules.exists() and not (root / relative / 'node_modules').exists():
                (root / relative / 'node_modules').symlink_to(modules, target_is_directory=True)
        command = [str(source / 'infra/node_modules/.bin/jest'), 'test/services/serve-stack.test.ts',
                   '--runInBand', '--coverage=false']
        env = {**os.environ, 'CDK_CONTEXT_JSON': '{"aws:cdk:bundling-stacks": []}'}
        baseline = subprocess.run(command, cwd=root / 'infra', env=env, capture_output=True, text=True)
        if baseline.returncode != 0:
            raise RuntimeError('COA private source CDK baseline failed:\n' + baseline.stdout + baseline.stderr)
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
        raise SystemExit('Usage: python tests/coa_private_source_cdk_mutations.py PATCHED_COA_CHECKOUT')
    run(sys.argv[1])
