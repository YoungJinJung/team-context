"""Exercise private-source gate mutations against a patched, disposable COA checkout."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path('packages/context-manager/src/coa_serve')
GATE = SRC / 'private_sources.py'
MUTATIONS = {
    'gate_skipped': (SRC / 'tier3/vector_retriever.py',
        '        if private_sources.enabled():\n            hits = await private_sources.filter_hits(hits)\n', ''),
    'no_requester_fails_open': (GATE, '    if requester is None:\n        return []\n', '    if requester is None:\n        return hits\n'),
    'error_fails_open': (GATE, '        logger.warning("team_context_private_gate_failed")\n        return []\n',
        '        logger.warning("team_context_private_gate_failed")\n        return hits\n'),
    'doc_source_unchecked': (GATE, ' or metadata.get("doc_source_id") != doc_source_id:', ':'),
    'key_not_anchored': (GATE, '_KEY.fullmatch(key)', '_KEY.search(key)'),
    'digest_ignored': (GATE, '        return hmac.compare_digest(content_digest(record), digest)\n', '        return True\n'),
    'repository_unchecked': (GATE, 'if repo.get("id") != scope_id or not isinstance(name, str)', 'if not isinstance(name, str)'),
    'pull_base_unchecked': (GATE, '        or base_repo["id"] != scope_id\n', ''),
    'project_unchecked': (GATE, '        project.get("id") != scope_id\n        or not isinstance(name, str)', '        not isinstance(name, str)'),
    'merge_request_project_unchecked': (GATE, '        or item["project_id"] != scope_id\n', ''),
    'expiry_unchecked': (GATE, '    if type(expiry) is not int or not now < expiry <= now + 86400:\n', '    if False:\n'),
    'renewal_never_requested': (GATE, '        _renew(secrets, secret_id)\n', '        pass\n'),
    'renewal_names_another_secret': (GATE, '        secrets.rotate_secret(SecretId=secret_id)\n', '        secrets.rotate_secret(SecretId=secret_id + "x")\n'),
    'renewal_always_requested': (GATE, '    if type(expiry) is int and now - _RENEW_AFTER_EXPIRY_S', '    if True or type(expiry) is int and now - _RENEW_AFTER_EXPIRY_S'),
    'renewal_window_open_ended': (GATE, ' < expiry < now + _RENEW_WITHIN_S:', ' < expiry:'),
    'renewal_retries_dead_credentials': (GATE, 'now - _RENEW_AFTER_EXPIRY_S < expiry', 'True'),
    'renewal_failure_propagates': (GATE, '    except Exception:\n        # Usually a rotation already in progress.', '    except ZeroDivisionError:\n        # Usually a rotation already in progress.'),
    'credential_owner_unchecked': (GATE, '        or data.get("issuer") != issuer\n', ''),
    'start_up_unchecked': (GATE, '    if enabled():\n        _settings()\n', '    pass\n'),
    'requester_not_cleared': (SRC / 'identity.py', '    private_sources.bind_requester()\n    if not context:', '    if not context:'),
    'issuer_dropped': (SRC / 'auth.py', 'issuer=issuer if isinstance(issuer, str) else "",', 'issuer="",'),
    'provenance_not_projected': (SRC / 'clients/opensearch.py', '    "metadata.source.metadata.doc_source_id",\n', ''),
    'structured_tiers_kept': (SRC / 'orchestrator.py', 'gating = TierGating(skip_tier1=True, skip_tier2=True)', 'gating = TierGating()'),
    'agentic_kept': (SRC / 'orchestrator.py', 'None if private_sources.enabled() else agentic_retriever', 'agentic_retriever'),
    'graph_kept': (SRC / 'tier3/knowledge_retriever.py',
        '            graph_traverser = None\n            lexical_retriever = None\n', '            lexical_retriever = None\n'),
    'lexical_kept': (SRC / 'tier3/knowledge_retriever.py',
        '            graph_traverser = None\n            lexical_retriever = None\n', '            graph_traverser = None\n'),
    'unprovable_actions_allowed': (SRC / 'main.py', 'if action in ("translate", "graphTraverse") and private_sources.enabled():', 'if False:'),
    'recent_messages_kept': (SRC / 'main.py', '            recent["messages"] = []\n', '            pass\n'),
    'history_messages_kept': (SRC / 'main.py', '            history["messages"] = []\n', '            pass\n'),
}
CM_DEPS = ['pytest-asyncio>=0.23,<2', 'regex==2026.5.9', 'bedrock-agentcore==1.18.1', 'httpx>=0.27,<1',
           'opensearch-py>=2.8,<4', 'requests-aws4auth>=1.3,<2', 'sqlglot>=25,<30', 'cedarpy>=4.8,<5',
           'python-ulid>=3,<4', 'rdflib>=7,<8', 'sqlalchemy[asyncio]>=2,<3', 'asyncpg>=0.30,<1', 'aiomysql>=0.2,<1',
           'python-tds>=1.15,<2', 'strands-agents>=1.48,<2', 'retryhttp>=1.4,<2']


def run(checkout):
    source = Path(checkout).resolve()
    project = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory(prefix='coa-private-source-mutation-') as temp:
        root = Path(temp) / 'coa'
        subprocess.run(['git', 'clone', '--shared', '--quiet', str(source), str(root)], check=True)
        patch = subprocess.run(['git', 'diff', '--binary', 'HEAD'], cwd=source, capture_output=True, check=True).stdout
        subprocess.run(['git', 'apply', '-'], cwd=root, input=patch, check=True)
        # Patches add new files, which `git diff HEAD` leaves out.
        untracked = subprocess.run(['git', 'ls-files', '--others', '--exclude-standard', '-z'], cwd=source,
                                   capture_output=True, check=True).stdout.split(b'\0')
        for relative in filter(None, untracked):
            target = root / relative.decode()
            if not target.exists() and not (source / relative.decode()).is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((source / relative.decode()).read_bytes())
        command = ['uv', 'run', '--no-sync', *[a for d in CM_DEPS for a in ('--with', d)], 'pytest', '-q', '-p', 'no:cacheprovider',
                   str(root / 'packages/context-manager/tests/unit/test_team_context_private_sources.py')]
        env = {**os.environ, 'PYTHONPATH': str(root / 'packages/context-manager/src')}
        baseline = subprocess.run(command, cwd=project, env=env, capture_output=True, text=True)
        if baseline.returncode != 0:
            raise RuntimeError('COA private source gate baseline failed:\n' + baseline.stdout + baseline.stderr)
        for name, (relative, old, new) in MUTATIONS.items():
            target = root / relative
            original = target.read_text()
            if original.count(old) != 1:
                raise RuntimeError(f'Cannot apply mutation {name}')
            target.write_text(original.replace(old, new))
            result = subprocess.run(command, cwd=project, env=env, capture_output=True, text=True)
            output = re.sub(r'\x1b\[[0-9;]*m', '', result.stdout + result.stderr)
            if result.returncode != 1 or not re.search(r'(?m)^\d+ failed(?:,|\s)', output):
                raise RuntimeError(f'Mutation {name} was not caught by a test assertion:\n{output}')
            print(f'Caught {name}', flush=True)
            target.write_text(original)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tests/coa_private_source_gate_mutations.py PATCHED_COA_CHECKOUT')
    run(sys.argv[1])
