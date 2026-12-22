**팀 합의 전 제안이다. 바뀔 수 있다.**

# AI 엔진 연동 형식 v0

AI 엔진이 방송 발언을 판정한 결과를 백엔드로 보내는 형식(LC-45)이다. 팀 안건 T18의 후보를 바탕으로 했고, 다른 점은 [아래 표](#t18-후보와-다른-점)에 모았다. 실제 백엔드와 연결해 본 것은 아니다. 엔진 서버(LC-46)가 이 형식으로 보낸다.

| 방향 | 방법 | 형식 |
|---|---|---|
| 엔진 → 백엔드 | Redis Streams `stream:analysis:results` | [`JUDGMENT`](#judgment-판정-결과), [`ENGINE_STATUS`](#engine_status-엔진-상태) |
| 백엔드 → 엔진 | Redis 키 | [소개 중인 상품](#백엔드--엔진-소개-중인-상품) |
| 브라우저 → 엔진 | WebSocket `/stt-ws` | [음성](#브라우저--엔진-음성) |

백엔드 테스트에 쓸 파일:

- 스키마(JSON Schema 2020-12): [judgment.schema.json](ai-engine-v0/judgment.schema.json), [engine-status.schema.json](ai-engine-v0/engine-status.schema.json)
- 예시(모두 지어낸 문장): [규칙에 걸림](ai-engine-v0/examples/judgment-rule.json), [같은 발언을 LLM도 후보로 봄](ai-engine-v0/examples/judgment-llm-candidate.json), [후보 아님](ai-engine-v0/examples/judgment-llm-clear.json), [판정 못 함](ai-engine-v0/examples/judgment-llm-unjudged.json), [방송 시작](ai-engine-v0/examples/engine-status-started.json), [LLM을 못 씀](ai-engine-v0/examples/engine-status-rule-only.json), [자막이 끊김](ai-engine-v0/examples/engine-status-gap-open.json), [자막이 돌아옴](ai-engine-v0/examples/engine-status-gap-closed.json), [방송 끝](ai-engine-v0/examples/engine-status-ended.json)

## 엔진 → 백엔드: 받는 방법

스트림 항목 하나에 필드가 두 개 있다. `type`은 `JUDGMENT` 또는 `ENGINE_STATUS`, `payload`는 아래 형식의 JSON 문자열이다. 스키마와 예시는 `payload`의 내용이다. 스트림에는 최근 약 10,000개만 남는다. 엔진을 모의(`ENGINE_MODE=mock`)로 켜면 `stream:analysis:results:mock`으로만 보낸다.

- 같은 항목이 두 번 올 수 있다. `eventId`가 같으면 하나만 처리한다.
- 필드는 빠지지 않는다. 값이 없으면 `null`이나 빈 목록이다.
- 시각은 모두 UTC이고 밀리초까지 적는다: `2027-01-05T11:00:12.400Z`.

## JUDGMENT: 판정 결과

| 필드 | 형식 | 뜻 |
|---|---|---|
| `schemaVersion` | `"0"` | 이 형식의 버전 |
| `eventId` | 문자열 | `sessionId:utteranceId:stage`. 다시 보내도 같다 |
| `broadcastId` | 문자열 | 방송 ID |
| `sessionId` | 문자열 | 음성 연결 ID. 끊겼다 다시 연결해도, 서버가 다시 켜져도 같다. 방송마다 새로 만든다 |
| `productId` | 문자열 또는 `null` | 발언한 시각에 소개 중이던 상품. 모르면 `null` |
| `utteranceId` | 0 이상의 정수 | 발언 번호. 방송의 첫 소리부터 발언 시작까지의 밀리초다(12.4초에 시작했으면 `12400`). `LLM`과 `CLASSIFIER`는 함께 판정한 줄 가운데 첫 줄의 번호다 |
| `lineIds` | 정수 목록 | 판정에 쓴 자막 줄의 번호. 작은 것부터 적고 첫 값은 `utteranceId`와 같다. `RULE`은 그 줄 하나, `LLM`과 `CLASSIFIER`는 함께 판정한 모든 줄 |
| `spokenAt` | 시각 | 발언(여러 줄이면 첫 줄)을 시작한 시각. 자막이 나온 시각이 아니다 |
| `spokenEndAt` | 시각 | 발언이 끝난 시각 |
| `transcript` | 문자열 | 자막. 여러 줄이면 빈칸으로 이어 붙인 것 |
| `stage` | `RULE` / `LLM` / `CLASSIFIER` | 판정한 단계. `CLASSIFIER`는 분류기를 붙인 뒤에만 나온다 |
| `verdict` | `VIOLATION_CANDIDATE` / `CLEAR` / `UNJUDGED` | 검토 후보 / 후보 아님 / 판정하지 못함 |
| `violations` | 목록 | 걸린 기준마다 하나. `VIOLATION_CANDIDATE`일 때만 있다 |
| `reason` | 문자열 | 판단 이유. `UNJUDGED`면 `시간 초과`, `오류`, `한도` 가운데 하나 |
| `alternative` | `null` | 대체 표현. v0에서는 항상 `null` |
| `ruleVersion` | 문자열 | 기준과 규칙 단어 목록이 바뀌면 달라지는 값 |
| `classifier` | 객체 | 분류기 상태. 지금은 늘 `{"status": "NOT_CONNECTED", "score": null}` |
| `judgedAt` | 시각 | 판정이 끝난 시각 |

`violations`의 항목:

| 필드 | 형식 | 뜻 |
|---|---|---|
| `violationType` | [위반 유형](#위반-유형) | 팀의 6종 가운데 하나 |
| `severity` | `HIGH` / `MEDIUM` | 심각도 |
| `criterionId` | 문자열 | 엔진의 기준 ID(`C01`~`C07`) |
| `criterionName` | 문자열 | 기준 이름 |
| `source` | 문자열 목록 | 기준의 출처(법령·지침 이름) |
| `matchedWords` | 문자열 목록 | 걸린 규칙 단어. `LLM` 단계에서는 빈 목록 |

`classifier`의 필드:

| 필드 | 형식 | 뜻 |
|---|---|---|
| `status` | `NOT_CONNECTED` / `OK` / `UNAVAILABLE` | 연결 안 됨 / 정상 / 붙였지만 쓸 수 없음 |
| `score` | 0~1 또는 `null` | 의심 점수. 점수를 내기 전이거나 내지 못했으면 `null` |

보내는 때:

- 규칙에 걸리면 `RULE` 이벤트를 LLM을 기다리지 않고 바로 보낸다. 걸리지 않으면 `RULE` 이벤트는 없다.
- 규칙은 자막 줄마다 검사한다. LLM은 이어지는 줄을 문장 단위로 묶어 한 번만 판정한다([왜 그런지](../adr/0002-judge-routing.md)). 문장이 끝나거나, 1초 넘게 쉬거나, 첫 줄이 시작된 때부터 6초가 되면 묶음을 닫는다. 소리가 빠지거나, 소개 중인 상품이 바뀌거나, 방송이 끝나면 바로 닫는다.
- `LLM` 이벤트는 묶음마다 하나다. 한 줄은 묶음 하나에만 들어간다. 문제없는 묶음도 `CLEAR`로 보낸다.
- 분류기를 붙인 뒤에는, 분류기가 LLM에 보내지 않은 묶음을 `LLM` 대신 `CLASSIFIER`, `CLEAR`로 보낸다. `LLM`과 `CLASSIFIER` 이벤트를 모으면 모든 자막이 된다.

규칙 경고와 LLM 결과를 묶는 방법:

- **`RULE` 이벤트의 `utteranceId`가 들어 있는 `lineIds`를 찾는다.** `utteranceId`가 같은 것끼리만 묶으면 둘째 줄부터의 규칙 경고가 짝을 잃는다.
- LLM 결과 하나에 규칙 경고가 여러 개 묶일 수 있다. 예: `lineIds`가 `[12400, 14100, 15800]`이면 `12400`과 `15800`의 규칙 경고가 모두 이 결과의 것이다.

주의할 점:

- **`CLEAR`는 "검토 후보가 아님"이다. 문제없음을 보증하지 않는다.** `VIOLATION_CANDIDATE`도 사람이 검토할 후보이며 법적 위반 판정이 아니다.
- LLM이 `CLEAR`라고 해도 앞서 보낸 `RULE` 경고는 취소되지 않는다. 어느 쪽을 따를지는 백엔드가 정한다.
- 발언 번호는 차례로 커지지만 1씩 늘지 않는다. 번호 사이가 비어도 빠진 발언이 있다는 뜻이 아니다. 같은 연결 안에서 앞 발언과 값이 같거나 작으면 앞 발언보다 1 크게 한다.
- 서버가 다시 켜져도 [브라우저가 순번을 이어 가면](#다시-연결할-때) 발언 번호와 `eventId`는 앞의 것과 겹치지 않는다.

## ENGINE_STATUS: 엔진 상태

방송 시작, 상태가 바뀔 때, 방송 끝에 보낸다.

**같은 `sessionId`로 `STARTED`가 다시 오면 서버가 다시 켜진 것이다.** 앞의 마지막 이벤트부터 지금까지 빠진 말이 있을 수 있다. LLM 결과를 받지 못한 규칙 경고가 있을 수도 있다. 서버는 어디까지 처리했는지 모르므로 `gap`으로 알리지 못한다.

| 필드 | 형식 | 뜻 |
|---|---|---|
| `schemaVersion` | `"0"` | 이 형식의 버전 |
| `eventId` | 문자열 | `sessionId:STATUS:임의의 16진수 32자`. 이벤트마다 다르고, 서버가 다시 켜져도 겹치지 않는다. 같은 이벤트를 다시 보내면 같다 |
| `broadcastId` | 문자열 | 방송 ID |
| `sessionId` | 문자열 | 음성 연결 ID |
| `phase` | `STARTED` / `CHANGED` / `ENDED` | 방송 시작(또는 서버가 다시 켜진 뒤 이어 받기 시작) / 상태 바뀜 / 방송 끝 |
| `mode` | `RULE_LLM` / `RULE_ONLY` / `NOT_ANALYZING` | 정상 / LLM을 못 씀 / 자막이 안 나와 아무것도 판정하지 못함 |
| `components` | 객체 | 구성 요소마다의 상태 |
| `gap` | 객체 또는 `null` | 분석하지 못한 구간. 없으면 `null` |
| `occurredAt` | 시각 | 상태가 바뀐 시각 |

`components`의 필드:

| 필드 | 형식 | 뜻 |
|---|---|---|
| `stt` | `OK` / `UNAVAILABLE` | 자막 |
| `llm` | `OK` / `UNAVAILABLE` | LLM 판정 |
| `classifier` | `NOT_CONNECTED` / `OK` / `UNAVAILABLE` | 분류기. 지금은 늘 `NOT_CONNECTED` |

`mode`는 `components`로 정해진다. `stt`가 `UNAVAILABLE`이면 `NOT_ANALYZING`, 아니면서 `llm`이 `UNAVAILABLE`이면 `RULE_ONLY`, 둘 다 `OK`면 `RULE_LLM`이다.

`gap`의 필드:

| 필드 | 형식 | 뜻 |
|---|---|---|
| `startAt` | 시각 | 분석하지 못한 구간의 시작 |
| `endAt` | 시각 또는 `null` | 구간의 끝. 아직 끊겨 있으면 `null`이고, 돌아오면 같은 `startAt`으로 끝을 채워 다시 보낸다 |

엔진이 상태를 바꾸는 때:

- LLM이 연속 3번 실패하거나 방송 하나의 호출 한도에 닿으면 `RULE_ONLY`다. 실패는 다음 발언이 성공하면 `RULE_LLM`으로 돌아오고, 한도는 방송이 끝날 때까지 돌아오지 않는다.
- Transcribe가 잠깐 끊겼다가 바로 이어지거나 순번이 건너뛰면 `mode`는 그대로 두고 끝이 채워진 `gap`만 보낸다.
- 로그인 만료, 권한 없음, 금액 한도처럼 바로 이을 수 없으면 `NOT_ANALYZING`이다. 엔진은 계속 다시 해 보고, 되면 구간의 끝을 채워 보낸다.
- 음성이 3초 동안 오지 않아도 `NOT_ANALYZING`이다. 5분 동안 오지 않으면 `ENDED`를 보낸다. 그 뒤 같은 `sessionId`로 이으면 `STARTED`가 다시 온다.

## 위반 유형

유형 6종은 팀 ADR-0003, 영문 이름은 팀의 앱 간 연동 계약 초안(팀 PR #83, 2026-12-22 확인)을 따른다. 둘 다 아직 제안이라 바뀔 수 있다. 심각도는 팀 기획안 3.3을 따른다. 기준마다의 유형과 심각도는 [criteria.json](../../ai-engine/app/data/criteria.json)의 `violation_type`과 `severity`에 있다.

| 엔진의 기준 | `violationType` | `severity` |
|---|---|---|
| C01 질병 치료, C02 신체 기능, C03 기능성 오인, C04 의료 시술, C05 원료 오인 | `MEDICAL_MISCONCEPTION` | `HIGH` |
| C06 전문가 추천, C07 최상급 | `UNSUPPORTED_SUPERLATIVE` | `MEDIUM` |

**아래 네 유형은 판정하지 않는다.** 맞는 기준이 없어 이벤트에 나오지 않는다. 결과가 `CLEAR`여도 이 네 가지는 확인하지 않은 것이다.

| 판정하지 않는 유형 | `violationType` |
|---|---|
| 체험기로 효능 단정 | `EXPERIENCE_CLAIM` |
| 상품 DB 불일치 | `SPEC_MISMATCH` |
| 욕설·비방 | `PROFANITY_SLANDER` |
| 거래 조건 누락 | `CONDITION_OMITTED` |

- C06(전문가 추천·공인)은 6종에 꼭 맞는 자리가 없어 임시로 넣었다. 팀에 물을 것이다.
- C03(기능성 오인)은 상품 정보를 대조할 수 있게 되면 `SPEC_MISMATCH`로 옮길 수 있다.

## T18 후보와 다른 점

T18 후보는 팀 저장소의 T18 안건(2026-12-22 확인)이다.

| 항목 | T18 후보 | v0 제안 | 이유 |
|---|---|---|---|
| 전송 | Redis Streams `stream:analysis:results`, 소비자 그룹, `MAXLEN` | 같음. 길이 약 10,000 | - |
| `eventId`, `broadcastId`, `productId`, `spokenAt`, `reason`, `alternative` | 있음 | 이름이 같음 | - |
| `violationType`, `severity` | 이벤트에 하나씩 | `violations` 목록 안으로 옮김 | 한 발언이 두 유형에 걸릴 수 있다 |
| `violations`의 나머지 필드 | 없음 | `criterionId`, `criterionName`, `source`, `matchedWords` 추가 | 왜 걸렸는지 화면에 보여 주기 위해 |
| `schemaVersion` | 없음 | 추가 | 형식이 바뀐 것을 알기 위해 |
| `sessionId`, `utteranceId`, `lineIds` | 없음 | 추가 | 다시 연결한 방송과, 같은 발언의 두 결과를 묶기 위해 |
| `spokenEndAt`, `judgedAt` | 없음 | 추가 | 지연을 재기 위해 |
| `transcript` | 없음 | 추가 | 백엔드가 자막을 받을 다른 길이 없다 |
| `stage`, `verdict` | 없음 | 추가 | 규칙과 LLM을 나눠 보내고, 문제없음과 판정 못 함을 구별하기 위해 |
| `ruleVersion` | 없음 | 추가 | 어느 규칙으로 판정했는지 남기기 위해 |
| `classifier` | 없음 | 추가 | 분류기 없이 판정했음을 알리기 위해 |
| `ENGINE_STATUS` | 없음 | 추가 | 경고가 없는 것과 판정이 멈춘 것을 구별하기 위해 |

## 백엔드 → 엔진: 소개 중인 상품

방송에서 소개하는 상품이 바뀔 때마다 백엔드가 Redis 키 `analysis:broadcast:{broadcastId}:product`에 아래 JSON 문자열을 넣는다.

```json
{"productId": "product-1", "changedAt": "2027-01-05T11:00:10.000Z"}
```

엔진은 `changedAt`을 보고 **발언한 시각의 상품**을 붙인다. 키가 없으면 `productId`는 `null`이고 판정은 계속한다. 엔진은 키를 0.2초마다 읽는다. 값은 UTF-8 글자 그대로 넣는다(Spring이면 `StringRedisTemplate`). 형식이 틀린 값이면 앞의 상품을 그대로 쓴다. `productId`를 `null`로 넣으면 소개 중인 상품이 없다는 뜻이다. v0는 상품 정보와 발언을 대조하지 않는다.

## 브라우저 → 엔진: 음성

WebSocket `/stt-ws`. 소리는 16kHz, 16비트(리틀 엔디언), 단일 채널이다.

1. 첫 메시지는 JSON이다. `capturedAt`은 첫 소리의 UTC 시각이다.

   ```json
   {"broadcastId": "broadcast-1", "sessionId": "session-1", "capturedAt": "2027-01-05T11:00:00.000Z", "token": "<허가값>"}
   ```

2. 그 뒤로 100ms마다 이진 메시지 하나를 보낸다: 순번 4바이트(부호 없는 정수, 빅 엔디언, 0부터) + 소리 3,200바이트.
3. 끝나면 `{"type": "end"}`를 보낸다.

토큰이나 형식이 틀리면 엔진이 코드 1008로 연결을 닫는다. 첫 메시지는 연결한 뒤 5초 안에 보낸다.

소리의 위치는 받은 양이 아니라 **순번 × 0.1초**로 센다. 발언 시각은 `capturedAt`에 이 위치를 더한 값이다.

### 다시 연결할 때

브라우저는 서버가 다시 켜졌는지 몰라도 된다. 늘 아래를 지킨다.

- 앞과 **같은 `sessionId`와 같은 `capturedAt`** 을 보내고 순번을 이어 간다.
- 끊긴 동안에도 순번은 시간만큼 늘린다. 5초 끊겼으면 50을 건너뛴다.
- 지나간 소리를 다시 보내지 않는다.

지키지 않으면 발언 번호가 앞의 것과 겹쳐, 새 결과가 이미 받은 것으로 버려질 수 있다. 새 방송에는 새 `sessionId`를 쓴다.

**`token`은 개발용이다.** v0는 엔진의 환경변수로 정한 값 하나와 비교한다. 브라우저에 공통 비밀번호를 둘 수 없으므로, 배포 전에 백엔드가 방송마다 발급하는 방식으로 바꿔야 한다.

## 형식을 바꿀 때

[ai-engine/app/events.py](../../ai-engine/app/events.py)를 고치고 `ai-engine/`에서 `python -m app.events`로 스키마를 다시 만든 뒤 이 문서와 예시를 맞춘다. 넷이 어긋나면 `ai-engine/tests/test_engine.py`가 실패한다. 발언 시각의 앞뒤, `gap`의 앞뒤, `eventId`의 구성, `lineIds`의 순서와 첫 값은 스키마로 표현할 수 없어 엔진만 확인한다.
