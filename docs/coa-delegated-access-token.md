# COA 위임 액세스 토큰 흐름 설계

> [issue #100](https://github.com/YoungJinJung/team-context/issues/100) 설계(2026-11-30 개정). 1–3단계 패치를 #104 샌드박스에 배포해 확인한 결과, Gateway에서 Context Manager로 가는 구간(D2)과 사용자 신원을 읽는 위치(D4)를 다시 정했다. 대상은 COA v0.3.11(`5dd33d7`)이다.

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

## 샌드박스에서 확인한 것

| 확인 항목 | 결과 |
| --- | --- |
| Cognito 클래식 Hosted UI에서 `resource` 요청 | 무시되어 `aud` 없는 토큰이 나옴. Managed Login(버전 2)에서만 `aud`가 들어감 |
| `aud` 없는 액세스 토큰으로 Gateway 호출 | Gateway가 403 `insufficient_scope`로 거절 |
| `JWT_PASSTHROUGH` target과 `allowedWorkloadConfiguration` 런타임 | 런타임이 401 `Transaction token required`로 거절 |
| `GATEWAY_IAM_ROLE` target과 IAM 인가 런타임 | 정상 토큰 200, 토큰 없음과 잘못된 토큰 401 |
| Gateway 역할만 허용하는 런타임 리소스 정책 | 관리자 계정의 직접 호출도 명시적 거부 |
| 런타임에 전달되는 헤더 | 사용자 정의 헤더의 JWT는 원본 그대로 도착. WAT 헤더는 오지 않고, IAM 런타임은 `Authorization`을 허용 목록에 넣을 수 없음 |

처음 설계는 Gateway가 사용자 토큰을 그대로 넘기고 런타임이 Gateway에서 온 요청만 받는 조합(`JWT_PASSTHROUGH`와 `allowedWorkloadConfiguration`)을 전제로 했다. 실제 AWS에서는 이 조합이 transaction token이 없다는 이유로 거절되었고, 문서에는 지원 여부가 나오지 않는다. **그래서 우회 차단은 IAM 리소스 정책으로, 사용자 신원 전달은 사용자 정의 헤더로 나눠 맡긴다.** 이 조합은 시험용 런타임으로 실제 동작을 확인했다.

## 설계 결정

### D1. 비공개 경로는 위임 액세스 토큰만 받는다

Gateway와 MCP 런타임의 JWT authorizer를 같은 규칙으로 맞춘다. allowedAudience에는 D2의 리소스 URL을, allowedClients에는 웹·MCP 앱 클라이언트 ID를, allowedScopes에는 Team Context 전용 사용자 지정 범위를 넣는다. Cognito라면 `token_use`가 `access`인지 보는 필수 클레임 규칙도 더한다. AgentCore는 설정한 항목을 모두 AND로 검사하므로, 범위가 없는 ID 토큰이나 다른 대상용 토큰은 Gateway 입구에서 거절된다.

| 항목 | Cognito | Entra ID |
| --- | --- | --- |
| allowedAudience | 리소스 URL(resource binding으로 `aud`에 들어감) | API 앱의 클라이언트 ID(v2 토큰의 `aud`) |
| allowedClients | 웹·MCP 앱 클라이언트 ID(`client_id` 클레임) | 설정하지 않음(D5) |
| allowedScopes | `<resource-server>/source.read` | `source.read`(`scp` 클레임)* |
| 필수 클레임 | `token_use` EQUALS `access` | `tid` EQUALS 테넌트 ID |

\* AgentCore가 Entra의 `scp` 클레임으로 범위를 비교하는지는 샌드박스에서 확인해야 한다.

ID 토큰은 COA control-plane, 즉 네임스페이스와 역할을 관리하는 REST API에서만 계속 쓴다. 이 API는 출처 원본을 돌려주지 않고 email 기반 Cedar 관리를 위해 존재하므로 이번 범위에서 바꾸지 않는다. 다만 control-plane authorizer를 통과한 요청이 data-layer를 거쳐 Context Manager까지 가는 경로는 ID 토큰을 비공개 경로에 들여보내는 셈이다. 그래서 비공개 모드에서는 data-layer의 Context Manager 전달을 끄고 웹이 Gateway로 직접 질의하게 하는 쪽을 제안한다(Q2).

### D2. Gateway는 IAM으로 런타임을 부르고, 사용자 토큰은 별도 헤더로 함께 보낸다

Gateway의 Context Manager target은 아웃바운드 인가를 `GATEWAY_IAM_ROLE`로 두고, 런타임은 JWT 대신 IAM으로 인가한다. 런타임에는 Gateway 역할만 허용하고 나머지 주체는 모두 거부하는 리소스 정책을 붙이며, Gateway 역할에는 이 런타임 호출 권한 하나만 준다. Gateway 역할의 신뢰 정책은 이 계정의 Gateway로만 제한되어 있어, 이 역할을 맡을 수 있는 주체가 곧 이 Gateway뿐이다. 샌드박스에서 관리자 계정의 직접 호출도 이 정책으로 거부되었다.

IAM으로 바뀌면 Gateway가 `Authorization` 헤더를 자기 서명으로 바꾸고, IAM 런타임은 이 헤더를 받을 수도 없다. 그래서 웹, mcp-proxy, MCP 서버는 같은 액세스 토큰을 `Authorization`과 `X-Amzn-Bedrock-AgentCore-Runtime-Custom-Team-Context-Token` 두 곳에 넣는다. 앞의 것은 Gateway 입구 검사에 쓰이고, 뒤의 것은 런타임까지 그대로 전달된다. 리소스 대상은 계속 하나로 두므로, Cognito 토큰 교환은 쓰지 않는다.

### D3. COA 권한 주체는 검증된 email, 출처 권한 주체는 iss와 sub

COA의 Cedar 권한이 계속 동작하려면 액세스 토큰에도 email이 있어야 한다. Cognito에서는 사전 토큰 생성 트리거 V2로 `email_verified`가 참인 사용자에게만 액세스 토큰에 `email`을 넣는다. 액세스 토큰 사용자 지정과 resource binding은 Essentials 플랜 기능인데, COA 사용자 풀은 이미 이 플랜이다. Entra에서는 액세스 토큰 선택 클레임으로 email과 그룹을 더한다. 검증되지 않은 email은 넣지 않아 COA 쪽이 권한 없음으로 실패하게 둔다.

출처 권한 확인은 email을 전혀 쓰지 않고, 이미 구현한 대로 발급자와 `sub`의 쌍인 `Principal`만 쓴다. email은 사용자나 관리자가 바꿀 수 있고 Entra에서는 검증되지 않은 값이 들어올 수도 있다. 이런 값을 계정 연결이나 출처 자격 증명의 열쇠로 쓰면 다른 사람의 GitHub·GitLab 토큰을 꺼내 쓰는 사고로 이어진다. COA의 email 기반 Cedar 주체는 상위 프로젝트의 선택이라 그대로 두되, 그 위험과 email을 바꿀 수 없게 설정하라는 안내를 운영 문서에 적는다.

### D4. Context Manager가 사용자 정의 헤더의 토큰을 직접 검증한다

런타임이 IAM 인가로 바뀌면 AgentCore는 더 이상 사용자 토큰을 검사하지 않는다. 그래서 Context Manager는 사용자 정의 헤더의 토큰을 `CoaIdentity.verify()`로 서명, 발급자, 대상, 클라이언트, 범위, `token_use`, 만료까지 모두 검증하고, 실패하면 요청 전체를 거절한다. 출처 권한 게이트도 이 헤더 값을 받아 `SourceCredentials.resolve()`에 넘긴다. 세션을 만든 사용자와 이번 요청의 `sub`가 다르면 거절해, 남의 세션 ID를 쓴 요청도 막는다.

두 헤더에 서로 다른 토큰이 들어올 수도 있다. 하지만 사용자 정의 헤더의 토큰도 같은 기준으로 검증하므로, 공격자가 다른 사용자 B로 행세하려면 B의 유효한 토큰이 이미 있어야 하고, 그 토큰으로는 원래 B로 Gateway를 부를 수 있다. 그래서 권한이 넓어지지 않는다. 다만 Gateway 입구의 검사가 런타임 검증을 대신한다고 보면 안 되므로, 헤더가 없거나 검증에 실패하면 Gateway를 통과한 요청이라도 거절한다. 기존 `require-jwt-subject` 패치도 `Authorization` 대신 이 헤더를 읽도록 바꾼다.

COA 자체의 권한 판단도 같은 토큰에 기대야 한다. 지금 Context Manager는 `Authorization`을 서명 검증 없이 decode해 email과 그룹을 꺼내고, 네임스페이스 Cedar 권한을 이 값으로 판단한다. AgentCore가 이미 검증했다는 전제인데, IAM 런타임에서는 그 전제가 사라진다. **그래서 Cedar에 넘기는 email, 그룹, `sub`도 사용자 정의 헤더의 토큰을 서명 검증한 뒤에만 꺼낸다.** 검증 없이 decode하는 경로가 남으면 그룹을 위조한 토큰으로 다른 팀 네임스페이스에 들어갈 수 있다.

### D5. Entra는 클라이언트 확인을 검증기에서 한다

AgentCore의 allowedClients는 `client_id` 클레임만 비교하는데, Entra v2 액세스 토큰은 호출한 앱을 `azp` 클레임에 담는다. 필수 클레임 규칙은 문자열을 EQUALS로만 비교하고 규칙끼리는 AND라서, 웹과 MCP 두 클라이언트를 허용하는 OR 조건을 표현할 수도 없다. 지금 `CoaIdentity`의 Entra 모드도 `azp`를 확인하지 않아, 같은 테넌트에서 범위 동의를 받은 아무 앱의 토큰이나 통과한다. 그래서 Entra 모드에 허용 `azp` 목록을 필수 설정으로 넣고, 목록 밖이거나 `azp`가 없는 토큰은 거절한다.

### D6. 만료, 갱신, 폐기

액세스 토큰은 오프라인으로 검증하므로 IdP에서 폐기해도 만료 전까지는 통과한다. 그래서 Team Context용 액세스 토큰 수명을 15분 정도로 짧게 두고, 웹은 oidc-client-ts의 무음 갱신으로, MCP 프록시는 refresh token으로 새 토큰을 받는다. `SourceCredentials.resolve()`는 호출할 때마다 만료를 다시 보므로, 긴 SSE 스트림 도중 토큰이 만료되면 그 뒤의 비공개 조회는 실패한다. 폐기를 즉시 반영하려면 별도의 무효화 목록이 필요하지만, 이번 범위에서는 짧은 수명으로 위험을 제한한다.

## 구성 요소별 변경

| 구성 요소 | 1–3단계에서 한 것 | 이번 개정으로 바꿀 것 |
| --- | --- | --- |
| 웹 앱 | Gateway 호출에 액세스 토큰, 로그인에 `resource`와 범위 | 같은 토큰을 사용자 정의 헤더에도 넣음 |
| mcp-proxy | 항상 액세스 토큰, `resource` 요청 | 바꿀 것 없음(MCP 런타임은 JWT 인가 유지) |
| MCP 런타임과 MCP 서버 | D1 규칙, 서버 자체 검증 | Gateway를 부를 때 토큰을 사용자 정의 헤더에도 넣음 |
| Gateway | 인바운드 D1 규칙, `JWT_PASSTHROUGH` target | target을 `GATEWAY_IAM_ROLE`로, 역할에 런타임 호출 권한 하나 |
| Context Manager 런타임 | D1 규칙과 `allowedWorkloadConfiguration` | IAM 인가와 Gateway 역할 전용 리소스 정책, 사용자 정의 헤더 허용 |
| Context Manager 코드 | `require-jwt-subject`가 `Authorization`의 `sub`만 확인 | 사용자 정의 헤더의 토큰을 `CoaIdentity`로 검증(D4) |
| 출처 권한 게이트 | `CoaIdentity`, Entra `azp` 목록 | 사용자 정의 헤더 값을 받도록 연결 |
| Cognito | 리소스 서버와 범위, V2 트리거, 15분 수명, Managed Login | 바꿀 것 없음 |
| data-layer | ID 토큰 전달 | 런타임이 사용자 정의 헤더 없는 요청을 거절하므로 계속 실패 |

## 반드시 거절해야 하는 토큰

| 경우 | 거절 지점 | 확인 상태 |
| --- | --- | --- |
| 웹 클라이언트의 ID 토큰 | Gateway(범위, `token_use`), `CoaIdentity` | 단위 테스트 |
| 범위가 없는 액세스 토큰 | Gateway, `CoaIdentity` | 단위 테스트 |
| 같은 풀의 다른 앱 클라이언트가 받은 액세스 토큰 | Gateway allowedClients, `CoaIdentity` | 단위 테스트 |
| `aud`가 없거나 다른 리소스로 바인딩된 토큰 | Gateway allowedAudience, `CoaIdentity` | 샌드박스에서 Gateway 거절 확인 |
| 다른 사용자 풀이나 다른 Entra 테넌트의 토큰 | 서명과 `iss`, `tid` | 단위 테스트 |
| client credentials(M2M) 토큰 | `CoaIdentity`(`username` 없음) | 단위 테스트 |
| 만료되었거나 `nbf`가 미래인 토큰 | 모든 지점 | 단위 테스트 |
| Gateway를 거치지 않은 런타임 직접 호출 | 런타임 리소스 정책 | 샌드박스 시험용 런타임에서 확인 |
| 사용자 정의 헤더가 없거나 검증에 실패한 요청 | Context Manager(D4) | 구현 후 확인 |
| Entra 허용 목록 밖의 `azp` | `CoaIdentity` | 단위 테스트 |
| 다른 사용자의 세션 ID 재사용 | Context Manager 세션 `sub` 비교 | 구현 후 확인 |

통과해야 하는 경우도 함께 검증한다. 갱신으로 받은 새 액세스 토큰은 모든 지점을 통과해야 하고, refresh token을 폐기한 뒤에는 갱신이 실패해야 한다. 폐기 전에 받은 액세스 토큰이 만료 때까지 통과하는 것은 D6에서 받아들인 한계이므로 테스트로 그 범위를 기록한다. 웹과 MCP 프록시는 refresh token을 따로 보관하므로, 한쪽의 갱신이 다른 쪽 세션을 끊지 않는지도 본다. Cognito의 refresh token 회전을 켜면 같은 토큰으로 동시에 갱신할 때 한 요청이 실패할 수 있으니 그 동작도 확인한다.

## 구현 순서

1. 완료: Entra `azp` 허용 목록(D5)과 단위 테스트(#122).
2. 완료: 웹, mcp-proxy, MCP 서버의 액세스 토큰 전환과 두 런타임의 D1 규칙(#123).
3. 완료: Cognito 리소스 서버와 범위, V2 트리거, 15분 수명(#124), Managed Login 전환(#129), Gateway 스택과 두 단계 배포(#125).
4. 진행 중: #104 샌드박스 배포와 확인. 위 "샌드박스에서 확인한 것"이 결과다.
5. 다음: D2·D4 개정을 패치에 반영한다. gateway-only 패치의 `allowedWorkloadConfiguration`을 IAM 리소스 정책으로 바꾸고, Gateway target과 역할, 웹과 MCP 서버의 헤더, Context Manager의 검증을 고친다.
6. 그 뒤 샌드박스에 다시 배포해 거절 표 전체와 갱신·폐기를 확인한다. 그 전에는 비공개 데이터를 넣지 않는다.

## 결정이 필요한 것

- Q1(해결): Cognito 기능 플랜. COA 사용자 풀은 이미 Essentials 플랜이라 resource binding과 액세스 토큰 사용자 지정에 추가 비용이 없다. resource binding에는 Managed Login이 필요하다.
- Q2(해결): data-layer 경로는 별도 차단 코드 없이 실패하게 둔다. 개정 후에는 Context Manager가 사용자 정의 헤더 없는 요청을 거절한다.
- Q3(해결): Cognito를 먼저 끝까지 연결한다. Entra는 D5까지만 반영했다.
- Q4(열림): `JWT_PASSTHROUGH`와 `allowedWorkloadConfiguration`을 함께 쓰는 것이 지원되는지 AWS에 문의할 수 있다. 개정 설계는 이 답에 의존하지 않는다.
