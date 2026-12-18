# 행복주택 신청 도우미 MVP

LH 행복주택 청년 공고를 저장해 두고, 사용자에게 맞는 주택형이 생기면 신청을 제안하는 퍼스널 에이전트다. 사용자가 신청을 원하면 검토용 신청서를 만들고, 최종 승인 후 로컬 모의 접수 서버에 제출해 접수번호를 돌려준다.

## 1. 사용자와 사용 장면

사용자는 이사할 지역과 임대 예산을 정해 둔 1인 청년 신청자다. 새 공고가 나오거나 희망 조건이 바뀔 때마다 임대조건과 신청 요건을 다시 대조하는 수고를 줄인다. 같은 공고라도 **프로필이 바뀌면 다시 검토**한다.

기본 시나리오에서 부천시를 희망하는 가상 신청자의 보증금 상한은 **4,000만 원**, 월세 상한은 **23만 원**이다. 부천상동 행복주택 16A형의 기본 보증금이 **43,844,000원**이고 월 임대료가 **182,680원**이므로 첫 검토에서는 제안을 생략한다. 이후 사용자가 보증금 상한을 **5,000만 원**으로 올리면 같은 공고를 다시 검토해 16A형을 제안한다. [공고 예제](../examples/notice/original.json) · [가상 프로필](../examples/profile.json)

```mermaid
flowchart TD
    Event["신규 공고 · 공고 정정 · 프로필 변경"] --> Replay["이벤트 확인 및 최신 공고·프로필 조회"]
    Replay --> Check{"일정·선호·자격 정보 사전 검토"}
    Check -->|"조건 불일치 또는 마감"| Silent["제안을 생략하고 사유 기록"]
    Check -->|"확인 필요"| Hold["확인할 정보나 보류 사유 표시"]
    Check -->|"후보 있음"| Agent["Deep Agents가 공고 페이지와 프로필 조회"]
    Agent --> Verify{"후보 주택형과 실제 조회 근거 검증"}
    Verify -->|"제안 검증 통과"| Offer["신청 제안"]
    Verify -->|"추가 확인 필요"| Hold
    Verify -->|"제안 생략"| Silent
    Offer -->|"사용자가 신청 희망"| Draft["검토용 신청서 생성"]
    Draft -->|"거절"| Reject["거절 사유 기록"]
    Draft -->|"현재 신청서를 최종 승인"| Submit["로컬 모의 서버에 제출"]
    Submit --> Receipt["모의 접수번호 저장·표시"]
```

## 2. 입력과 판단 결과

| 입력 | 담는 정보 |
| --- | --- |
| 공고 | 공고 ID, 버전, 출처 URL, PDF 페이지 번호가 붙은 정리 텍스트 |
| 사용자 선호 | 희망 지역(`preferred_region` 또는 `preferred_regions`, `replay`·`fetch-notices` 복수 지역 지원), 보증금·월세 상한, 최소 주택형, 선택 기준(`preference_priority`: `min_deposit`·`min_rent`·`max_area`) |
| 사전 검토 정보 | 출생일, 무주택·혼인 여부, 가구원 수, 자녀 여부, 월평균소득, 총자산, 자동차가액, 청약저축 가입 증명 가능 여부 |
| 이벤트 | 이벤트 ID와 시각, 유형, 공고 파일 경로 또는 변경할 프로필 항목 |

이벤트 유형은 `notice.published`(신규 공고), `notice.corrected`(정정), `profile.updated`(프로필 변경)다. 첫 이벤트에서 초기 프로필을 읽고, 이후에는 SQLite에 저장된 프로필과 공고를 사용한다. 예제는 KST 시각을 이벤트에 담아 접수기간 판단을 재현한다. [이벤트 예제](../examples/events) · [입력 모델과 규칙](../src/housing_agent/domain.py)

| 결과 | 사용자에게 표시되는 내용 |
| --- | --- |
| `silent` | 새 신청 제안을 표시하지 않는다. 실행 기록에서 조건 불일치나 접수 마감 등의 사유를 확인할 수 있다. |
| `clarify` | 월평균소득처럼 빠진 정보나 확인이 필요한 공고 근거를 표시한다. 사용자가 프로필을 갱신하면 다시 평가할 수 있다. |
| `propose` | 단지, 주택형, 기본 보증금·월세, 출처 URL, 근거 페이지와 실전 산출물(제출서류 체크리스트·전환보증금 비교·일정 브리핑)을 표시한다. 사용자가 신청을 희망하면 검토용 신청서를 생성한다. 다중 공고 상태의 `profile.updated` 이벤트는 각 공고별 결과(`notice_results`)를 비교해 적합한 공고(`proposed_notice_ids`)만 제안하고 나머지는 `silent` 등으로 분리해 돌려준다. |

이벤트 처리 자체의 상태도 확인할 수 있다. `duplicate`는 동일 이벤트를 이미 처리했음을, `unchanged`는 유효한 제안 내용이 그대로임을, `waiting_for_notice`는 아직 공고가 없음을 뜻한다.

## 3. 에이전트와 백엔드의 책임

| 구성 | 역할 | 코드 |
| --- | --- | --- |
| CLI | 이벤트 재생, 신청 의사, 승인·거절, 상태·이력 조회(`status`/`history`), 실행 기록 조회·일괄 내보내기(`export-traces`), 실공고 알림 조회(`fetch-notices`), 모의 서버 시작을 제공한다. | [cli.py](../src/housing_agent/cli.py) |
| 실공고 수집 | 마이홈포털 `HWSPR02` OpenAPI(실호출) 또는 로컬 JSON 스냅샷(`--offline`)에서 공고를 조회해 복수 지역·조건 필터링과 `seen_notices` 중복 알림 억제·개시일(`opened`) 재알림을 수행한다. | [notices.py](../src/housing_agent/notices.py) |
| 실전 청약 산출물 | 제안 주택형에 대해 공고 근거 기반 제출서류 체크리스트, 보증금↔월세 전환 비교, 일정 브리핑과 `briefing.md`·`schedule.ics` 내보내기를 생성한다. | [artifacts.py](../src/housing_agent/artifacts.py) |
| 사전 검토 | 페이지 내용 패턴으로 역할(단지·기본/대학생 임대조건·자격·일정·전환·서류)을 자동 탐지해 다양한 주택형 코드(`16A`, `26A1`, `26A-1`, `36B` 등)와 금액·날짜를 읽고 접수기간과 프로필을 대조한다. 명확한 불일치와 누락은 모델 호출 전에 처리한다. | [domain.py](../src/housing_agent/domain.py) · [review.py](../src/housing_agent/review.py) |
| Deep Agents | 공고와 프로필을 조회해 제안·확인 필요·생략 여부, 후보 주택형, 근거 페이지를 반환한다. OpenRouter 연결에서는 구조화된 결과도 도구 호출로 받는다. | [review.py](../src/housing_agent/review.py) |
| 제출 워크플로 | 이벤트와 신청서 상태를 저장하고, 검토된 신청서에 전달된 승인을 확인한 뒤 로컬 서버로 제출한다. | [workflow.py](../src/housing_agent/workflow.py) |
| 모의 접수 서버 | `POST /applications`를 받아 신청서 ID를 기준으로 `MOCK-` 접수번호를 발급한다. | [mock_server.py](../src/housing_agent/mock_server.py) |

Deep Agents에는 세 가지 조회 도구를 제공한다.

- `search_notice(keyword)`는 키워드가 포함된 공고 페이지 번호를 찾는다.
- `read_notice_page(page)`는 한 페이지의 정리 텍스트를 읽고 페이지 번호와 조회 성공 여부를 기록한다.
- `read_profile()`은 희망 조건과 사전 검토 정보를 읽는다. 신청자 별칭은 이 도구의 반환값에서 제외한다. 이전에 거절한 초안은 PII 없는 `rejection_history`(정제된 거절 사유 포함, 신뢰할 수 없는 데이터)로 함께 반환하며, 거절되지 않은 적합 후보를 우선 제안하되 모두 거절된 경우에만 재제안한다.

백엔드는 에이전트가 고른 주택형이 사전 검토를 통과했고 공고 본문에서 탐지한 필수 역할 페이지를 실제로 조회했는지 확인한다. `16A형`, `26A1형` 같은 표기는 `16A`, `26A1`로 정리하며, 사용자에게 보여주는 금액과 일정은 공고 데이터에서 채운다. 또한 에이전트 판단 근거(`agent_review.reason`)는 전 경로 PII 마스킹 및 인젝션·URL·금지 주장 출력 안전 필터링을 거쳐 보존되며, 신청서 제출은 CLI에서 승인한 뒤에 실행된다.

## 4. 승인, 정정, 재시도

```mermaid
stateDiagram-v2
    state "승인 대기" as Awaiting
    state "거절" as Rejected
    state "이전 초안 무효" as Superseded
    state "접수 확인 대기" as Pending
    state "접수 완료" as Submitted

    [*] --> Awaiting: 신청 희망
    Awaiting --> Rejected: 사용자 거절
    Awaiting --> Superseded: 재검토로 유효한 신청 내용 변경
    Awaiting --> Pending: 현재 신청서를 최종 승인
    Pending --> Pending: 응답 확인 실패 후 같은 ID로 재시도
    Pending --> Submitted: 모의 접수번호 확인
    Submitted --> Submitted: 반복 승인 시 같은 접수번호 반환
```

- **신청 의사와 승인이 분리된다.** `apply <이벤트_ID> [--notice <공고_ID>]`는 공고별 검토용 신청서를 생성한다(여러 공고가 동시에 제안된 이벤트는 `--notice`로 대상을 선택). 사용자가 별칭, 단지, 주택형, 공급 계층, 비용과 접수기간을 확인한 뒤 `approve <신청서_ID>`를 실행하면 공고별로 독립 제출한다. `--out <디렉터리>`를 함께 주면 제출서류 체크리스트·전환보증금 비교·일정 브리핑이 담긴 `briefing.md`와 `schedule.ics`를 저장한다.
- **새 버전은 공고별로 독립 재검토한다.** 정정이나 프로필 변경으로 특정 공고의 유효한 신청 내용이 달라지면 해당 공고의 미승인 초안만 `superseded`가 되며 다른 공고의 초안·접수 상태는 유지된다. 오래된 초안을 승인하거나 접수기간 밖에서 처음 승인하면 오류를 반환한다.
- **중복 이벤트와 중복 접수는 별도로 제어한다.** 같은 ID와 내용의 이벤트는 중복 횟수만 늘린다. 같은 이벤트 ID에 다른 내용이 들어오면 오류를 반환한다. 접수 서버는 신청서 ID와 요청 내용을 저장하고, 같은 ID와 내용으로 재시도하면 기존 접수번호를 돌려준다.
- **수신 확인 전에 응답이 끊기면 승인 상태를 보존한다.** 워크플로가 `submission_pending`을 먼저 저장한다. 다음 승인 명령에서 같은 요청을 다시 보내고, 서버의 접수번호를 받으면 `submitted`로 확정한다.

상태 DB의 `state`에는 최신 프로필과 시뮬레이션 시각, `notices`에는 다중 공고별 최신 본문·이벤트·검토 결과, `events`에는 입력·검토 결과·중복 횟수, `drafts`에는 `(event_id, notice_id)` 단위의 신청서와 승인·접수 상태를 저장한다(기존 단일 공고 DB는 트랜잭션 시작 시 자동 마이그레이션). 모의 서버는 별도 DB의 `receipts`에 요청별 접수번호를 저장한다. `trace <이벤트_ID>`로 단건 기록을 확인하고, `export-traces [--out <디렉터리>]`로 전체 실행 기록을 제출용 `traces.json` 및 요약 `traces.md`로 내보낼 수 있다.

`status [--json]`은 희망 조건과 미확인 항목의 이름, 마지막 재생 시각 기준 공고별 접수 상태, 신청서 상태별 건수와 다음 명령을 보여 준다. `history [--limit N] [--json]`은 이벤트와 신청서를 생성 순서로 보여 주며 양수 `--limit`은 각 목록의 최근 N건에 적용된다. 두 명령 모두 기본 출력은 텍스트이며 신청자 별칭, 자격 정보 원본 및 거절 사유는 제외한다.

실행 기록의 `metadata`는 `model_id`, `duration_ms`, `token_usage`, `run_id`, `external_trace`를 담는다. 오프라인 또는 사전 검토에서 판단이 끝난 경우 실행 시간만 기록하며, 기존 기록에 메타데이터가 없으면 추적 응답에 `null`을 반환한다. 다중 공고 검토는 시간과 토큰을 합산하고 모델 ID, 실행 ID 및 외부 추적 참조를 중복 없는 목록으로 집계한다. `LANGSMITH_TRACING` 또는 `LANGCHAIN_TRACING_V2`가 `1`, `true`, `yes`이면 모델 호출의 LangSmith 참조를 기록한다. 프로젝트는 `LANGSMITH_PROJECT`, `LANGCHAIN_PROJECT`, `default` 순으로 결정한다.

## 5. 재현 방법과 검증 사례

저장소 루트에서 [README 실행 절차](../README.md#실행하기)를 따른다. API 키 없이 데모를 재생할 때는 `replay`에 `--offline`을 붙인다. 이 경우 로컬 예제 규칙이 후보를 선택하고 결과의 `agent_invoked`가 `false`로 표시된다. OpenRouter 실호출은 [.env.example](../.env.example)을 참고해 `.env`를 설정한 뒤 [OpenRouter 실행 절차](../README.md#openrouter-무료-모델-테스트)를 따른다. 실모델 호출에 LangSmith 추적을 함께 남기려면 `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT=housing-agent`를 추가로 설정한다. 처음부터 비교하려면 실행마다 새 상태 DB 경로를 사용한다.

| 사례 | 재현 및 기대 결과 |
| --- | --- |
| 예산 변경 (`01`→`02`) | `01-published.json`에서 `silent`를 확인한 뒤 `02-budget.json`에서 같은 공고가 16A형을 제안하는지 확인한다. |
| 중복 이벤트·중복 승인 | 같은 이벤트를 다시 재생하면 `duplicate`가 나오고, 같은 신청서를 두 번 승인하면 같은 접수번호가 반환된다. |
| 정정·거절 (`03`) | 접수 전에 초안을 만든 후 `03-correction.json`을 재생한다. 이전 초안은 `superseded`가 되고, `apply correction-v2` 후 `reject`하면 사유가 기록되며 접수번호가 발급되지 않는다. |
| 정보 부족 (`04`) | 제안이 나온 상태에서 `04-missing.json`을 재생한다. 월평균소득 확인이 필요하다는 결과(`clarify`)와 함께 제안을 보류한다. |
| 복구 후 정상 접수 (`05`) | `05-income-restored.json`으로 소득 복구 시 16A형 재제안이 나오고, `apply income-restored` 후 `approve`하면 `MOCK-` 접수번호가 반환된다. |
| 자격 미달 침묵 (`06`) | `06-savings-unavailable.json`을 재생하면 청약저축 가입 증명 불가로 `silent`를 반환한다. |
| 마감 경과 전환 (`07`) | `07-after-close.json`은 공고 내용 변경이 없더라도 마감 시각 통과를 감지해 `silent`(`closed`, 15쪽 근거)로 전환한다. |
| 제출용 아티팩트 export | `export-traces --out tmp/traces`로 전체 실행 기록을 `traces.json`과 `traces.md`로 저장해 제출 근거로 활용할 수 있다. |
| 응답 유실 재시도 | 자동 테스트는 서버가 접수를 저장한 후 응답이 유실되는 상황을 재현한다. 재시도 후 서버의 접수 레코드가 한 건인지 확인한다. |

OpenRouter의 `nvidia/nemotron-3.5-lightning:free`를 실제 호출해 가상 프로필과 공고의 3·4·8·9·15쪽을 조회하고, 16A형 제안에서 모의 접수까지 확인했다. 자동 테스트는 `uv run --locked pytest -q`로 실행한다. 모델 연결 테스트는 응답을 스크립트로 제공하므로 테스트 실행 자체에는 API 키가 필요 없다. [자동 테스트](../tests/test_mvp.py)

## 6. 현재 범위

- `fetch-notices`는 공공데이터포털 마이홈포털 `HWSPR02` 목록과 [오프라인 스냅샷](../examples/api/myhome_notices.json)을 사용해 **지역·공급유형·최소 보증금/월세·일정 기준 1차 공고 탐색 및 신규 알림 중복 억제**를 수행한다. 세부 주택형·소득·자산 자격 검토는 공고 원문 URL 확인 후 `replay` 워크플로로 이어진다.
- 상태 DB 하나가 **신청자 프로필 한 명, 여러 공고(`notices`)의 버전·검토 이력과 공고별 독립 초안·접수, 그리고 확인한 API 공고(`seen_notices`) 목록**을 관리한다. 입력은 로컬 이벤트와 페이지 번호가 붙은 정리 텍스트(페이지 내용 기반 역할 자동 탐지), 그리고 `HWSPR02` 공고 목록이다.
- 사전 검토는 **미혼·무자녀 1인 청년** 범위에 한정된다. 소득이 있으면 기본 임대조건 표, 월평균소득 0원이면 대학생 계층 임대조건 표가 있을 때만 제안하고 없으면 `clarify`한다. 지역은 희망 지역 선호로 사용하며, 판정은 입력된 프로필과 대상 공고의 비교 결과다.
- 공고 자료의 바탕은 [LH 공개 PDF](https://apply.lh.or.kr/lhapply/lhFile.do?fileid=69791421)다. 정정 예제의 변경 일정과 신청자 프로필은 가상이며, 제출 대상으로 연결된 시스템은 루프백의 모의 접수 서버다. 실제 LH 접수와 자격 심사는 LH 공식 절차에 따른다.
- 실호출 시 모델은 도구로 가상 프로필의 검토 항목을 읽는다. 이 저장소의 실호출·데모에 사용하는 데이터는 가상 신청자 기준이며, API 키는 Git에서 제외된 `.env`로 설정한다.

### 공고 알림 전송 경계

- [channels.py](../src/housing_agent/channels.py)는 Slack·Discord 웹훅(`HOUSING_AGENT_SLACK_WEBHOOK_URL`, `HOUSING_AGENT_DISCORD_WEBHOOK_URL`)과 Telegram 봇(`HOUSING_AGENT_TELEGRAM_BOT_TOKEN`, `HOUSING_AGENT_TELEGRAM_CHAT_ID`, 선택 사항 `HOUSING_AGENT_TELEGRAM_API_BASE_URL`, 기본 `https://api.telegram.org`)으로 단방향 전송한다. 각 서비스의 지정 HTTPS 주소와 테스트용 HTTP 루프백만 허용하고 리디렉션을 거부한다.
- 신규·정정·접수개시·변경 공고의 공개 정보와 `housing-agent ask` 안내만 묶어서 보낸다. 프로필은 로컬 필터에만 사용한다. 채널 결과에는 상태만 남긴다.
- `fetch-notices`와 `watch`는 같은 DB의 `seen_notices`를 공유한다. `--dry-run`은 읽기 전용으로 DB나 테이블을 생성하거나 변경하지 않는다. `--notify`는 HTTP 전송 전에 SQLite 연결을 닫고, 한 채널 이상 성공하거나 알림이 없을 때만 짧은 트랜잭션으로 확인 기록을 추가 또는 갱신한다. 조회가 겹치거나 전송 후 저장 전에 중단되면 중복 발송될 수 있다.
- cron·launchd에서는 프로젝트 루트에서 `uv run housing-agent watch --db tmp/live.sqlite --once --notify all`을 실행한다. 상시 실행은 `--once`를 빼고 기본 3600초마다 조회한다. 오류가 발생하면 다음 주기에 재시도한다.
