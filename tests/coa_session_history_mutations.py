"""Exercise session, history and MCP proxy token mutations against a patched, disposable COA checkout."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

MAIN = Path('packages/context-manager/src/coa_serve/main.py')
PROXY = Path('packages/mcp-proxy/src/index.ts')
MUTATIONS = {
    'adopts_unowned_session': (MAIN, '                logger.warning("session_not_owned", session_id=session_id)\n                session_id = None\n',
        '                logger.warning("session_not_owned", session_id=session_id)\n'),
    'keeps_id_after_failed_check': (MAIN, '        if not owned:\n            session_id = None\n', '        pass\n'),
    'skips_ownership_check': (MAIN, '        if session_id and _session_metadata:\n            owned =', '        if False:\n            owned ='),
    'replays_history': (MAIN, '    return sid, None\n', '    return sid, _history\n'),
    'token_on_command_line': (PROXY, '    "--transport", "streamablehttp",\n    runtimeUrl,',
        '    "--transport", "streamablehttp",\n    "--headers", "Authorization", `Bearer ${process.env.API_ACCESS_TOKEN}`,\n    runtimeUrl,'),
    'token_not_in_env': (PROXY, 'return { ...env, API_ACCESS_TOKEN: token };', 'return { ...env };'),
}
CM_DEPS = ['pytest-asyncio>=0.23,<2', 'regex==2026.5.9', 'bedrock-agentcore==1.18.1', 'httpx>=0.27,<1',
           'opensearch-py>=2.8,<4', 'requests-aws4auth>=1.3,<2', 'sqlglot>=25,<30', 'cedarpy>=4.8,<5',
           'python-ulid>=3,<4', 'rdflib>=7,<8', 'sqlalchemy[asyncio]>=2,<3', 'asyncpg>=0.30,<1', 'aiomysql>=0.2,<1',
           'python-tds>=1.15,<2', 'strands-agents>=1.48,<2', 'retryhttp>=1.4,<2']


def run(checkout):
    source = Path(checkout).resolve()
    project = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory(prefix='coa-session-history-mutation-') as temp:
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
        for relative in ('.', 'packages/mcp-proxy'):
            modules = source / relative / 'node_modules'
            if modules.exists():
                (root / relative / 'node_modules').symlink_to(modules, target_is_directory=True)
        unit = root / 'packages/context-manager/tests/unit'
        suites = {
            MAIN: (['uv', 'run', '--no-sync', *[a for d in CM_DEPS for a in ('--with', d)], 'pytest', '-q',
                    str(unit / 'test_team_context_sessions.py')], project,
                   {**os.environ, 'PYTHONPATH': str(root / 'packages/context-manager/src')}, r'(?m)^\d+ failed(?:,|\s)'),
            PROXY: ([str(source / 'packages/mcp-proxy/node_modules/.bin/vitest'), 'run', '--coverage'],
                    root / 'packages/mcp-proxy', os.environ.copy(), r'Tests\s+\d+ failed'),
        }
        for command, cwd, env, _ in suites.values():
            baseline = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
            if baseline.returncode != 0:
                raise RuntimeError('COA session history baseline failed:\n' + baseline.stdout + baseline.stderr)
        for name, (relative, old, new) in MUTATIONS.items():
            target = root / relative
            original = target.read_text()
            if original.count(old) != 1:
                raise RuntimeError(f'Cannot apply mutation {name}')
            target.write_text(original.replace(old, new))
            command, cwd, env, failed = suites[relative]
            result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
            output = re.sub(r'\x1b\[[0-9;]*m', '', result.stdout + result.stderr)
            if result.returncode != 1 or not re.search(failed, output):
                raise RuntimeError(f'Mutation {name} was not caught by a test assertion:\n{output}')
            print(f'Caught {name}', flush=True)
            target.write_text(original)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tests/coa_session_history_mutations.py PATCHED_COA_CHECKOUT')
    run(sys.argv[1])
