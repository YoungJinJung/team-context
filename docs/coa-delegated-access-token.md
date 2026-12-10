# COA 위임 액세스 토큰 흐름 설계

> [issue #100](https://github.com/YoungJinJung/team-context/issues/100) 설계(2026-11-30 개정). 1–3단계 패치를 #104 샌드박스에 배포해 확인한 결과로 Gateway에서 Context Manager로 가는 구간(D2)과 사용자 신원을 읽는 위치(D4)를 다시 정했고, Codex 교차 검토로 역할 신뢰 범위, 세션, 기록 재사용(D7)을 보강했다. 대상은 COA v0.3.11(`5dd33d7`)이다.

## 왜 바꿔야 하나

COA v0.3.11의 웹 앱과 MCP 프록시는 Context Manager를 부를 때 ID 토큰을 보낸다. 런타임 인가 설정도 allowedClients를 비워 두고 allowedAudience에 앱 클라이언트 ID를 넣어, ID 토큰의 `aud`만 맞으면 통과시킨다. 반면 출처 권한 확인의 입구인 `auth/coa_identity.py`는 위임 범위(scope)가 든 액세스 토큰만 받는다. 지금까지 만든 gateway 패치는 ID 토큰을 그대로 넘기므로 이 검증기와 이어지지 않고, 그래서 비공개 조회에 쓸 신원이 비어 있다.

ID 토큰은 누가 로그인했는지를 클라이언트에게 알려 주는 문서일 뿐, 특정 API를 대신 호출해도 된다는 위임이 아니다. 같은 사용자 풀의 어떤 앱이 받은 ID 토큰이든 `aud`만 맞으면 쓸 수 있고, `scope` 클레임이 없어 허용 범위나 대상 API를 표시할 방법도 없다. 그래서 **검증기를 느슨하게 해서 ID 토큰을 대신 받는 방식은 쓰지 않는다.** 대신 웹, MCP, Gateway, 런타임, 출처 권한 게이트가 모두 같은 액세스 토큰 하나를 기준으로 판단하도록 흐름 전체를 바꾼다.

## COA 원본에서 토큰이 흐르는 길

| 경로 | 보내는 토큰 | 검사하는 곳 | 문제 |
| --- | --- | --- | --- |
| 웹 → Gateway(패치) → Context Manager | ID 토큰(`getIdToken`) | 런타임 authorizer: `aud` ∈ {웹, MCP 클라이언트} | 범위가 없어 출처 게이트와 맞지 않음 |
| MCP 클라이언트 → mcp-proxy → MCP 런타임 → Gateway → Context Manager | `id_token \|\| access_token` | MCP 런타임 `aud` = MCP 클라이언트, MCP 서버 자체 재검증 | ID 토큰이 우선 |
| 웹 → API Gateway(control-plane authorizer) → data-layer → Gateway → Context Manager | ID 토큰 | control-plane authorizer의 `validate()`가 email 요구 | 위와 같음 |
| Context Manager 내부 | 받은 헤더를 서명 검증 없이 decode | `require-jwt-subject` 패치는 `sub` 존재만 확인 | 신원 근거로 부족 |

COA가 ID 토큰을 고집한 데에도 이유가 있다. Context Manager와 control-plane은 Cedar 권한을 조회할 때 `email` 클레임을 주체 ID로 쓰고, 그룹은 `cognito:groups`나 설정한 그룹 클레임에서 읽는다. Cognito 액세스 토큰에는 기본적으로 email이 없어서 COA의 Cognito 검증기는 username으로 대신하고, Context Manager는 빈 문자열을 쓴다. 토큰 종류만 바꾸면 같은 사용자가 경로마다 다른 주체로 보이거나 권한을 잃으므로, 주체 클레임 문제도 함께 풀어야 한다.

## 샌드박스에서 확인한 것

| 확인 항목 | 확인한 곳 | 결과 |
| --- | --- | --- |
| Cognito 클래식 Hosted UI에서 `resource` 요청 | 샌드박스 배포 | 무시되어 `aud` 없는 토큰이 나옴. Managed Login(버전 2)에서만 `aud`가 들어감 |
| `aud` 없는 액세스 토큰으로 Gateway 호출 | 샌드박스 배포 | Gateway가 403 `insufficient_scope`로 거절 |
| `JWT_PASSTHROUGH` target과 `allowedWorkloadConfiguration` 런타임 | 샌드박스 배포 | 런타임이 401 `Transaction token required`로 거절 |
| 토큰 없음, 잘못된 토큰으로 Gateway 호출 | 시험용 Gateway | Gateway 입구에서 401 |
| `GATEWAY_IAM_ROLE` target과 IAM 인가 런타임 | 시험용 런타임 `DEFAULT` 엔드포인트 | 정상 토큰으로 200 |
| Gateway 역할만 허용하는 런타임 리소스 정책 | 시험용 런타임 `DEFAULT` 엔드포인트 | 관리자 계정의 직접 `InvokeAgentRuntime`도 명시적 거부 |
| 런타임에 전달되는 헤더 | 시험용 런타임, 헤더 이름 `X-Amzn-Bedrock-AgentCore-Runtime-Custom-UserToken` | 사용자 정의 헤더의 JWT는 원본 그대로 도착. WAT 헤더는 오지 않고, IAM 런타임은 `Authorization`을 허용 목록에 넣을 수 없음 |
| 13개 패치 배포 후 런타임 점검 스크립트 | 샌드박스 배포 | 엔드포인트는 `DEFAULT` 하나, JWT 인가 없음, 허용 헤더는 `...-Custom-Team-Context-Token` 하나, 리소스 정책과 역할 신뢰 조건 모두 통과 |
| 관리자 계정의 직접 `InvokeAgentRuntime` | 샌드박스 배포 | 한정자 없음, `DEFAULT`, 버전 번호 모두 리소스 정책의 명시적 거부 |
| 웹 Playground 질의 | 샌드박스 배포 | CORS preflight와 Gateway를 통과해 Context Manager가 사용자를 식별하고 단계를 스트리밍. 답변 모델을 Claude Haiku 4.5로 바꾼 재배포에서 답변 생성까지 성공 |
| refresh token으로 갱신한 액세스 토큰 | 샌드박스 배포 | 새 토큰에도 리소스 `aud`와 범위가 남고, Gateway와 Context Manager를 통과 |
| 같은 사용자의 서로 다른 액세스 토큰을 두 헤더에 | 샌드박스 배포 | 두 방향 모두 통과 |
| 다른 사용자의 액세스 토큰을 두 헤더에 | 샌드박스 배포 | 세션 목록, 네임스페이스 권한, 감사 기록 모두 사용자 정의 헤더의 사용자를 따름 |
| refresh token 폐기 | 샌드박스 배포 | 폐기 뒤 갱신은 `invalid_grant`로 실패. 폐기 전에 받은 액세스 토큰은 Gateway와 Context Manager를 계속 통과 |
| 사용자 정의 헤더 없음, 형식 오류, 서명 변조 | 샌드박스 배포 | Context Manager가 403. 토큰 없는 요청은 Gateway가 401 |
| 남의 세션 ID로 질의 | 샌드박스 배포 | 서버가 새 세션 ID를 발급 |
| MCP 도구 호출 | 샌드박스 배포 | 처음에는 VPC 안에서 Gateway 주소가 풀리지 않아 실패. Gateway VPC 엔드포인트를 더한 뒤 mcp-proxy, MCP 런타임, MCP 서버, Gateway를 거쳐 Context Manager가 토큰을 검증하고 Neptune 조회까지 성공 |

처음 설계는 Gateway가 사용자 토큰을 그대로 넘기고 런타임이 Gateway에서 온 요청만 받는 조합(`JWT_PASSTHROUGH`와 `allowedWorkloadConfiguration`)을 전제로 했다. 실제 AWS에서는 이 조합이 transaction token이 없다는 이유로 거절되었고, 문서에는 지원 여부가 나오지 않는다. **그래서 우회 차단은 IAM 리소스 정책으로, 사용자 신원 전달은 사용자 정의 헤더로 나눠 맡긴다.** 이 조합이 동작한다는 것은 시험용 런타임으로 확인했다.

13개 패치를 배포한 뒤 웹의 실제 Gateway 호출이 사용자 정의 헤더를 실어 CORS preflight와 Gateway를 지나 Context Manager에 닿았다. MCP 경로는 VPC 안에서 Gateway 주소가 풀리지 않아 처음에 막혔고, Gateway 전용 VPC 엔드포인트를 더한 뒤 끝까지 통과했다(#134). 이 계정은 Claude Sonnet 5 호출이 계정 단위로 막혀 있어 답변 모델을 Haiku 4.5로 바꿔 다시 배포했고, 갱신, 폐기, 답변 생성을 이어서 확인했다.

폐기 결과는 D6에서 예상한 그대로다. refresh token을 폐기하면 새 토큰은 받을 수 없지만, 이미 받은 액세스 토큰은 오프라인 검증이라 만료 전까지 계속 통과한다. 웹 토큰은 수명이 15분이라 그 안에서 끝나지만, MCP 토큰은 하루까지 남으므로 즉시 끊으려면 무효화 목록이 따로 있어야 한다. 만료된 토큰이 거절되는지는 단위 테스트로 확인했고, 샌드박스에서는 토큰이 남은 탭을 잃어 다시 보지 못했다. 다시 배포한 샌드박스에서도 MCP 액세스 토큰은 86,400초 수명으로 발급되어 이 범위가 그대로임을 확인했다.

다른 사용자의 토큰을 섞는 경우는 Admin인 A와 그룹이 없는 B를 만들어 Gateway에 직접 보냈다. `Authorization`에 A, 사용자 정의 헤더에 B를 넣으면 B의 세션만 보였고, B에게 권한이 없는 네임스페이스 질의는 403으로 막혀 A의 권한이 따라오지 않았다. 반대로 넣으면 A로 판단되어 통과했는데, B가 A의 유효한 토큰을 이미 가진 경우라 D4에서 받아들인 범위다. 일곱 요청 모두 `invoke_requester`에 헤더 사용자의 `sub`가 남았다. 이 샌드박스는 Gateway 기록을 켜지 않아 Gateway 쪽 요청자는 비교하지 못했다.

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

ID 토큰은 COA control-plane, 즉 네임스페이스와 역할을 관리하는 REST API에서만 계속 쓴다. 이 API는 출처 원본을 돌려주지 않고 email 기반 Cedar 관리를 위해 존재하므로 이번 범위에서 바꾸지 않는다. control-plane authorizer를 통과한 요청이 data-layer를 거쳐 Context Manager까지 가는 경로는 ID 토큰을 비공개 경로에 들여보내는 셈이지만, data-layer는 사용자 정의 헤더를 보내지 않으므로 Context Manager가 거절해 별도 차단 코드 없이 실패한다(Q2).

### D2. Gateway는 IAM으로 런타임을 부르고, 사용자 토큰은 별도 헤더로 함께 보낸다

Gateway의 Context Manager target은 아웃바운드 인가를 `GATEWAY_IAM_ROLE`로 두고, 런타임은 JWT 대신 IAM으로 인가한다. 런타임에는 Gateway 역할만 허용하고 나머지 주체는 모두 거부하는 리소스 정책을 붙이며, Gateway 역할에는 이 런타임 호출 권한 하나만 준다. 샌드박스에서는 관리자 계정의 직접 호출도 이 정책으로 거부되었다. 따라서 런타임을 부를 수 있는 것은 이 역할을 맡은 Gateway뿐이고, 남는 일은 이 역할을 맡을 수 있는 Gateway를 하나로 좁히는 것이다.

지금 패치의 신뢰 정책은 `aws:SourceArn`을 `gateway/*`로 두어, 이 계정의 어떤 Gateway든 이 역할을 맡을 수 있다. Gateway ID는 만들 때 정해지는데 역할은 그보다 먼저 있어야 하므로 정확한 ARN을 넣을 수는 없다. **그래서 신뢰 정책을 Gateway 이름 접두사로 좁히고, 이 역할의 `iam:PassRole`은 배포 역할만 갖게 한다.** 그래야 Gateway를 만들 권한이 있는 다른 주체가 같은 접두사로 Gateway를 만들어도 이 역할을 붙일 수 없다.

리소스 정책은 런타임으로 들어오는 모든 호출 경로를 덮어야 한다. 시험은 `DEFAULT` 엔드포인트만 확인했으므로 배포는 다른 엔드포인트를 만들지 않고, 점검 스크립트는 엔드포인트가 `DEFAULT` 하나인지와 정책이 Gateway 역할만 허용하는지를 본다. 지금 점검 스크립트는 `allowedWorkloadConfiguration`을 보므로 IAM 방식에 맞게 다시 쓴다. Context Manager가 쓰는 Lambda와 저장소는 이 정책이 막지 못하므로, 그쪽 직접 접근은 #73에서 따로 막는다.

IAM으로 바뀌면 Gateway가 `Authorization` 헤더를 자기 서명으로 바꾸고, IAM 런타임은 이 헤더를 받을 수도 없다. 그래서 Gateway를 직접 부르는 웹과 MCP 서버는 같은 액세스 토큰을 `Authorization`과 `X-Amzn-Bedrock-AgentCore-Runtime-Custom-Team-Context-Token` 두 곳에 넣는다. 앞의 것은 입구 검사에, 뒤의 것은 런타임 전달에 쓰인다. mcp-proxy는 MCP 런타임만 부르므로 지금처럼 `Authorization`만 보내고, MCP 서버가 받은 토큰을 두 헤더에 옮겨 담는다.

### D3. COA 권한 주체는 검증된 email, 출처 권한 주체는 iss와 sub

COA의 Cedar 권한이 계속 동작하려면 액세스 토큰에도 email이 있어야 한다. Cognito에서는 사전 토큰 생성 트리거 V2로 `email_verified`가 참인 사용자에게만 액세스 토큰에 `email`을 넣고, Entra에서는 액세스 토큰 선택 클레임으로 email과 그룹을 더한다. 검증되지 않은 email은 넣지 않는다. COA는 email 외에 `sub`와 그룹으로도 권한을 찾으므로, 이때 잃는 것은 email로 준 권한뿐이고 `sub`나 그룹으로 준 권한은 그대로 남는다.

출처 권한 확인은 email을 전혀 쓰지 않고, 이미 구현한 대로 발급자와 `sub`의 쌍인 `Principal`만 쓴다. email은 사용자나 관리자가 바꿀 수 있고 Entra에서는 검증되지 않은 값이 들어올 수도 있다. 이런 값을 계정 연결이나 출처 자격 증명의 열쇠로 쓰면 다른 사람의 GitHub·GitLab 토큰을 꺼내 쓰는 사고로 이어진다. COA의 email 기반 Cedar 주체는 상위 프로젝트의 선택이라 그대로 두되, 그 위험과 email을 바꿀 수 없게 설정하라는 안내를 운영 문서에 적는다.

### D4. Context Manager가 사용자 정의 헤더의 토큰을 직접 검증한다

런타임이 IAM 인가로 바뀌면 AgentCore는 더 이상 사용자 토큰을 검사하지 않는다. 그래서 Context Manager는 사용자 정의 헤더의 토큰을 `CoaIdentity.verify()`로 서명, 발급자, 대상, 클라이언트, 범위, `token_use`, 만료까지 모두 검증하고, 헤더가 없거나 검증에 실패하면 Gateway를 통과한 요청이라도 거절한다. 출처 권한 게이트도 이 헤더 값을 `SourceCredentials.resolve()`에 넘기고, 기존 `require-jwt-subject` 패치도 `Authorization` 대신 이 헤더를 읽는다.

지금 `CoaIdentity`는 Cognito 클라이언트 ID를 하나만 받고 발급자와 `sub`만 돌려주므로 그대로는 쓸 수 없다. Context Manager에는 웹과 MCP 두 클라이언트의 토큰이 오므로 허용 클라이언트를 목록으로 받게 하고, 검증을 마친 클레임 전체를 함께 돌려주게 한다. 출처 권한은 그중 `Principal`만 쓰고, COA의 Cedar 판단은 같은 결과의 email, 그룹, `sub`를 쓴다. 이렇게 하면 한 번의 서명 검증을 두 판단이 함께 쓰고, 검증 없이 decode하는 경로를 지울 수 있다.

지금 Context Manager는 `Authorization`을 서명 검증 없이 decode해 email과 그룹을 꺼내고, 네임스페이스 Cedar 권한을 이 값으로 판단한다. AgentCore가 이미 검증했다는 전제인데, IAM 런타임에서는 그 전제가 사라진다. **그래서 Cedar에 넘기는 email, 그룹, `sub`도 사용자 정의 헤더의 토큰을 서명 검증한 뒤에만 꺼낸다.** 검증 없이 decode하는 경로가 하나라도 남으면, 그룹을 위조한 토큰으로 다른 팀의 네임스페이스에 들어갈 수 있다.

세션도 검증된 `sub`에 묶는다. 지금 Context Manager는 모르는 세션 ID가 오면 거절하지 않고, 그 ID로 요청한 사용자의 세션 기록을 새로 만든다. 대화 기록은 사용자와 네임스페이스별로 저장되므로 다른 사람의 기록이 섞이지는 않지만, 하나의 세션 ID를 여러 사용자가 나눠 쓰게 된다. 그래서 요청한 사용자의 세션 목록에 이미 있는 ID만 이어 쓰고, 다른 ID나 소유 확인 실패에는 서버가 새 ID를 발급해 응답으로 알려 준다(#133). 런타임 세션 헤더는 클라이언트마다 만드는 방식이 달라 따로 검사하지 않는다.

두 헤더에 서로 다른 사용자의 토큰이 들어올 수도 있다. Gateway는 `Authorization`의 사용자 A로 입구를 통과시키고, Context Manager는 사용자 정의 헤더의 사용자 B로 권한을 판단한다. B의 토큰도 같은 기준으로 검증하므로 B의 유효한 토큰이 이미 있어야 하고, 그 토큰으로는 원래 B로 부를 수 있어 권한이 넓어지지 않는다. 다만 Gateway 기록의 요청자는 실제 판단 주체와 다를 수 있으므로, Context Manager가 검증한 헤더 사용자의 `sub`, 동작, 요청 ID를 `invoke_requester`로 남기고 요청자는 이 기록으로 판단한다.

이 불일치를 완전히 막으려면 Gateway 인터셉터가 입구에서 검증한 토큰으로 사용자 정의 헤더를 직접 채워야 한다. 그런데 인터셉터는 응답을 모두 모은 뒤 돌려주는 방식만 지원해서, 웹 Playground의 스트리밍 응답을 포기해야 한다. 권한이 넓어지지 않는 문제에 스트리밍을 내주는 것은 손해라서 이번 설계에서는 받아들인다. 대신 감사 기록의 요청자는 Context Manager가 검증한 토큰으로 남기고, Gateway 기록만으로 요청자를 판단하지 말라고 운영 문서에 적는다.

### D5. Entra는 클라이언트 확인을 검증기에서 한다

AgentCore의 allowedClients는 `client_id` 클레임만 비교하는데, Entra v2 액세스 토큰은 호출한 앱을 `azp` 클레임에 담는다. 필수 클레임 규칙은 문자열을 EQUALS로만 비교하고 규칙끼리는 AND라서, 웹과 MCP 두 클라이언트를 허용하는 OR 조건도 표현할 수 없다. 그래서 `CoaIdentity`의 Entra 모드에 허용 `azp` 목록을 필수 설정으로 넣어, 목록 밖이거나 `azp`가 없는 토큰을 거절하게 했다(#122). Gateway 입구는 테넌트와 범위까지만 보고, 클라이언트 확인은 D4의 Context Manager 검증이 맡는다.

### D6. 만료, 갱신, 폐기

액세스 토큰은 오프라인으로 검증하므로 IdP에서 폐기해도 만료 전까지는 통과한다. 그래서 웹 클라이언트의 액세스 토큰 수명을 15분으로 두었다(#124). MCP 클라이언트는 mcp-proxy가 세션 중에 토큰을 갱신하지 않아 24시간을 유지하므로, 폐기된 MCP 토큰은 길게는 하루까지 쓰인다. `SourceCredentials.resolve()`는 호출할 때마다 만료를 다시 보므로, 긴 SSE 스트림 도중 토큰이 만료되면 그 뒤의 비공개 조회는 실패한다. 즉시 폐기에는 별도의 무효화 목록이 필요하다.

웹은 oidc-client-ts의 무음 갱신으로 새 토큰을 받는다. mcp-proxy는 시작할 때 받은 토큰을 세션 내내 쓰는데, 전에는 이 토큰을 자식 프로세스의 명령줄 인자로 넘겨 같은 컴퓨터의 다른 사용자가 프로세스 목록에서 볼 수 있었다. 지금은 mcp-proxy가 읽는 `API_ACCESS_TOKEN` 환경 변수로 넘겨 같은 OS 사용자만 읽을 수 있다(#133). 세션 중 갱신은 mcp-proxy가 고정 헤더만 받아 자식 프로세스를 다시 띄워야 하므로, 24시간 한계와 함께 남겨 둔다.

### D7. 비공개 결과는 기록을 다시 쓰기 전에 권한을 다시 확인한다

출처 권한은 조회할 때만 확인하므로, 권한을 잃은 사용자도 저장된 답변이나 대화 기록으로 이전 결과를 다시 볼 수 있다. 예를 들어 팀을 옮겨 비공개 저장소 권한을 잃은 사용자가 예전 대화를 이어 가면, 그 저장소 내용이 든 답변이 다시 모델에 들어간다. Context Manager는 저장된 대화 기록을 다시 모델에 넣어 답을 만들고, 답은 SSE로 한 토큰씩 바로 내보낸다. 그래서 마지막에 결과를 검사해도 이미 나간 내용은 되돌릴 수 없다. **비공개 출처의 내용은 모델에 들어가기 전에, 지금 요청한 사용자의 토큰으로 권한을 다시 확인해야 한다.**

새로 조회한 결과는 `SourceCredentials.resolve()`를 거치므로 이 조건을 이미 만족한다. 문제는 기록이라, 비공개 출처를 쓴 답변에는 어느 출처를 썼는지를 함께 저장하고, 기록을 불러올 때 지금 권한이 없는 출처를 쓴 턴은 빼고 모델에 넣는다. 권한 확인에는 새 조회와 같은 `SourceCredentials.resolve()`를 써서 판단 기준이 둘로 갈리지 않게 하고, 출처가 기록되지 않은 턴은 확인할 수 없으므로 넣지 않는다. 출처 기록 전체는 #73 범위라서, 그 전까지 비공개 모드에서는 대화 기록 재사용을 끈다.

## 구성 요소별 변경

| 구성 요소 | 1–3단계에서 한 것 | 이번 개정으로 바꿀 것 |
| --- | --- | --- |
| 웹 앱 | Gateway 호출에 액세스 토큰, 로그인에 `resource`와 범위 | Gateway를 부르는 모든 경로에서 같은 토큰을 사용자 정의 헤더에도 넣음 |
| mcp-proxy | 항상 액세스 토큰, `resource` 요청 | 토큰을 명령줄 인자 대신 환경 변수로 넘김(D6) |
| MCP 런타임과 MCP 서버 | D1 규칙, 서버 자체 검증 | Gateway를 부를 때 받은 토큰을 사용자 정의 헤더에도 넣음 |
| Gateway | 인바운드 D1 규칙, `JWT_PASSTHROUGH` target, 역할 신뢰 `gateway/*` | target을 `GATEWAY_IAM_ROLE`로, 신뢰를 이름 접두사로, `iam:PassRole` 제한, 런타임 호출 권한 하나 |
| Context Manager 런타임 | D1 규칙과 `allowedWorkloadConfiguration` | IAM 인가, Gateway 역할 전용 리소스 정책, 사용자 정의 헤더 허용, `DEFAULT` 외 엔드포인트 없음 |
| Context Manager 코드 | `require-jwt-subject`가 `Authorization`의 `sub`만 확인 | 헤더 토큰 검증, 검증된 클레임으로 Cedar 판단, 서명 없는 decode 제거, 세션 `sub` 결합(D4), 기록 재사용 제한(D7) |
| `CoaIdentity` | Cognito 단일 클라이언트, Entra `azp` 목록 | Cognito 클라이언트 목록, 검증된 클레임 반환(D4) |
| 런타임 점검 스크립트 | `allowedWorkloadConfiguration` 확인 | 리소스 정책, 엔드포인트 목록, 역할 신뢰 범위 확인(D2) |
| Cognito | 리소스 서버와 범위, V2 트리거, 15분 수명, Managed Login | 바꿀 것 없음 |
| data-layer | ID 토큰 전달 | 바꿀 것 없음. 사용자 정의 헤더가 없어 거절됨(Q2) |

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
| Entra 허용 목록 밖의 `azp` | `CoaIdentity` | 단위 테스트 |
| Gateway를 거치지 않은 런타임 직접 호출 | 런타임 리소스 정책 | 샌드박스 확인(한정자 없음, `DEFAULT`, 버전) |
| `DEFAULT` 외 엔드포인트나 버전을 지정한 호출 | 리소스 정책, 엔드포인트 점검 | 샌드박스 확인(버전 호출 거부, 점검 스크립트) |
| 이 계정의 다른 Gateway가 Gateway 역할을 맡는 경우 | 역할 신뢰 정책, `iam:PassRole` 제한 | 점검 스크립트로 신뢰 조건 확인, `iam:PassRole`은 운영자 설정 |
| 사용자 정의 헤더가 없거나 검증에 실패한 요청 | Context Manager(D4) | 샌드박스 확인 |
| 그룹이나 email을 위조한 서명 없는 토큰 | Context Manager 서명 검증(D4) | 샌드박스 확인(서명 변조) |
| 다른 사용자의 세션 ID 사용 | 세션 주인 비교, 서버 발급 ID(D4) | 샌드박스 확인 |
| 권한을 잃은 뒤 저장된 기록 재사용 | 기록의 출처 재확인(D7) | #73 전까지 비공개 모드에서 기록 재사용 끔 |
| 두 헤더에 서로 다른 사용자의 토큰 | 거절하지 않음. 헤더 토큰으로 판단하고 `invoke_requester`에 남김 | 받아들인 한계(D4), 샌드박스 확인 |

통과해야 하는 경우도 함께 검증한다. 갱신으로 받은 새 액세스 토큰은 모든 지점을 통과해야 하고, refresh token을 폐기한 뒤에는 갱신이 실패해야 한다. 폐기 전에 받은 액세스 토큰이 만료 때까지 통과하는 것은 D6에서 받아들인 한계이므로 테스트로 그 범위를 기록한다. 웹과 MCP 프록시는 refresh token을 따로 보관하므로, 한쪽의 갱신이 다른 쪽 세션을 끊지 않는지도 본다. Cognito의 refresh token 회전을 켜면 같은 토큰으로 동시에 갱신할 때 한 요청이 실패할 수 있으니 그 동작도 확인한다.

## 구현 순서

1. 완료: Entra `azp` 허용 목록(D5)과 단위 테스트(#122).
2. 완료: 웹, mcp-proxy, MCP 서버의 액세스 토큰 전환과 두 런타임의 D1 규칙(#123).
3. 완료: Cognito 리소스 서버와 범위, V2 트리거, 15분 수명(#124), Managed Login 전환(#129), Gateway 스택과 두 단계 배포(#125).
4. 완료: [#104](https://github.com/YoungJinJung/team-context/issues/104) 샌드박스([계획](sandbox.md)) 배포와 시험용 런타임 확인. 위 "샌드박스에서 확인한 것"이 결과이고, Codex 교차 검토 지적도 이번 개정에 반영했다.
5. 완료: IAM 런타임과 리소스 정책, Gateway IAM target과 이름 접두사 신뢰, 웹·MCP 서버의 사용자 정의 헤더, Context Manager의 토큰 검증(#131). 세션 소유 확인, 기록 재사용 중단, mcp-proxy 토큰 전달(#133). 런타임 점검 스크립트와 `CoaIdentity` 클라이언트 목록(#132). `iam:PassRole` 제한은 운영자가 설정한다.
6. 완료: 14개 패치로 샌드박스를 다시 배포해 웹과 MCP 경로, 직접 호출 차단, 토큰·세션 거절을 확인했다. Haiku 4.5로 다시 배포해 갱신, 폐기, 같은 사용자의 토큰 섞기, 답변 생성도 확인했다. 16개 패치로 다시 배포해 다른 사용자의 토큰 섞기와 `invoke_requester` 감사 기록을 확인했다(#100).

## 결정이 필요한 것

- Q1(해결): Cognito 기능 플랜. COA 사용자 풀은 이미 Essentials 플랜이라 resource binding과 액세스 토큰 사용자 지정에 추가 비용이 없다. resource binding에는 Managed Login이 필요하다.
- Q2(해결): data-layer 경로는 별도 차단 코드 없이 실패하게 둔다. 개정 후에는 Context Manager가 사용자 정의 헤더 없는 요청을 거절한다.
- Q3(해결): Cognito를 먼저 끝까지 연결한다. Entra는 D5까지만 반영했다.
- Q4(열림): `JWT_PASSTHROUGH`와 `allowedWorkloadConfiguration`을 함께 쓰는 것이 지원되는지 AWS에 문의할 수 있다. 개정 설계는 이 답에 의존하지 않는다.
- Q5(해결): 두 헤더에 다른 토큰이 오는 경우는 스트리밍을 지키기 위해 받아들이고 문서화한다(D4). 스트리밍을 포기해도 된다면 Gateway 인터셉터로 바꿀 수 있다.
