# COA 위임 액세스 토큰 흐름 설계

> [issue #100](https://github.com/YoungJinJung/team-context/issues/100) 설계 초안(2026-11-30). 구현과 배포 전이며, 실제 AWS·IdP 환경에서는 아직 검증하지 않았다. 대상은 COA v0.3.11(`5dd33d7`)이다.

## 왜 바꿔야 하나

COA v0.3.11의 웹 앱과 MCP 프록시는 Context Manager를 부를 때 ID 토큰을 보낸다. 런타임 인가 설정도 allowedClients를 비워 두고 allowedAudience에 앱 클라이언트 ID를 넣어, ID 토큰의 `aud`만 맞으면 통과시킨다. 반면 출처 권한 확인의 입구인 `auth/coa_identity.py`는 위임 범위(scope)가 든 액세스 토큰만 받는다. 지금까지 만든 gateway 패치는 ID 토큰을 그대로 넘기므로 이 검증기와 이어지지 않고, 그래서 비공개 조회에 쓸 신원이 비어 있다.

ID 토큰은 누가 로그인했는지를 클라이언트에게 알려 주는 문서일 뿐, 특정 API를 대신 호출해도 된다는 위임이 아니다. 같은 사용자 풀의 어떤 앱이 받은 ID 토큰이든 `aud`만 맞으면 쓸 수 있고, `scope` 클레임이 없어 허용 범위나 대상 API를 표시할 방법도 없다. 그래서 **검증기를 느슨하게 해서 ID 토큰을 대신 받는 방식은 쓰지 않는다.** 대신 웹, MCP, Gateway, 런타임, 출처 권한 게이트가 모두 같은 액세스 토큰 하나를 기준으로 판단하도록 흐름 전체를 바꾼다.

## 지금 토큰이 흐르는 길

| 경로 | 보내는 토큰 | 검사하는 곳 | 문제 |
| --- | --- | --- | --- |
| 웹 → Gateway(패치) → Context Manager | ID 토큰(`getIdToken`) | 런타임 authorizer: `aud` ∈ {웹, MCP 클라이언트} | 범위가 없어 출처 게이트와 맞지 않음 |
| MCP 클라이언트 → mcp-proxy → MCP 런타임 → Gateway → Context Manager | `id_token \|\| access_token` | MCP 런타임 `aud` = MCP 클라이언트, MCP 서버 자체 재검증 | ID 토큰이 우선 |
| 웹 → API Gateway(control-plane authorizer) → data-layer → Gateway → Context Manager | ID 토큰 | control-plane authorizer의 `validate()`가 email 요구 | 위와 같음 |
| Context Manager 내부 | 받은 헤더를 서명 검증 없이 decode | `require-jwt-subject` 패치는 `sub` 존재만 확인 | 신원 근거로 부족 |

COA가 ID 토큰을 고집한 데에도 이유가 있다. Context Manager와 control-plane은 Cedar 권한을 조회할 때 `email` 클레임을 주체 ID로 쓰고, 그룹은 `cognito:groups`나 설정한 그룹 클레임에서 읽는다. Cognito 액세스 토큰에는 기본적으로 email이 없어서 COA의 Cognito 검증기는 username으로 대신하고, Context Manager는 빈 문자열을 쓴다. 토큰 종류만 바꾸면 같은 사용자가 경로마다 다른 주체로 보이거나 권한을 잃으므로, 주체 클레임 문제도 함께 풀어야 한다.

## 설계 결정

### D1. 비공개 경로는 위임 액세스 토큰만 받는다

Gateway와 Context Manager 런타임의 JWT authorizer를 같은 규칙으로 바꾼다. allowedAudience에는 D2의 리소스 URL을, allowedClients에는 웹·MCP 앱 클라이언트 ID를, allowedScopes에는 Team Context 전용 사용자 지정 범위를 넣는다. Cognito라면 `token_use`가 `access`인지 보는 필수 클레임 규칙도 더한다. AgentCore는 설정한 항목을 모두 AND로 검사하므로, 범위가 없는 ID 토큰이나 다른 대상용 토큰은 Gateway 입구에서 거절된다.

| 항목 | Cognito | Entra ID |
| --- | --- | --- |
| allowedAudience | 리소스 URL(resource binding으로 `aud`에 들어감) | API 앱의 클라이언트 ID(v2 토큰의 `aud`) |
| allowedClients | 웹·MCP 앱 클라이언트 ID(`client_id` 클레임) | 설정하지 않음(D5) |
| allowedScopes | `<resource-server>/source.read` | `source.read`(`scp` 클레임)* |
| 필수 클레임 | `token_use` EQUALS `access` | `tid` EQUALS 테넌트 ID |

\* AgentCore가 Entra의 `scp` 클레임으로 범위를 비교하는지는 샌드박스에서 확인해야 한다.

ID 토큰은 COA control-plane, 즉 네임스페이스와 역할을 관리하는 REST API에서만 계속 쓴다. 이 API는 출처 원본을 돌려주지 않고 email 기반 Cedar 관리를 위해 존재하므로 이번 범위에서 바꾸지 않는다. 다만 control-plane authorizer를 통과한 요청이 data-layer를 거쳐 Context Manager까지 가는 경로는 ID 토큰을 비공개 경로에 들여보내는 셈이다. 그래서 비공개 모드에서는 data-layer의 Context Manager 전달을 끄고 웹이 Gateway로 직접 질의하게 하는 쪽을 제안한다(Q2).

### D2. 리소스 대상은 하나로 두고 Gateway는 토큰을 그대로 넘긴다

Cognito는 RFC 8707 resource binding으로 액세스 토큰의 `aud`에 리소스 서버 URL을 넣을 수 있지만, 받은 토큰을 다른 대상용으로 바꿔 주는 토큰 교환(RFC 8693)은 지원하지 않는다. 그래서 MCP 런타임, Gateway, Context Manager가 리소스 URL 하나를 공유하고, Gateway 아웃바운드 인가는 token passthrough로 설정해 사용자 토큰을 수정 없이 넘긴다. 세 구성 요소는 한 신뢰 영역으로 보고, Context Manager는 workload 제한으로 Gateway에서 온 요청만 받는다.

이 선택의 대가는 MCP용으로 받은 토큰을 Gateway에 직접 써도 통과한다는 점이다. 그래도 둘 다 같은 사용자가 같은 범위로 위임한 호출이고, 최종 판단은 출처 권한 게이트가 요청자 본인의 출처 계정으로 다시 하므로 권한이 넓어지지는 않는다. 반대로 Gateway가 자기 IAM 역할이나 OAuth 자격 증명으로 바꿔 호출하면 사용자 신원이 사라져 #73의 전제가 깨지므로 그 방식은 쓰지 않는다. passthrough에서 런타임 authorizer와 workload 제한이 함께 동작하는지는 샌드박스에서 확인해야 한다.

### D3. COA 권한 주체는 검증된 email, 출처 권한 주체는 iss와 sub

COA의 Cedar 권한이 계속 동작하려면 액세스 토큰에도 email이 있어야 한다. Cognito에서는 사전 토큰 생성 트리거 V2로 `email_verified`가 참인 사용자에게만 액세스 토큰에 `email`을 넣는다. 액세스 토큰 사용자 지정과 resource binding에는 Cognito 기능 플랜 요건이 있을 수 있어 비용부터 확인해야 한다(Q1). Entra에서는 액세스 토큰 선택 클레임으로 email과 그룹을 더한다. 검증되지 않은 email은 넣지 않아 COA 쪽이 권한 없음으로 실패하게 둔다.

출처 권한 확인은 email을 전혀 쓰지 않고, 이미 구현한 대로 발급자와 `sub`의 쌍인 `Principal`만 쓴다. email은 사용자나 관리자가 바꿀 수 있고 Entra에서는 검증되지 않은 값이 들어올 수도 있다. 이런 값을 계정 연결이나 출처 자격 증명의 열쇠로 쓰면 다른 사람의 GitHub·GitLab 토큰을 꺼내 쓰는 사고로 이어진다. COA의 email 기반 Cedar 주체는 상위 프로젝트의 선택이라 그대로 두되, 그 위험과 email을 바꿀 수 없게 설정하라는 안내를 운영 문서에 적는다.

### D4. Context Manager 안에서 서명을 다시 검증한다

지금 Context Manager는 AgentCore가 이미 검증했다고 믿고 토큰을 서명 검증 없이 decode한다. 출처 권한 게이트는 이 decode 결과를 쓰지 않고, 전달받은 Authorization 헤더를 `CoaIdentity.verify()`로 서명, 발급자, 대상, 클라이언트, 범위, 만료까지 다시 검증해 얻은 `Principal`만 쓴다. `SourceCredentials.resolve()`가 이미 헤더를 받아 직접 검증하므로 이 경로를 그대로 쓰면 된다. 여기에 세션을 만든 사용자와 이번 요청의 `sub`가 다르면 거절해, 남의 세션 ID를 쓴 요청을 막는다.

### D5. Entra는 클라이언트 확인을 검증기에서 한다

AgentCore의 allowedClients는 `client_id` 클레임만 비교하는데, Entra v2 액세스 토큰은 호출한 앱을 `azp` 클레임에 담는다. 필수 클레임 규칙은 문자열을 EQUALS로만 비교하고 규칙끼리는 AND라서, 웹과 MCP 두 클라이언트를 허용하는 OR 조건을 표현할 수도 없다. 지금 `CoaIdentity`의 Entra 모드도 `azp`를 확인하지 않아, 같은 테넌트에서 범위 동의를 받은 아무 앱의 토큰이나 통과한다. 그래서 Entra 모드에 허용 `azp` 목록을 필수 설정으로 넣고, 목록 밖이거나 `azp`가 없는 토큰은 거절한다.

### D6. 만료, 갱신, 폐기

액세스 토큰은 오프라인으로 검증하므로 IdP에서 폐기해도 만료 전까지는 통과한다. 그래서 Team Context용 액세스 토큰 수명을 15분 정도로 짧게 두고, 웹은 oidc-client-ts의 무음 갱신으로, MCP 프록시는 refresh token으로 새 토큰을 받는다. `SourceCredentials.resolve()`는 호출할 때마다 만료를 다시 보므로, 긴 SSE 스트림 도중 토큰이 만료되면 그 뒤의 비공개 조회는 실패한다. 폐기를 즉시 반영하려면 별도의 무효화 목록이 필요하지만, 이번 범위에서는 짧은 수명으로 위험을 제한한다.

## 구성 요소별 변경

| 구성 요소 | 현재 | 바꿀 내용 | 위치 |
| --- | --- | --- | --- |
| 웹 앱 | `getIdToken()`으로 런타임 호출 | Context Manager·Gateway 호출만 `getAccessToken()`. 로그인 요청에 `resource`와 사용자 지정 범위 추가 | web-gateway 패치 확장 |
| mcp-proxy | `id_token \|\| access_token` 반환 | 항상 `access_token`. 인가 요청에 `resource` 추가 | 새 COA 패치 |
| MCP 런타임 authorizer | `aud` = MCP 클라이언트 | D1 규칙 | mcp-stack 패치 |
| MCP 서버 자체 검증 | `JWT_CLIENT_ID` 하나로 비교. `aud`가 없으면 `client_id`로 대신 비교 | 리소스 URL은 `aud`로, 클라이언트는 따로 비교 | 새 COA 패치 |
| Gateway | 문서상 요구만 있음 | 인바운드 D1 규칙, 아웃바운드 token passthrough | 새 CDK 코드 |
| Context Manager 런타임 authorizer | `aud` ∈ {웹, MCP} | D1 규칙과 workload 제한 | serve-stack 패치 |
| 출처 권한 게이트 | `CoaIdentity` 단독 | D4 연결, Entra `azp` 허용 목록(D5) | `auth/coa_identity.py` |
| Cognito | 사용자 풀 기본 설정 | 리소스 서버와 사용자 지정 범위, 사전 토큰 생성 V2, 짧은 액세스 토큰 수명 | 새 CDK 코드 |
| data-layer | ID 토큰 전달 | 비공개 모드에서 Context Manager 전달 차단 | data-gateway 패치 수정 |

## 반드시 거절해야 하는 토큰

| 경우 | 거절 지점 | 확인 방법 |
| --- | --- | --- |
| 웹 클라이언트의 ID 토큰 | Gateway(범위, `token_use`), `CoaIdentity` | 단위 테스트와 샌드박스 |
| 범위가 없는 액세스 토큰 | Gateway, `CoaIdentity` | 단위 테스트와 샌드박스 |
| 같은 풀의 다른 앱 클라이언트가 받은 액세스 토큰 | Gateway allowedClients, `CoaIdentity` | 단위 테스트와 샌드박스 |
| 다른 리소스로 바인딩되었거나 `aud`가 없는 토큰 | Gateway allowedAudience, `CoaIdentity` | 단위 테스트와 샌드박스 |
| 다른 사용자 풀이나 다른 Entra 테넌트의 토큰 | 서명과 `iss`, `tid` | 단위 테스트와 샌드박스 |
| client credentials(M2M) 토큰 | `CoaIdentity`(`username` 없음) | 단위 테스트와 샌드박스 |
| 만료되었거나 `nbf`가 미래인 토큰 | 모든 지점 | 단위 테스트와 샌드박스 |
| Gateway를 거치지 않은 런타임 직접 호출 | 런타임 workload 제한 | 샌드박스에서만 가능 |
| Entra 허용 목록 밖의 `azp` | `CoaIdentity` | 단위 테스트 |
| 다른 사용자의 세션 ID 재사용 | Context Manager 세션 `sub` 비교 | 단위 테스트와 샌드박스 |

통과해야 하는 경우도 함께 검증한다. 갱신으로 받은 새 액세스 토큰은 모든 지점을 통과해야 하고, refresh token을 폐기한 뒤에는 갱신이 실패해야 한다. 폐기 전에 받은 액세스 토큰이 만료 때까지 통과하는 것은 D6에서 받아들인 한계이므로 테스트로 그 범위를 기록한다. 웹과 MCP 프록시는 refresh token을 따로 보관하므로, 한쪽의 갱신이 다른 쪽 세션을 끊지 않는지도 본다. Cognito의 refresh token 회전을 켜면 같은 토큰으로 동시에 갱신할 때 한 요청이 실패할 수 있으니 그 동작도 확인한다.

## 구현 순서

1. 이 저장소: Entra `azp` 허용 목록(D5)과 그 단위 테스트는 구현했다. `CoaIdentity`의 Entra 모드는 `authorized_parties` 없이는 생성되지 않는다. 남은 일은 위 표에서 단위 테스트로 확인할 수 있는 나머지 행이다.
2. COA 패치(`patches/coa-v0.3.11-delegated-access-token.patch`): 웹과 mcp-proxy의 액세스 토큰 전환, MCP 서버의 대상·클라이언트·범위 검증, 두 런타임 authorizer의 D1 규칙을 구현했다. data-layer는 별도 차단 코드 없이 런타임 authorizer가 ID 토큰을 거절해 실패한다. 이 패치는 Cognito 설정(3단계) 없이 배포하면 로그인이 실패한다.
3. Cognito(`patches/coa-v0.3.11-cognito-access-token-scope.patch`): 리소스 서버와 범위, 두 앱 클라이언트의 범위 허용, 검증된 email만 액세스 토큰에 넣는 V2 트리거, 웹 클라이언트 15분 수명을 구현했다. web-stack이 클라이언트 설정을 통째로 교체하는 호출도 같은 값을 보내게 고쳤다. MCP 클라이언트는 프록시가 세션 중 갱신하지 않아 24시간 수명을 유지한다. Gateway는 `patches/coa-v0.3.11-team-context-gateway.patch`로 따로 구현했다. 런타임과 같은 인바운드 규칙을 쓰고, Context Manager target은 `JWT_PASSTHROUGH`로 사용자 토큰을 그대로 넘긴다. Gateway ARN이 배포 후에야 정해지므로 배포는 두 단계로 나뉜다.
4. [#104](https://github.com/YoungJinJung/team-context/issues/104) 샌드박스([계획](sandbox.md))에서 거절 표와 갱신·폐기를 실제로 검증. 이 단계 전에는 비공개 데이터를 넣지 않는다.

## 결정이 필요한 것

- Q1(해결). Cognito 기능 플랜. COA 사용자 풀은 이미 Essentials 플랜이라 추가 비용이 없다. AWS 문서상 refresh token 갱신도 원래 `aud`를 유지한다. 또 Essentials에는 토큰 교환(GetDerivedToken)이 있어, D2의 단일 대상 결정을 대상별 토큰으로 바꿀 수 있는지 검토할 여지가 생겼다. 이전 질문: 액세스 토큰에 email을 넣는 사전 토큰 생성 V2와 resource binding은 Cognito 기능 플랜 요건이 있을 수 있다. 상위 플랜 비용을 받아들일지, 아니면 resource binding 없이 `client_id`와 범위만으로 대상을 구분할지 정해야 한다.
- Q2. data-layer 경로. 비공개 모드에서 data-layer의 Context Manager 전달을 끌지(제안), 아니면 control-plane authorizer가 해당 경로에서 액세스 토큰을 받도록 고칠지 정해야 한다.
- Q3. IdP 범위. Cognito를 먼저 끝까지 연결할지, Entra도 같은 단계에서 지원할지 정해야 한다.
