# housing-agent

**LH 행복주택 청년 공고 사전 검토 · 실공고 알림 · 모의 접수 도우미**

2026 LangChain Personal Agent Hackathon · AIFactory #9326 · Team Devyne

> 보증금 한도를 4천만 원에서 5천만 원으로 올리면, 어제 지나친 공고 중 어디에 신청할 수 있을까?

저장한 공고와 새 예산을 다시 대조해 부천상동 16A형을 찾습니다. 사용자는 근거 페이지와 월세, 준비할 서류를 확인하고 신청서별로 모의 접수 여부를 결정합니다.

| 실행 기록 | 실모델 검토 | 오프라인 테스트 |
| --- | --- | --- |
| 10건 | 7회 | 208 passed |

### 제출 기준

- **Team Devyne** · 2026-12-11 `487efba` ~ 2026-12-19 `c496441` · PR #31 반영
- **개발 기여** · 기존 코드 0% · 해커톤 기간 중 프로젝트 코드 100% 신규 구현
- **품질 확인** · `uv run pytest -q` · 기준 커밋 `c496441`

### 메신저에서 “제출서류 알려줘”라고 물으면

Telegram 개인 채팅은 `bot telegram`으로 새 메시지를 확인합니다. Slack과 Discord는 `bot webhooks`로 서명된 요청을 받습니다. 세 채널에서 “상태”를 보내자 부천상동 공고 1건이 접수 중으로 표시됐습니다.

| Slack 온라인 질의 시연 | 처리 결과 |
| --- | --- |
| “제출서류 알려줘” | 공개 키워드 ‘서류, 제출서류’로 주제 분류 |
| 모의 모델의 응답 | `documents` · 저장된 공고 16쪽 조회 |
| 신청자가 받은 답변 | 주민등록표등본·가족관계증명서 등과 원문 링크 |

봇은 기본적으로 로컬 자료를 사용합니다. `--online`을 켜면 저장된 공고 질문은 공개 키워드로 분류하고, 공고 목록은 공공데이터 API에서 조회합니다. 목록을 물어봐도 새 공고 알림은 유지됩니다.

승인 확인은 같은 플랫폼과 계정에서 바로 다음 메시지로 받습니다. 같은 DB를 쓰는 허용 계정은 신청서와 변경 권한을 공유하므로 신청자별로 DB와 봇을 분리합니다.

[세 채널 모의 응답](../traces/assistant-messenger/bots.json) · [봇 구현](../../src/housing_agent/bots.py)

[github.com/devDevyne/housing-agent](https://github.com/devDevyne/housing-agent) · [데모 영상](demo.mp4) · [실행 기록](../traces/)

---

## 예산이 바뀌면 지난 공고도 다시 봅니다

부천시에서 혼자 살 집을 찾는 청년에게는 월세와 보증금 두 한도가 있습니다. 10쪽이 넘는 공고에서 임대조건과 자격, 접수 일정을 따로 찾아야 하고 정정이 올라오면 앞서 적어 둔 날짜부터 다시 확인해야 합니다.

### 부천상동 16A형을 다시 찾은 과정

| 조건 | 공고를 처음 받았을 때 | 예산을 바꾼 뒤 |
| --- | --- | --- |
| 보증금 한도 | 40,000,000원 | 50,000,000원 |
| 기본 보증금과 차이 | 3,844,000원 부족 | 6,156,000원 여유 |
| 월세 한도 | 230,000원 | 230,000원 |
| 결과 | `silent` · 모델 호출 생략 | `propose` · 16A형 제안 |

> 공고 3쪽의 기본 보증금은 43,844,000원, 월세는 182,680원입니다. 한도를 바꾼 뒤에는 두 조건을 모두 충족합니다.

### 신청자가 직접 하던 일과 달라진 점

| 단계 | 직접 확인할 때 | housing-agent를 사용할 때 |
| --- | --- | --- |
| 찾기 | 지역별 목록을 다시 열어 정정 여부 확인 | 조회할 때 새 공고·변경·접수 개시를 선별 |
| 대조 | 임대료 표와 소득·자산 기준을 오가며 계산 | 저장한 조건을 공고별로 대조하고 누락 항목은 질문 |
| 비교 | 보증금을 바꿔 가며 월세를 손으로 환산 | 기본안과 전환안 세 가지를 원 단위로 비교 |
| 준비 | 서류와 마감 시각을 달력에 옮겨 적기 | 근거 쪽수가 붙은 체크리스트와 일정 파일 저장 |

기본 임대조건으로 후보를 먼저 거릅니다. 전환 계산은 제안이 나온 뒤 계약 조건을 비교하는 참고 자료입니다. 실제 자격과 계약 조건은 공식 공고에서 확인해야 합니다.

[사용 장면과 판단 규칙](../mvp.md) · [표준 실행 기록 1~2번](../traces/standard-7/traces.md)

---

## 모델은 근거를 찾고, 코드가 제안을 검증합니다

공고 발행·정정 또는 프로필 변경 이벤트가 들어오면 Python이 먼저 접수기간과 희망 조건, 자격 정보를 대조합니다. 마감이나 명확한 불일치는 `silent`, 필요한 소득 정보가 빠지면 `clarify`로 끝납니다.

```mermaid
flowchart LR
    A[공고와 프로필] --> B[Python 사전 검토]
    B -->|후보 있음| C[Deep Agents 조회]
    B -->|불일치 또는 누락| D[silent / clarify]
    C --> E[후보 및 실제 열람 검증]
    E -->|근거 부족| D
    E -->|통과| F[제안과 브리핑]
    F --> G[사용자 승인 후 로컬 모의 접수]
```

### Deep Agents가 읽는 세 가지 정보

`deepagents`의 `create_deep_agent`에 세 가지 업무 도구를 연결합니다. OpenRouter에서는 `ToolStrategy(AgentReview)`로 판단, 주택형, 근거 페이지와 설명을 구조화해 받습니다.

| 도구 | 읽는 내용과 검증에 쓰는 기록 |
| --- | --- |
| `search_notice(keyword)` | 키워드를 포함한 페이지 번호를 찾습니다. 검색 결과만으로 열람을 인정하지 않습니다. |
| `read_notice_page(page)` | 한 쪽의 정리 본문을 반환하고 쪽수와 조회 성공 여부를 기록합니다. |
| `read_profile()` | 별칭을 제외한 선호·자격 입력값과 정제한 거절 이력을 읽습니다. |

### 실제로 읽은 쪽과 대조하는 방법

`required_evidence_pages()`는 본문에서 찾은 단지·임대조건·자격·일정의 필수 쪽수를 모읍니다. 실모델 검토에서는 성공한 페이지 조회 기록이 이 집합을 포함해야 합니다. 후보에 없는 주택형을 고르거나 필수 쪽을 놓치면 `clarify`로 보류합니다.

`--offline`에서는 `ReplayReviewer`가 같은 후보와 선호 규칙으로 선택하고 필수 쪽수를 반환합니다. 이후 검증·신청 절차는 같고 `agent_invoked`는 false입니다.

[검토 도구와 검증 코드](../../src/housing_agent/review.py) · [공고 해석 규칙](../../src/housing_agent/domain.py)

---

## 실공고에서 다시 알려야 할 변화를 찾습니다

`fetch-notices`는 마이홈포털 공공주택 모집공고 API인 `HWSPR02`를 조회합니다. 팀이 실호출로 확인한 **3페이지 243건**은 필터 적용 전 목록 항목 수입니다. 한 공고에도 여러 단지가 포함될 수 있습니다.

### 같은 번호에 여러 지역이 들어올 때

| 목록에서 생기는 문제 | 처리 방법 |
| --- | --- |
| `houseSn=0`인 여러 행이 같은 공고에 속함 | 시도·시군구·단지·주소와 최소 금액·공급 수를 조합해 구분합니다. |
| 정정본과 이전 공고가 함께 도착함 | 전체 조회 결과의 `beforePblancId`가 가리키는 구공고를 먼저 제외합니다. |
| 희망 지역이 두 곳 이상임 | `filters.regions`에 대상 지역을 담고 하나라도 맞으면 지역 조건을 통과시킵니다. |

### 접수 시작일에는 같은 공고도 다시 알립니다

SQLite의 `seen_notices`가 마지막 상태와 일정을 보관합니다. 같은 DB로 다시 조회하면 지난번과 오늘의 접수 가능 여부까지 비교합니다.

| 지난 조회 이후 변화 | 결과 | 신청자가 확인할 사항 |
| --- | --- | --- |
| 처음 본 일반·정정 공고 | `new` · `correction` | 원문과 정정 내역 |
| 공고 상태나 시작·종료일 변경 | `updated` | 저장한 일정 수정 여부 |
| 일정은 같고 접수 전에서 기간 안으로 진입 | `opened` | 지금 접수할 수 있는지 확인 |
| 상태와 일정에 변화가 없음 | `seen` | 중복 알림 생략 |

> 목록의 최소 보증금과 최소 월세는 서로 다른 주택형의 값일 수 있습니다. 상세 검토에서는 같은 주택형의 두 금액을 함께 대조합니다.

사용자가 공식 URL에서 원문을 확인한 뒤 페이지별로 정리한 JSON을 `replay`에 연결합니다. `watch`는 기본 1시간마다 공고를 확인하고 Slack·Discord·Telegram에 신규 알림을 보냅니다. 오프라인 실행에서는 `--notify slack --dry-run`으로 발송 없이 미리보고, 루프백 웹훅으로 주기적 발송과 중복 방지를 확인했습니다.

[공공데이터포털 API](https://www.data.go.kr/data/15108420/openapi.do) · [목록 처리 코드](../../src/housing_agent/notices.py)

---

## 16A형 신청에 쓸 서류와 일정을 남깁니다

`apply budget-increased --out tmp/briefing`으로 만든 부천상동 v1 브리핑입니다. 아래 금액과 일정은 정정 전 예시이므로 최종 승인할 버전의 조건과 대조해야 합니다.

### 보증금과 월세를 한 표에서 비교하기

| 시나리오 | 보증금 | 월세 | 보증금 변동 | 월세 변동 |
| --- | --- | --- | --- | --- |
| 기본 | 43,844,000원 | 182,680원 | 0원 | 0원 |
| 최대 증액 | 64,844,000원 | 77,680원 | +21,000,000원 | -105,000원 |
| 최대 감액 | 17,844,000원 | 258,513원 | -26,000,000원 | +75,833원 |
| 예산 추천 | 27,844,000원 | 229,346원 | -16,000,000원 | +46,666원 |

5쪽 기준으로 100만 원씩 전환하고 증액은 연 6.0%, 감액은 연 3.5%를 적용합니다. 예산 추천안은 1,600만 원 × 3.5% ÷ 12의 원 미만을 버려 매월 46,666원을 더 냅니다. 월세 한도 23만 원까지 654원이 남습니다.

### 자연어 견적과 공고 Q&A

`ask --offline`에 “보증금 3천만 원으로 낮추면 월세 얼마야?”를 입력하면 보증금 29,844,000원과 월세 223,513원을 계산합니다. “제출서류 알려줘”는 공고 16쪽을 인용합니다. [실행 기록](../traces/assistant-messenger/ask.json)

### 제출서류 체크리스트 발췌 · 16쪽

- [ ] 발급·제출 조건: 공고일 2026-12-07 이후 발급분, 온라인 MY서비스 또는 등기우편 제출 (16쪽)
- [ ] 주민등록표등본 (16쪽)
- [ ] 가족관계증명서(상세) (16쪽)
- [ ] 소득·재직 증빙서류(소득 있는 청년) (16쪽)
- [ ] 주택청약종합저축 가입사실증명서(입주 전, 9쪽 연계) (16쪽)

### 캘린더로 옮긴 인터넷 접수기간 · 15쪽

```text
DTSTART:20261221T010000Z
DTEND:20261223T070000Z
SUMMARY:부천상동 행복주택 인터넷 접수기간
```

RFC 5545 형식의 `schedule.ics`에서 발췌했습니다. 한국 시각으로 2026년 12월 21일 10시부터 23일 16시까지입니다. 파일에는 서류제출대상자 발표, 서류접수기간, 당첨자 발표도 담았습니다.

[신청 브리핑 원본](../traces/standard-7/briefing/briefing.md) · [일정 4건 다운로드](../traces/standard-7/briefing/schedule.ics)

---

## 거절한 집을 기억하고 다른 후보를 찾습니다

부천과 광명을 함께 보는 가상 신청자는 넓은 집을 선호했지만 부천 26A형의 보증금이 부담스러웠습니다. 예산이 늘어난 뒤 이 거절이 다음 추천에 어떤 영향을 주는지 실모델로 확인했습니다.

### 두 공고에 같은 프로필을 적용한 결과

| 시점 | 부천상동 | 광명시흥 데모 |
| --- | --- | --- |
| 첫 제안 | 26A · 보증금 67,096,000원 | 26A1 · 보증금 48,000,000원 |
| 사용자 응답 | “26A 보증금 부담”으로 거절 | 기존 제안 유지 |
| 예산 변경 후 | **16A · 43,844,000원** | **26A1 · 변경 없음** |

> 부천의 새 후보는 거절한 집보다 보증금이 23,252,000원 낮습니다. 광명에서는 같은 주택형을 다시 알리지 않았습니다.

### 선호와 거절을 적용하는 순서

1. `preferred_regions`에 지정한 지역 중 하나에 속하고 예산과 자격 조건을 통과한 후보를 모읍니다.
2. 개인정보를 정제한 `rejection_history`에서 공고 ID와 주택형을 함께 봅니다. 거절하지 않은 후보를 우선하고, 모두 거절했을 때만 기존 후보를 다시 고려합니다.
3. `preference_priority`로 보증금 최소화(`min_deposit`), 월세 최소화(`min_rent`), 면적 최대화(`max_area`) 중 원하는 기준을 적용합니다.

### 공고마다 다른 표와 페이지 처리

월평균소득이 0원이면 대학생 계층 임대조건을 찾습니다. 부천 예제에서는 4쪽입니다. 해당 표가 없으면 `clarify`로 멈춥니다. 소득 자체를 모르는 경우에도 먼저 확인을 요청합니다.

페이지 본문으로 임대조건·자격·일정·전환·서류를 구분하고 `26A1`, `36B` 같은 코드도 읽습니다. 광명 예제에서는 10·12·18·22·25쪽을 열람했습니다. 여러 공고가 동시에 제안되면 `apply <이벤트_ID> --notice <공고_ID>`로 선택한 뒤 신청서별로 `approve`합니다.

[개인화·다중 공고 실행 기록](../traces/personalization-multi/traces.md) · [도구 호출 원문](../traces/personalization-multi/traces.json)

---

## 사용자가 확인한 버전만 모의 접수합니다

`apply`는 신청 의사를 받아 검토용 초안과 ID를 만듭니다. 단지·공급 계층·금액·접수기간을 확인한 사용자가 `approve`에 해당 ID를 넘겨야 전송을 시작합니다. 접수 전에는 초안까지 준비할 수 있습니다.

```mermaid
stateDiagram-v2
    [*] --> awaiting_approval: apply
    awaiting_approval --> rejected: reject
    awaiting_approval --> superseded: 신청 내용 변경
    awaiting_approval --> submission_pending: approve
    submission_pending --> submission_pending: 응답 유실 후 재시도
    submission_pending --> submitted: MOCK 접수번호 확인
    submitted --> submitted: 반복 승인
```

`chat --offline`에서는 “승인해줘”로 신청서·공고 버전·접수 기간을 확인하고, 같은 대화의 다음 입력 “승인 확인”으로 모의 접수를 확정합니다. [대화 기록](../traces/assistant-messenger/chat.txt)

### 정정과 통신 장애에 대응하는 방법

- **정정** · 유효한 신청 내용이 바뀐 공고의 미승인 초안만 무효화합니다. 이전 버전 승인이나 접수기간 밖의 최초 승인은 차단합니다.
- **응답 유실** · SQLite에 `submission_pending`을 먼저 저장하고 루프백 서버에 전송합니다. 같은 ID와 내용으로 재시도하면 서버가 같은 `MOCK-` 번호를 반환합니다.

### 모델과 사용자 입력을 다루는 경계

| 경로 | 보호 장치 |
| --- | --- |
| 모델 판단 근거와 거절 사유 | 출력 경로 전반에서 탐지한 개인정보를 `[비공개]`로 가립니다. 거절 문구는 명령으로 실행하지 않습니다. |
| 인젝션·외부 URL·공식 판정 사칭 | 금지 패턴을 탐지하면 원문을 버리고 안전한 대체 문구를 사용합니다. |
| `housing_type` | ASCII 코드 허용 목록과 선택적 ‘형’ 접미사를 검사하고 실제 후보와 대조합니다. |
| `status` · `history` | 진행 상태와 이력을 보여 주되 별칭·자격 원값·거절 이유는 제외합니다. |

[승인 워크플로](../../src/housing_agent/workflow.py) · [로컬 모의 서버](../../src/housing_agent/mock_server.py) · [상태 출력 예시](../traces/standard-7/status.txt)

---

## 이벤트 10건에서 실모델 검토 7회를 추적했습니다

OpenRouter의 `nvidia/nemotron-3.5-lightning:free`를 가상 프로필로 실행했습니다. 검토 횟수는 공고별 에이전트 실행 단위입니다. 한 이벤트에서 두 공고를 검토하면 두 번으로 셉니다.

### 표준 시나리오 · standard-7

| 이벤트 ID | 결과 | 검토 | 관찰한 동작 |
| --- | --- | --- | --- |
| `published-v1` | silent | 0 | 기본 보증금이 한도 초과 |
| `budget-increased` | propose | 1 | 중복 재생 1회 · 정정 후 superseded |
| `correction-v2` | propose | 1 | 일정 재검토 요청 · rejected |
| `income-unknown` | clarify | 0 | 월평균소득 확인 요청 |
| `income-restored` | propose | 1 | 승인 후 submitted |
| `savings-proof-unavailable` | silent | 0 | 청약저축 증명 불가 |
| `after-close` | silent | 0 | 마감 경과 · closed |

`duplicate`는 기존 이벤트의 중복 횟수에 반영됩니다. 정정과 소득 복구 실행에서 `pii_masked`가 기록됐고, 소득 복구 후 발급된 모의 접수번호는 **MOCK-C0648D134F04**입니다.

### 개인화 시나리오 · personalization-multi

| 이벤트 ID | 검토 | 공고별 결과 |
| --- | --- | --- |
| `published-v1` | 1 | 부천 26A 제안 후 거절 |
| `published-gwangmyeong-v1` | 1 | 광명 26A1 제안 · 근거 10, 12, 18, 22, 25쪽 |
| `bump-budget-multi` | 2 | 부천 16A propose · 광명 26A1 unchanged |

### 실행 시간과 토큰 사용량

표준 3회는 91,111ms·85,003토큰, 개인화 4회는 141,480ms·55,969토큰이었습니다. `trace`와 `export-traces`에서 `model_id`, `duration_ms`, `token_usage`, `run_id`를 확인합니다. LangSmith를 켜면 프로젝트와 실행 ID를 외부 추적 참조에 남깁니다.

[표준 7건](../traces/standard-7/traces.md) · [표준 JSON](../traces/standard-7/traces.json) · [개인화 3건](../traces/personalization-multi/traces.md) · [개인화 JSON](../traces/personalization-multi/traces.json)

---

## 같은 이벤트를 두 가지 방식으로 재현합니다

Python 3.12와 uv를 준비하고 저장소 루트에서 모드별로 새 DB 경로를 사용합니다.

### 01　설치와 로컬 검증

```sh
uv sync --locked
uv run pytest -q
```

기준 커밋에서 208건이 통과했습니다. 스크립트 응답으로 Deep Agents의 도구 실행을 확인하고 로컬 HTTP 서버로 응답 유실과 재시도, 오래된 승인 차단을 검증합니다.

### 02　키 없이 제안과 모의 접수 확인

첫 터미널에서 `uv run housing-agent serve-mock`을 실행합니다. 두 번째 터미널에서 다음 명령을 실행하고 마지막 두 줄의 ID는 초안에 표시된 값으로 바꿉니다.

```sh
uv run housing-agent --db .demo.sqlite replay examples/events/01-published.json --offline
uv run housing-agent --db .demo.sqlite replay examples/events/02-budget.json --offline
uv run housing-agent --db .demo.sqlite apply budget-increased --out tmp/briefing
uv run housing-agent --db .demo.sqlite approve <신청서_ID>
uv run housing-agent --db .demo.sqlite approve <신청서_ID>
```

첫 이벤트는 `silent`, 다음은 16A형 `propose`입니다. 같은 ID를 두 번 승인해 접수번호가 같은지 확인합니다. 실공고 목록의 스냅샷도 키 없이 조회할 수 있습니다.

```sh
uv run housing-agent --db .demo.sqlite fetch-notices --offline --as-of 2026-12-12
```

### 03　OpenRouter로 실제 도구 호출 추적

로컬 `.env`에 `OPENROUTER_API_KEY`를 설정하고 아래 모델을 지정합니다. 가상 프로필만 사용합니다. 실모델의 출력 문구와 토큰 수는 실행마다 달라질 수 있습니다.

```sh
export HOUSING_AGENT_MODEL=openrouter:nvidia/nemotron-3.5-lightning:free
uv run housing-agent --db .openrouter.sqlite replay examples/events/01-published.json
uv run housing-agent --db .openrouter.sqlite replay examples/events/02-budget.json
uv run housing-agent --db .openrouter.sqlite trace budget-increased
uv run housing-agent --db .openrouter.sqlite export-traces --out tmp/traces
```

[자연어 CLI와 메신저 실행 기록](../traces/assistant-messenger/README.md) · [전체 재현 절차와 실공고 API 설정](../../README.md) · [7개 이벤트 검증 시나리오](../mvp.md)

---

## 직접 만든 범위와 아직 남은 한계

Team Devyne는 2026년 12월 11일 첫 커밋 `487efba`부터 15일 최초 제출 범위 `5edc3f5`까지 프로젝트 코드를 새로 작성했습니다. 이 개정판은 #24 자연어 CLI와 #25 메신저 알림, #29 양방향 봇과 온라인 공고 질의를 포함한 19일 검증 기준 `c496441`을 반영합니다. 이전 프로젝트에서 가져온 코드는 없습니다.

### 신규 구현과 외부 자료

| 구분 | 범위 |
| --- | --- |
| 신규 구현 100% | `src/housing_agent/*.py` 11개 파일 4,601줄(`wc -l` 기준)에 공고 수집·검토·산출물·승인·모의 서버·CLI·봇 구현 |
| 신규 테스트 | `tests/*.py` 2개 파일 4,266줄(`wc -l` 기준) · 도구 실행, 예산, 정정, 승인, 입력 보호 등 |
| 공개 소프트웨어 | Python, uv, SQLite, Pydantic v2, pytest, deepagents, LangChain, langchain-openai, langchain-openrouter |
| 외부 자료와 서비스 | 마이홈포털 HWSPR02, LH 부천시 공고 PDF 발췌문, OpenRouter 모델 호출. OpenAI와 LangSmith는 선택 연동 |

### 실모델이 금액 단위를 잘못 읽은 사례

> 정정 이벤트에서 모델은 가상 프로필의 총자산 65,000,000원(6,500만 원)을 “65억원”으로 썼습니다. 실제 입력의 100배입니다.

[표준 기록 29행](../traces/standard-7/traces.md#L29)의 `agent_review.reason`에서 확인할 수 있습니다. 개인정보 필터는 금액의 의미까지 검증하지 못합니다. 제안에 쓰는 `report["reason"]`과 `application`은 Python이 공고에서 확정한 값으로 채웁니다. 이 사례의 16A형 기본 보증금은 43,844,000원, 월세는 182,680원입니다.

### 현재 제약과 다음 개발 순서

1. **원문 처리** · 현재는 페이지별 정리 JSON을 사용합니다. PDF 바이너리에서 표를 추출하고 원문 쪽수와 금액을 대조하는 검증부터 추가할 계획입니다.
2. **접수 경계** · 본인 인증·전자서명·CAPTCHA가 필요한 LH 실접수는 공식 URL로 안내합니다. 로컬 모의 접수만 지원하며 공식 절차 확인 후 연동 가능성을 검토합니다.
3. **공급 유형** · 미혼·무자녀 1인 청년 일반공급만 다룹니다. 다른 계층은 별도 자격표와 회귀 사례를 확보한 뒤 확대할 계획입니다.

[LH 공개 원문](https://apply.lh.or.kr/lhapply/lhFile.do?fileid=69792081) · [검증 기준 커밋](https://github.com/devDevyne/housing-agent/commit/c496441) · [가상 입력과 검토 결과](../traces/standard-7/traces.json)
