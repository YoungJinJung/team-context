# COA Context Manager gateway restriction

The optional patch in `patches/coa-v0.3.11-gateway-only.patch` changes the AWS Context Ontology Accelerator (COA) v0.3.11 Context Manager runtime to accept JWT invocations only through one configured AgentCore Gateway. The patch fails CDK synthesis if the gateway ARN is absent, malformed, or in a different account or Region. It adds the runtime's `AllowedWorkloadConfiguration.HostingEnvironments` property; it does not create the gateway or its authorization policy.

**Do not deploy these patches to an existing COA installation as-is.** The unmodified COA web application, data layer, and MCP server invoke the Context Manager directly. The separate patches below route MCP execution tools, data-layer queries, and the web query interface through a gateway. Restricting the runtime before routing these paths through a gateway will interrupt them. A gateway reachable by users must enforce source authorization before forwarding requests; a gateway alone does not prevent a caller from reaching the Context Manager through it. The optional schema-lockdown patch denies the data-layer schema route and MCP describe_schema tool and removes their ontology-proxy invocation grants. Other discovery tools and COA APIs still bypass this gateway. The patches do not restrict database access, S3, older runtime endpoints, or a separate runtime. Private data must remain disabled until those paths and complete source provenance are enforced and tested. See [issue #73](https://github.com/YoungJinJung/team-context/issues/73).

To review and test the patch in a disposable COA checkout:

```sh
git clone https://github.com/aws/context-ontology-accelerator.git coa-review
git -C coa-review checkout 5dd33d7eb21d9af3de8fe4f03558eca992a4104a
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-gateway-only.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-gateway-only.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-mcp-gateway.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-mcp-gateway.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-data-gateway.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-data-gateway.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-web-gateway.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-web-gateway.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-disable-schema.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-disable-schema.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-disable-metrics.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-disable-metrics.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-disable-ontology-proxy.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-disable-ontology-proxy.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-require-jwt-subject.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-require-jwt-subject.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-delegated-access-token.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-delegated-access-token.patch
git -C coa-review apply --check /absolute/path/to/team-context/patches/coa-v0.3.11-cognito-access-token-scope.patch
git -C coa-review apply /absolute/path/to/team-context/patches/coa-v0.3.11-cognito-access-token-scope.patch
cd coa-review
pnpm install --filter 'coa-infra...' --filter 'coa-web-app...' --filter 'coa-mcp-proxy...' --frozen-lockfile --ignore-scripts
pnpm --filter @coa/shared build
pnpm --filter coa-infra exec jest test/services/serve-stack.test.ts --runInBand --coverage=false --testNamePattern='ServeStack - gateway-only runtime'
pnpm --filter coa-infra exec jest test/services/mcp-stack.test.ts --runInBand --coverage=false
pnpm --filter coa-infra exec jest test/services/data-layer-stack.test.ts --runInBand --coverage=false
```

When these patches are used in a purpose-built deployment, CDK must receive `team_context_gateway_arn` and `team_context_gateway_target` context values for an HTTP runtime target on a gateway in the runtime's account and Region. The MCP, data-layer, and web clients construct the gateway URL from those trusted settings, forward the caller's JWT, reject redirects, and do not fall back to direct runtime access. The MCP and web clients also forward their existing session headers. The gateway must permit the web origin through CORS and pass through the caller token and session header; these requirements still need a live deployment test. The gateway must be configured to forward the original user's JWT and to enforce source authorization before invoking the Context Manager. Route every legitimate Context Manager caller through an authenticated gateway with verified authorization before deploying the restriction. The [runtime gateway check](development.md#coa-런타임의-gateway-제한-확인) can inspect current endpoint versions afterwards, but cannot replace live direct-invocation tests or verify the other access paths.

The COA integration CI applies all ten patches to the pinned upstream commit, checks the synthesized runtimes and client transports, and runs focused security mutations. It does not emulate AgentCore or deploy AWS resources. AWS documents the workload restriction and gateway target limitations in its [runtime authorization guide](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-oauth.html) and [runtime target guide](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-target-http-runtime.html).

The schema lockdown deliberately disables schema discovery for all users. It does not block ontology download, metrics, direct Lambda invocation by other identities, storage access, or other COA APIs. A deployment must isolate and test each remaining path before admitting private data.

The optional metric lockdown disables the entire metric REST Lambda and the MCP list_metrics tool for every user, including creation, updates and export. It removes MCP direct metric Lambda permissions. Background workers, other APIs, direct storage access and previously deployed runtimes remain separate access paths; none of these patches alone makes private data safe.

The optional ontology proxy lockdown replaces the deployed proxy Lambda with a fixed 403 response. It removes that Lambda’s VPC connection and application permissions. All proxy-backed ontology, graph, embedding, induction and system-health routes stop working. It does not block direct ECS, database, object-store, other Lambda or older deployment access; these paths still need separate enforcement.

The optional JWT subject patch requires a non-empty forwarded subject before initializing or dispatching a request, including session actions. It depends on AgentCore validating the token and forwarding the Authorization header; decoding a token in the runtime is not a substitute for signature verification. Local calls without a forwarded JWT are rejected. This is not source-level authorization.

The optional delegated access-token patch makes the Context Manager and MCP runtimes accept only a resource-bound Cognito access token. Both runtime JWT authorizers require the `team_context_resource_url` audience, the Team Context scope from `team_context_scope`, `token_use=access`, and the expected app clients: the web and MCP clients for the Context Manager, and only the MCP client for the MCP runtime. ID tokens, tokens without the scope, tokens for another resource, and tokens from other identity providers are rejected. The MCP server's own verifier applies the same checks and never accepts the client ID in place of `aud`. The web app now sends its access token to the gateway and requests the scope and `resource`. The MCP proxy also requests them, and always uses the access token. It reads the values from `SCL_RESOURCE`/`SCL_SCOPE` or SSM. COA control-plane REST calls still use ID tokens, so data-layer queries forwarded to the Context Manager now fail closed. **Deploy it only together with the Cognito access-token scope patch below**; without the resource server and scope, sign-in fails with an invalid scope. AWS documents that refresh-token grants keep the original `aud`, but this still needs a sandbox test.

The optional Cognito access-token scope patch defines that resource server in the COA user pool. Its identifier is `team_context_resource_url`, and `team_context_scope` must be `<team_context_resource_url>/<scope name>`. Both app clients may request the scope. A version 2 pre token generation trigger copies the user's email into access tokens only when Cognito has verified it, because COA keys grants on the email claim; an unverified or missing email leaves the claim absent and COA denies access. The web client's access tokens expire after 15 minutes and are renewed silently. The web stack's callback update replaces the whole client configuration, so it now sends the same scope and lifetime. The MCP client keeps its 24-hour access tokens, because the MCP proxy does not refresh during a session; offline-validated tokens therefore stay usable for up to 24 hours after revocation. Resource binding and access-token customization require the Cognito Essentials plan, which COA already uses. Federated users without a verified email get no grants until their identity provider maps `email_verified`.

The standalone `CoaIdentity` verifier can check a Cognito resource-bound access token with the resource URL as `audience` and the app client as the keyword argument `client_id`. It requires both claims to match, and rejects an absent `aud` in that configuration. Omitting `client_id` retains the existing unbound Cognito mode. Entra mode requires `authorized_parties`, the app client IDs accepted in the access token's `azp` claim, because AgentCore's allowed-clients check reads `client_id`, which Entra v2 access tokens do not carry. This verifier is not yet connected to COA's Gateway or MCP, and offline JWT validation does not establish whether a provider has revoked a token. The planned delegated access-token flow is described in the [design draft](coa-delegated-access-token.md) (Korean).
