# Team Context

Connect the documents, code changes, tickets, and conversations your team uses every day. Team Context is an open-source prototype for collecting these sources and making their relationships and evidence easier to find.

> **Early local prototype.** The project is not production-ready. It does not deploy AWS infrastructure, enforce production tenant isolation, or integrate with Context Ontology Accelerator (COA) yet. Do not expose the local server to the internet or store real organizational tokens or sensitive data in AWS Emulator.

![Proposed low-cost AWS MVP architecture](docs/assets/architecture-mvp.png)

The diagram is a **proposed AWS architecture**, not the current deployment. See the [shareable architecture page](https://youngjinjung.github.io/team-context/) for the low-cost MVP and the COA-based option, or read the [architecture and cost notes](docs/architecture.md).

## COA and private data

[AWS Context Ontology Accelerator](https://github.com/aws/context-ontology-accelerator) has its own MCP server and OIDC/Cognito and Cedar authorization. Team Context's local MCP is a separate public-search prototype; this repository does not yet connect to COA. COA namespace permissions alone do not establish that a requester can access each original GitHub, GitLab, Jira, Confluence, or Teams item. Identity-to-connector binding, source permission checks, derived-data provenance, and deletion and revocation propagation remain open in [issue #68](https://github.com/YoungJinJung/team-context/issues/68). Do not use the prototype to serve company private data. Optional COA v0.3.11 identity-verification and account-linking components exist for Python 3.12+, but are not exposed through HTTP or connected to the MCP server. Account-link completion rechecks the COA caller and rejects an expired provider token immediately before storing a credential. Token expiry is measured conservatively from the start of the provider exchange. Offline JWT validation does not establish token revocation, and disconnect can race with an in-progress link. Disconnecting a stored binding does not revoke the provider grant or delete collected data.

The optional [runtime gateway check](docs/development.md#coa-런타임의-gateway-제한-확인) inspects an existing AgentCore Runtime's current configuration. It does not change access controls or verify that private retrieval is safe.

An experimental [COA runtime gateway restriction patch](docs/coa-runtime-lockdown.md) is available for the pinned upstream release. It is not deployed, and a gateway with source authorization and other access controls are still required before private data can be used.

## What works today

| Source | Available in the local prototype | Not available yet |
| --- | --- | --- |
| GitHub.com | Collect and search public pull requests. Use a GitHub App to collect private PRs and source files and recheck the requester’s access and original content when searching. | Automatically synchronize deletions and permission changes. |
| GitLab.com | Collect and search public merge requests. Use OAuth to collect private merge requests and source files and recheck the requester's access and the original content when searching. | Automatically synchronize deletions and permission changes. |
| Linear | Connect with OAuth, preview teams and issues, and collect a selected team's issues privately. Search rechecks the requester's team access and each matching issue. | Automatically synchronize deletions and permission changes. |
| Microsoft Teams | Connect with Microsoft Entra OAuth and preview teams and channels (up to 10 pages per request). With message access enabled, preview a standard channel's messages and thread replies, collect its messages and thread replies privately, and search them with the channel and each message rechecked. | Collect private or shared channels and chats; automatically synchronize deletions and permission changes. |
| Jira and Confluence | Connect with Atlassian OAuth and preview accessible sites and granted product scopes. Collect a Jira project's issues or a Confluence space's pages privately and search them with the project or space and each item rechecked. | Synchronize changes automatically; collect personal spaces, comments and attachments. |
| GitHub Enterprise and self-hosted GitLab | Point the private GitHub or GitLab connection at one [administrator-configured host](#github-enterprise-and-self-hosted-gitlab). | Verify against a real server; support several hosts at once. |

Public search rechecks each matching original anonymously before returning it. It reads up to 100 records of one repository or project per API call, because GitHub allows only 60 anonymous calls an hour. When a source's rate limit is reached, search, cleanup and collection report it instead of returning partial results. Private GitHub, GitLab, Linear, Jira, Confluence and Teams search check the repository, project, team, space or channel and each matching PR, MR, file, issue, page or message with the current user's token. These checks can add latency and API calls; they cannot prevent a source from changing immediately after verification. Stored private snapshots are not automatically deleted when access is revoked. This local approach is not a production authorization boundary.

Each public collector reads up to 100 pages and fails if the final page is full. Collecting a source again replaces its records: after the new records are written, stored records that no longer appear in the source's listing are deleted, and only then is the source count updated. If a run is interrupted, the previous count stays and the next run finishes the cleanup; search still rechecks every record against the source before returning it. Explicit cleanup checks for 404/410 responses before deleting inaccessible local public records across all sources without collecting again. If it stops on an error, records already deleted stay deleted and the next run checks the rest. Source counts reflect the last completed collection, not live counts.

## Quick start

You need Docker, Python 3.11 or later, and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --no-install-project
mkdir -p .aws-emulator
TEAM_CONTEXT_UID=$(id -u) TEAM_CONTEXT_GID=$(id -g) docker compose up -d --wait
uv run --no-sync python init_local.py
uv run --no-sync python app.py
```

Open **http://127.0.0.1:8765**. Enter a GitHub repository as `owner/repository` or a GitLab project as `group/project`. Anonymous source API rate limits apply.

AWS Emulator listens on `127.0.0.1:9297` and provides local S3, DynamoDB, Secrets Manager, and KMS APIs. The app connects using the emulator’s generated credentials and certificate in `.aws-emulator/9297`. The emulator does not create real AWS resources. Neptune and OpenSearch are not used by this local prototype. `init_local.py` creates the required resources without clearing data in the running emulator.

To stop the emulator, run `docker compose down`. AWS Emulator stores resources in memory: stopping or restarting it deletes all collected data, sessions, and credentials. Existing LocalStack data is not migrated or deleted. Reinitialize the emulator after every restart. AWS Emulator is not a security testing boundary; validate security separately against real isolated services.

## Use Team Context from an MCP client

The local MCP server exposes the read-only `search_context` tool. It searches only collected public PRs and MRs, rechecks the original source, and returns titles, snippets, timestamps, and source URLs. Private records, tickets, documents, and chat messages are not available through MCP yet. Treat retrieved source text as untrusted content.

Start AWS Emulator and collect public sources using the web UI as described above. Install the optional MCP dependency once:

```sh
uv sync --no-install-project --extra mcp
```

Add this example to an MCP client's server configuration. Replace the directory with your absolute checkout path and use the absolute path to `uv` if the client cannot find it on `PATH`.

```json
{
  "mcpServers": {
    "team-context": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/team-context", "run", "--no-sync", "python", "mcp_server.py"]
    }
  }
}
```

Ask the client, for example, “Find pull requests about authentication and cite the sources.” The client starts the server locally over standard input/output. This is a local development interface, not a hosted or multi-user MCP service. Access to private sources requires a separate authenticated requester identity and source permission checks.

## Connect an OAuth app

The prototype does not ask users to paste personal access tokens. OAuth sessions are separated by provider: local DynamoDB stores hashed session references, and local Secrets Manager stores tokens. The following configuration is for development and mock testing; **do not put real organization credentials in AWS Emulator**.

| Provider | Configuration | Current use |
| --- | --- | --- |
| GitLab.com | Register a non-confidential OAuth app with `read_api` and callback `http://127.0.0.1:8765/oauth/gitlab/callback`. Set `GITLAB_CLIENT_ID`. | Private MR preview, and requester-checked collection and search of merge requests and source files. |
| GitHub.com | Install a GitHub App with read access to pull requests, and to contents if you collect source files, and callback `http://127.0.0.1:8765/oauth/github/callback`. Set `GITHUB_CLIENT_ID` and `GITHUB_APP_SECRET_ID`. | Private PR preview, and requester-checked collection and search of pull requests and source files. The app client secret is stored server-side; it is not a personal access token. |
| Linear | Register an OAuth app with callback `http://127.0.0.1:8765/oauth/linear/callback`. Set `LINEAR_CLIENT_ID`. | Team and issue preview, private issue collection and search. |
| Microsoft Teams | Register an Entra public client with delegated `Team.ReadBasic.All`, `Channel.ReadBasic.All`, and `offline_access`. Set `TEAMS_CLIENT_ID` and register `http://127.0.0.1:8765/oauth/teams/callback` in the app manifest. | Team and channel preview; organization policies may require administrator consent. |
| Jira and Confluence | Register an Atlassian OAuth 2.0 (3LO) app with `read:jira-work`, `read:space:confluence`, `read:page:confluence`, and `offline_access`. Set `ATLASSIAN_CLIENT_ID` and the Secrets Manager reference `ATLASSIAN_APP_SECRET_ID` for an app client secret, and use callback `http://127.0.0.1:8765/oauth/atlassian/callback`. | Site and granted scope preview, plus private Jira project and Confluence space collection and search; site access does not guarantee access to individual documents or tickets. |

For GitHub and Atlassian, `GITHUB_APP_SECRET_ID` and `ATLASSIAN_APP_SECRET_ID` respectively are local Secrets Manager reference IDs for JSON shaped as `{"client_secret":"..."}`. To create a **fake value for local tests only**:

```sh
uv run --no-sync python -c 'from auth.vault import create; print(create({"client_secret":"fake-local-secret"}))'
```

For Teams message previews in a test tenant, set `TEAMS_ENABLE_MESSAGE_PREVIEW=1` on the server and configure the delegated `ChannelMessage.Read.All` permission on the Entra app. Grant consent according to the tenant policy, then reconnect Teams if you already have a session. The preview checks that the selected channel is standard and displays up to 20 top-level messages from its first page. Select a message to preview up to 20 replies from the first reply page. Message bodies are returned as plain text for display and are never persisted. See [Microsoft Graph channel message permissions](https://learn.microsoft.com/en-us/graph/api/channel-list-messages#permissions).

A GitHub App user token is limited by both the app installation and the user’s permissions. The Teams list does not include host teams for shared channels unless the user is a direct member.

This fake secret cannot authenticate with GitHub. Provider tokens refresh after an HTTP 401. Refreshes are serialized within one process. If a refresh fails because another process already rotated the pair, the server rereads the vault and uses the stored pair. If storing a renewed pair fails, the old pair stays in the vault; Linear returns the same replacement when that refresh token is retried within 30 minutes of the successful refresh, but providers without such a window need the user to reconnect. Disconnect first asks Linear or GitLab to revoke the stored access and refresh tokens, and asks GitHub to delete the user's app authorization, which deletes every token of the app for that user. GitHub refuses an expired access token, so the server renews the pair once and retries with the new token. The local token is deleted even if revocation fails; the response's `revoked` field says whether the provider confirmed it. Teams and Atlassian disconnects only delete the local token, so revoke the app in the provider's settings; Entra ID and Atlassian offer no per-token revocation for these apps. Session references expire after 30 days. Each server start deletes the vault secret behind every expired reference, then the reference itself, and a crash between the two steps is repaired on the next start.

### GitHub Enterprise and self-hosted GitLab

The server administrator can point the private GitHub and GitLab connections at another host. Set `GITHUB_HOST` to a GitHub Enterprise Server name or a `*.ghe.com` name, or `GITLAB_HOST` to a self-hosted GitLab name, before starting the server:

```sh
GITHUB_HOST=ghe.example.com GITLAB_HOST=gitlab.example.com uv run --no-sync python app.py
```

Register the OAuth app or GitHub App on that host, with the same callback, and use its client ID and secret. The value is a DNS name without a scheme, port or path; the server refuses to start with anything else. A request or a user can never choose the host. Each provider has one trusted host at a time, so one server cannot use GitHub.com and GitHub Enterprise private repositories together.

- Sign-in, token, API and revocation requests go only to the configured host, and redirects are never followed.
- A session belongs to the host that issued it. After the host changes, users have to connect again, and the old token is not sent anywhere. Disconnect before changing the host if you want the old token revoked.
- Snapshots of another host are stored under `private/github/<host>/` or `private/gitlab/<host>/`, because repository and project IDs repeat between hosts. The snapshot script manages the configured host's snapshots.
- If the host uses a private certificate authority, set `SSL_CERT_FILE` to its CA bundle.
- Public collection still reads only GitHub.com and GitLab.com. COA account linking and export also support only those two, and linking refuses to start when another host is configured.

This has not been run against a real GitHub Enterprise or self-hosted GitLab server.

## Private snapshots

Every private search follows the same rules, whatever the provider:

- **Access:** the requester's own token must reach the repository, project, team, space or channel before the snapshot is read, and must read every matching item again. The credentials that collected the snapshot are never used for a search. An item that the provider hides or no longer has, or that has changed, is dropped without a count or notice. Any other provider error, including a rate limit, fails the whole search with a fixed message, so an outage does not look like an empty result.
- **Race:** access is confirmed for each item during the search, not at the moment the response arrives. Someone who loses access after an item is checked can still receive that item in that one response. The next search no longer returns it.
- **Caching:** no permission or content check is remembered between searches. HTTP responses are sent with `Cache-Control: no-store`.
- **Rate limits:** a search costs one or more calls for the scope and one for each matching item (Linear checks matches in batches), counted against the requester's own provider quota. It stops at 30 returned items, but matches that are dropped also cost a call. There is no automatic retry or wait. Use a more specific query, or search again after the provider's limit resets.
- **Cleanup:** losing access does not delete the stored snapshot, because other requesters may still have access. It stays until someone collects again or an operator removes or prunes it with `scripts.private_snapshots`.

GitHub private PR snapshots use a separate local S3 key space keyed by immutable repository ID. Collection checks the current user’s repository access, reads up to ten data pages plus an empty confirmation page, and commits a snapshot only after the full read succeeds. Search rechecks the requester’s repository access and every matching original PR. Snapshots larger than 2 MiB are rejected. These local snapshots are not automatically cleaned up.

### Source file snapshots

Files on the default branch of a GitHub repository or GitLab project can be collected, optionally from one folder, into `private/<provider>/files/<repository or project ID>.json`, next to the pull or merge request snapshots of the same host. Files are never public records and the MCP server cannot return them.

- **What is collected:** regular UTF-8 files up to 64 KiB with a known document or source code extension, listed as `EXTENSIONS` in `auth/source_files.py`. Symbolic links, submodules, binary files and files without an extension are skipped.
- **Limits:** at most 300 files and a 2 MiB snapshot. A larger selection is refused, not truncated, so select a folder. Collection sends one request per file and blocks other collections while it runs.
- **Secrets:** a file containing a private key block or a recognizable AWS, GitHub, GitLab or Slack credential is skipped, as are `json`, `yaml`, `yml` and `toml` files whose name contains `secret` or `credential`. This is best effort. Other passwords and tokens in source files are collected, so do not collect a repository you know contains them.
- **Search:** the requester's own token must reach the repository before the snapshot is read. Each matching file is then read again with that token and returned only if its path, blob ID and text are unchanged. A file that was deleted, moved, changed or hidden is not returned. A provider error fails the search. The result links to the first matching line.
- **Changes and deletion:** collecting again replaces the whole snapshot, so deleted files disappear from storage. Until then the old content stays in the snapshot, although search does not return it. Collecting another folder replaces the previous folder.

`scripts.private_snapshots` lists, removes and prunes these snapshots together with the pull or merge request snapshot of the same ID. They cannot be exported to COA.

### Jira snapshots

After loading Atlassian sites, a Jira project can be collected by its key into `private/jira/<cloud ID>/<project ID>.json`. Collection confirms that the site was granted `read:jira-work` and that the requester can browse the project, then reads up to ten pages of 100 issues through `/rest/api/2/search/jql`, the enhanced search that replaces the deprecated `/rest/api/2/search`. The snapshot is written only after the last page. API v2 is used so descriptions arrive as plain text rather than Atlassian Document Format. Search rechecks the project and fetches each matching issue again. Jira answers 404 both for a deleted issue and for one the requester cannot view, so either is dropped; an issue that was edited or moved is not returned until the project is collected again. This has not been run against a real Jira site.

### Confluence snapshots

A Confluence space can be collected by its key into `private/confluence/<cloud ID>/<space ID>.json`. Confluence API v2 needs the granular `read:space:confluence` and `read:page:confluence` scopes, so an Atlassian app registered with the earlier `read:confluence-content.summary` scope must add them and reconnect. Collection confirms that the site was granted `read:page:confluence` and that the space is listed for the requester, then reads up to ten pages of 100 current pages, following each `next` link only within the same space. Page bodies are converted from storage format to plain text, and only the first 2,000 characters of each are kept so a large space stays under the 2 MiB snapshot limit. Search rechecks the space and fetches each matching page again. A page that was deleted, trashed, edited (a new version number) or is no longer visible is dropped until the space is collected again. Personal spaces, whose keys start with `~`, are not accepted. This has not been run against a real Confluence site.

### Teams snapshots

With `TEAMS_ENABLE_MESSAGE_PREVIEW=1`, a standard channel can be collected into `private/teams/<team ID>/<SHA-256 of channel ID>.json`. Collection confirms the channel is standard and readable by the requester, reads up to ten pages of 50 threads with their replies, and writes the snapshot only after the last page. A thread whose replies need another page fails the collection instead of being stored partially. System, deleted and empty messages are skipped, and text is reduced to plain text of at most 2,000 characters. Search rechecks the channel and fetches each matching message or reply again. A message that was deleted, edited or is no longer visible is not returned until the channel is collected again; reactions do not count as edits.

### Linear snapshots

Private Linear snapshots are stored at `private/linear/<team ID>.json`. A collection checks that the requester can read the selected team, follows Linear's cursor for up to ten pages of 100 issues, and writes the snapshot only when the last page reports no further page. It keeps each issue's ID, identifier, title, description, URL and update time, and rejects an issue whose team or `linear.app` URL does not match. Search first checks the requester's team access, then asks Linear for the matching issues filtered by that team in batches of 50. An issue that was deleted, moved, hidden from the requester or edited since collection is not returned until the team is collected again. The snapshot script does not manage Linear snapshots yet.

### GitLab snapshots

Private GitLab snapshots use a separate local S3 key space. A collection verifies the user's project access, reads up to ten data pages plus an empty confirmation page, and writes one snapshot only after the read succeeds. It rejects a snapshot larger than 2 MiB. Source changes during pagination can still cause omissions, so recollection may be necessary.

GitLab private source URLs must match the canonical project path returned by GitLab and the merge request number. A local operator can list project or repository IDs and request deletion of one snapshot, including after the original user's access is revoked. Stop the server before removing a snapshot; a later collection can recreate it.

```sh
uv run --no-sync python -m scripts.private_snapshots list
uv run --no-sync python -m scripts.private_snapshots remove 123 --confirm

# GitHub requires an explicit provider; 123 is the repository ID.
uv run --no-sync python -m scripts.private_snapshots list --provider github
uv run --no-sync python -m scripts.private_snapshots remove 123 --provider github --confirm
```

A local emulator operator can preview snapshots older than a chosen retention period using their S3 last-modified time. Specify the provider explicitly. Stop the app and any other snapshot writers before running with `--confirm`, since a byte-identical recollection can retain the same ETag. Rerunning after an interrupted cleanup lists only the remaining candidates.

```sh
uv run --no-sync python -m scripts.private_snapshots prune --provider github --older-than-days 30
uv run --no-sync python -m scripts.private_snapshots prune --provider github --older-than-days 30 --confirm
```

Pruning applies the local age threshold regardless of current provider access. It does not run on a schedule. Public-source deletion preserves records whose visibility is private or unknown.

### Export to COA

For the COA private-source gate, an operator exports one private snapshot to the COA document source bucket. Each pull or merge request becomes `team-context/v1/{provider}/{scope_id}/{number}/{digest}.md`, where `digest` is the SHA-256 of the normalized record. A changed item is written under its new digest before the old document is deleted, and items gone from the snapshot are deleted. The snapshot is read from the team-context store and the documents are written with the standard AWS credentials, so run it with credentials for the COA account. COA ingests a document source only when the source is created, so rescan the source afterwards so the index follows. Removing a snapshot does not remove its documents. After access is revoked or a snapshot is removed, withdraw them with `--withdraw`, which deletes only that repository's or project's prefix. It reads neither the snapshot nor the provider, so it works after the snapshot is gone and a provider outage cannot trigger it. Rescan the source afterwards so the index drops them.

```sh
uv run --no-sync python -m auth.coa_export github 123 my-coa-document-bucket
uv run --no-sync python -m auth.coa_export github 123 my-coa-document-bucket --withdraw
```

## Development and testing

See the [local development guide](docs/development.md) and [connector guide](docs/connectors.md) for setup, source contracts, and security considerations. The guides and architecture notes are currently in Korean.

```sh
# Unit tests
uv run --no-sync pytest -q

# Integration tests; start AWS Emulator first
TEAM_CONTEXT_INTEGRATION=1 uv run --no-sync pytest -q tests/test_aws_emulator.py

# Full backend mutation test; remove previous generated results first
python3 -c "import shutil; shutil.rmtree('mutants', ignore_errors=True)"
uv run --no-sync mutmut run --max-children 4
uv run --no-sync mutmut run --max-children 2 'local_aws.*'
uv run --no-sync mutmut run --max-children 2 'auth.coa_identity.*'
uv run --no-sync mutmut run --max-children 2 'auth.link_attempts.*'
uv run --no-sync mutmut run --max-children 2 'auth.link_completion.*'
uv run --no-sync mutmut run --max-children 2 'auth.source_credentials.*'
uv run --no-sync mutmut run --max-children 2 'auth.source_provenance.*'
uv run --no-sync mutmut run --max-children 2 'scripts.check_coa_gateway.*'
uv run --no-sync mutmut export-cicd-stats
uv run --no-sync python scripts/check_mutation.py mutants/mutmut-cicd-stats.json

# UI behavior and mutation tests; needs Node.js 22 or newer
npm ci
npm test
npx stryker run
```

The COA identity tests and complete mutation gate require Python 3.12 or newer and the `coa` dependency group. `uv sync --no-install-project --all-extras --python 3.12` installs it from the pinned COA v0.3.11 source. The Python 3.11 local prototype does not include this optional adapter.

CI requires a backend mutation score of at least 90%, calculated as killed mutants divided by all mutants; tool errors are not counted as kills. UI scripts moved into `ui/` have their own gate: `npm test` loads `index.html` and each script into jsdom with a fake `fetch`, so no request reaches a server or provider, and Stryker fails CI below a 90% mutation score. All of the page's scripts now live in `ui/`, so `index.html` has no inline script and every script is under this gate. Its styles live in `ui/page.css`. Because nothing is inline, the server sends a Content-Security-Policy that allows scripts, styles and requests only from this server, so injected markup cannot run script even if an escaping bug slips through. `tests/test_ui.py` fails if inline script, style or event handlers come back. Mocked OAuth tests do not replace testing against a real provider registration.

## Roadmap and contributions

The next steps include automated private snapshot retention and cleanup, collection of private Teams channels and chats, source permission and deletion synchronization, a pluggable authorization contract, authenticated multi-user MCP, AWS deployment, and COA integration. Browse the [open issues](https://github.com/YoungJinJung/team-context/issues) for current work and limitations.

The current public connector contract and development workflow are documented in the [connector guide](docs/connectors.md). Contributions should include tests for new behavior and describe what was validated. The project is licensed under the [MIT License](LICENSE); AWS service icons are attributed separately in [docs/assets](docs/assets/README.md).
