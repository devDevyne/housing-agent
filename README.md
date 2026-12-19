# 행복주택 신청 도우미

LH 행복주택 청년 공고가 들어오면 공고 원문과 신청자의 조건을 확인합니다. 맞는 주택형을 제안하고, 신청 의사를 받으면 작성된 신청서를 보여줍니다. 사용자가 그 버전의 제출을 승인하면 로컬 서버로 신청서를 보내고 **모의 접수번호**를 표시합니다.

[MVP 설계 문서](docs/mvp.md)에서 에이전트의 판단 흐름, 승인 상태, 재시도 방식과 검증 사례를 볼 수 있습니다.

## 해커톤 제출물

기준 커밋 `c496441`에서 테스트 208건을 통과했습니다. 영상 후반부에서는 자연어 견적, 중복 알림 방지, 세 메신저의 상태 조회, Slack 공고 질의와 2단계 모의 접수를 보여 줍니다. [봇 응답 기록](docs/traces/assistant-messenger/bots.json)은 루프백 서버와 모의 모델로 생성했습니다.

2026 LangChain Personal Agent Hackathon · Team Devyne

[제출 보고서 PDF](docs/submission/housing-agent-submission.pdf) · [Markdown 원본](docs/submission/housing-agent-submission.md) · [데모 영상](docs/submission/demo.mp4) · [실행 기록과 신청 브리핑](docs/traces/)

[자연어 견적·공고 Q&A·2단계 승인·주기적 알림·양방향 봇 실행 기록](docs/traces/assistant-messenger/README.md)

## 실행하기

Python 3.12와 uv가 필요합니다. 저장소 루트에서 실행합니다.

```sh
uv sync --locked
```

첫 번째 터미널에서 모의 접수 서버를 시작합니다.

```sh
uv run housing-agent serve-mock
```

두 번째 터미널에서 공고를 받은 뒤 보증금 상한이 바뀐 이벤트를 재생합니다.

```sh
uv run housing-agent replay examples/events/01-published.json --offline
uv run housing-agent replay examples/events/02-budget.json --offline
uv run housing-agent apply budget-increased --out tmp/briefing
```

첫 이벤트는 보증금 한도 때문에 `silent`로 끝납니다. 다음 이벤트에서는 부천상동 16A형이 `propose`로 표시되며, 공고 근거에 기반한 제출서류 체크리스트·전환보증금 비교·일정 브리핑(`artifacts`)이 함께 생성됩니다. `apply`는 검토할 신청서와 ID를 출력하고, `--out <디렉터리>`를 지정하면 바로 활용할 수 있는 `briefing.md`와 `schedule.ics`(캘린더 파일)를 저장합니다. 내용을 확인한 후 해당 ID로 승인합니다.

```sh
uv run housing-agent approve <신청서_ID>
uv run housing-agent approve <신청서_ID>
uv run housing-agent trace budget-increased
```

같은 신청서를 다시 승인하면 같은 접수번호가 반환됩니다. 서버 응답을 받지 못했을 때도 같은 승인 명령으로 재시도할 수 있습니다. 다른 데모를 실행할 때는 `uv run housing-agent --db <새_DB경로> ...`처럼 새 상태 DB를 선택합니다.

### Deep Agents 모델 실행

OpenAI로 실행하려면 프로젝트 루트의 `.env`에 `HOUSING_AGENT_MODEL=openai:gpt-4.1-mini`와 `OPENAI_API_KEY`를 설정하고, **새 상태 DB**에서 같은 두 이벤트를 `--offline` 옵션 없이 재생합니다. 예산이 범위 밖인 공고는 모델을 호출하기 전에 종료합니다. 두 번째 이벤트는 Deep Agents가 프로필과 공고를 읽고 주택형과 근거 페이지를 반환하며, PII 마스킹 및 인젝션·URL·공식 심사 사칭 차단 필터링을 거친 근거가 `agent_review.reason`과 `traces.md`에 보존됩니다. `trace`에서 실제로 읽은 쪽과 도구 호출을 볼 수 있습니다.

```sh
uv run housing-agent --db .live.sqlite replay examples/events/01-published.json
uv run housing-agent --db .live.sqlite replay examples/events/02-budget.json
uv run housing-agent --db .live.sqlite trace budget-increased
```

`--offline`은 모델 키 없이 제출 흐름을 확인하는 모드입니다. 로컬 예제 규칙으로 후보를 선택하고 모델 호출 여부를 `agent_invoked: false`로 출력합니다.

### OpenRouter 무료 모델 테스트

[OpenRouter API 키](https://openrouter.ai/settings/keys)를 발급하고 가상 신청자 프로필로 테스트합니다. 예제는 도구 호출을 지원하는 [Nemotron 3.5 Lightning 무료 모델](https://openrouter.ai/nvidia/nemotron-3.5-lightning:free)을 지정합니다. Deep Agents는 근거 조회와 구조화된 검토 결과에 도구 호출을 사용합니다.

`.env`가 없다면 프로젝트 루트에서 `cp .env.example .env`를 실행합니다. `.env`의 `OPENROUTER_API_KEY=` 오른쪽에 키를 입력합니다. `.env`는 Git에서 제외되고, 빈 값이 들어 있는 `.env.example`은 저장소에 포함됩니다.

```dotenv
HOUSING_AGENT_MODEL=openrouter:nvidia/nemotron-3.5-lightning:free
OPENROUTER_API_KEY=
```

CLI는 현재 폴더의 `.env`를 자동으로 읽습니다. 모델 선택 우선순위는 `--model`, 셸 환경 변수, `.env` 순서입니다. API 키도 이미 셸에서 설정한 값이 있으면 그 값을 사용합니다.

```sh
uv sync --locked
uv run housing-agent --db .openrouter.sqlite replay examples/events/01-published.json
uv run housing-agent --db .openrouter.sqlite replay examples/events/02-budget.json
uv run housing-agent --db .openrouter.sqlite trace budget-increased
```

### LangSmith 선택 연동

실모델(`--offline` 제외) 호출의 단계별 실행 기록을 LangSmith에 함께 남기려면 `.env` 또는 셸 환경 변수에 아래 값을 추가합니다.

```dotenv
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=<LangSmith API 키>
LANGSMITH_PROJECT=housing-agent
```

`--offline` 실행에서는 모델을 호출하지 않으므로 외부 트레이싱 전송 없이 로컬 SQLite에만 실행 기록을 저장합니다.

### 실공고 목록 조회 · 조건 매칭 알림 (`fetch-notices`)

[공공데이터포털 마이홈포털 공공주택 모집공고 조회 API(`HWSPR02`)](https://www.data.go.kr/data/15108420/openapi.do)를 호출해 전국 LH·지방공사 모집공고 중 사용자 조건(희망 지역·공급 유형·보증금/월세 상한·마감 전 일정)에 맞는 신규·정정 공고만 추려 보여줍니다.

- **오프라인 스냅샷 테스트** (`API 키 불필요`):
  ```sh
  uv run housing-agent --db tmp/demo.sqlite fetch-notices --offline --as-of 2026-12-12
  ```
- **실공고 API 호출**: `.env`에 `DATA_GO_KR_SERVICE_KEY=<발급 인증키>`를 입력한 뒤 실행합니다(엔드포인트 기본값 내장, 선택적으로 `DATA_GO_KR_HWSPR02_URL` 지정 가능).
  ```sh
  uv run housing-agent --db tmp/live.sqlite fetch-notices --max-pages 3
  uv run housing-agent --db tmp/live.sqlite fetch-notices --region 하남시 --supply-type all
  ```
- **중복 알림 억제 및 범위**: 상태 DB(`--db`)에 저장된 최신 프로필(`preferred_region`·`preferred_regions` 복수 지역 포함)을 우선 사용하며, 이미 확인한 공고는 `seen_notices` 테이블에 기록해 동일 공고 재알림을 막습니다(`정정공고`/`일정 변경`/`접수 개시(opened)` 시 다시 알림). API 목록은 단지별 최소 보증금·월세 기준 1차 탐색 결과이며, 세부 주택형·자격 검토는 공식 공고 URL 확인 후 `replay` 워크플로로 진행합니다.

### 메신저 알림과 주기 조회

셸 환경 또는 저장소의 `.env`에 사용할 채널만 설정합니다. 셸 값이 우선합니다.

- Slack은 `HOUSING_AGENT_SLACK_WEBHOOK_URL`에 `https://hooks.slack.com/services/...`을 입력합니다.
- Discord는 `HOUSING_AGENT_DISCORD_WEBHOOK_URL`에 `https://discord.com/api/webhooks/...` 또는 `https://discordapp.com/api/webhooks/...`을 입력합니다.
- Telegram은 `HOUSING_AGENT_TELEGRAM_BOT_TOKEN`과 `HOUSING_AGENT_TELEGRAM_CHAT_ID`를 설정합니다. `HOUSING_AGENT_TELEGRAM_API_BASE_URL` 기본값은 `https://api.telegram.org`입니다.

```sh
uv run housing-agent notify-test --channel all --dry-run
uv run housing-agent fetch-notices --offline --as-of 2026-12-12 --notify slack,discord --dry-run
uv run housing-agent watch --db tmp/live.sqlite --interval-seconds 3600 --notify all
uv run housing-agent watch --db tmp/live.sqlite --once --notify telegram
```

`--offline`은 공고 조회만 스냅샷으로 바꿉니다. **발송과 중복 기록을 모두 막으려면 `--dry-run`을 지정하세요.** `notify-test`에서 이 옵션을 빼면 테스트 메시지가 전송됩니다. `--notify`를 생략한 조회는 콘솔에만 출력하고 중복 기록을 저장합니다. `--notify all`은 설정된 채널을 모두 사용합니다.

`watch`는 기본 한 시간 간격으로 실행합니다. cron 또는 launchd에서는 작업 디렉터리를 프로젝트 루트로 지정하고 마지막 예시처럼 `--once`와 같은 DB 경로를 사용하세요. 한 채널이라도 실패하면 단발 실행은 종료 코드 1과 채널별 결과를 반환합니다. 한 곳이라도 성공하면 해당 공고는 모든 채널에서 확인 처리되며, 전부 실패하면 다음 조회에서 재시도합니다.

## 자연어 견적과 공고 질문

예제 이벤트를 재생한 DB에서 공고를 기준으로 계산하거나 근거 페이지를 확인합니다.

```sh
uv run housing-agent ask '보증금 3천만 원으로 낮추면 월세 얼마야?' --offline
uv run housing-agent ask '제출서류 알려줘' --offline
uv run housing-agent chat --offline
```

`chat`에서 “신청할래”로 브리핑을 만들고, “승인해줘”로 신청서와 접수 기간을 확인합니다. 모의 접수는 같은 대화에서 다음 입력으로 “승인 확인”을 보냈을 때 실행됩니다.

## 실행 사례

7개 예제 이벤트(`01`~`07`)로 핵심 판단·승인·거절·마감 흐름을 재현하고 `export-traces`로 제출용 JSON·Markdown 아티팩트를 생성할 수 있습니다.

- `housing-agent status [--json]`은 희망 조건, 확인이 필요한 항목, 공고와 신청서의 상태 및 다음 명령을 보여 줍니다. 알림 조회 이력이 있으면 조회 공고 수도 표시합니다.
- `housing-agent history [--limit N] [--json]`은 이벤트와 신청서 목록을 시간순으로 표시합니다. `--limit`은 양수이며 각 목록의 최근 N건에 적용됩니다. 두 명령의 기본 출력은 텍스트이며 신청자 별칭, 자격 정보 원본, 거절 사유는 출력에서 제외합니다.
- `trace`와 `export-traces`는 모델 ID, 실행 시간(ms), 토큰 사용량, 실행 ID, 외부 추적 참조를 표시합니다. 외부 추적을 활성화한 모델 호출에는 LangSmith 프로젝트와 실행 ID를 기록합니다.

```sh
uv run housing-agent --db .demo.sqlite replay examples/events/01-published.json --offline
uv run housing-agent --db .demo.sqlite replay examples/events/02-budget.json --offline
uv run housing-agent --db .demo.sqlite replay examples/events/02-budget.json --offline
uv run housing-agent --db .demo.sqlite apply budget-increased
uv run housing-agent --db .demo.sqlite replay examples/events/03-correction.json --offline
uv run housing-agent --db .demo.sqlite apply correction-v2
uv run housing-agent --db .demo.sqlite reject <v2_신청서_ID> --reason "일정 재검토 필요"
uv run housing-agent --db .demo.sqlite replay examples/events/04-missing.json --offline
uv run housing-agent --db .demo.sqlite replay examples/events/05-income-restored.json --offline
uv run housing-agent --db .demo.sqlite apply income-restored
uv run housing-agent --db .demo.sqlite approve <소득복구_신청서_ID>
uv run housing-agent --db .demo.sqlite replay examples/events/06-savings-unavailable.json --offline
uv run housing-agent --db .demo.sqlite replay examples/events/07-after-close.json --offline
uv run housing-agent --db .demo.sqlite export-traces --out tmp/traces
```

| 사례 | 검증 방법 |
| --- | --- |
| 개인화 (`01` → `02`) | 첫 공고의 `silent`와 보증금 상한 변경 후 `propose`를 비교합니다. |
| 중복 이벤트 (`02` 반복) | 같은 공고 또는 프로필 이벤트를 다시 재생하면 `duplicate`가 반환됩니다. |
| 정정 후 거절 (`03`) | 신청서를 만든 직후 `03-correction.json`을 재생하면 기존 초안이 무효화되고, 새 초안을 `reject`하면 접수번호가 발급되지 않습니다. |
| 정보 부족 (`04`) | 제안을 받은 상태에서 `04-missing.json`을 재생하면 월평균소득 확인 필요(`clarify`)로 보류합니다. |
| 복구 후 모의 접수 (`05`) | `05-income-restored.json`으로 소득 복구 시 재제안 후 `apply`/`approve`로 `MOCK-` 접수번호를 확인합니다. |
| 자격 미달 (`06`) | `06-savings-unavailable.json`에서 청약저축 증명 불가(`silent`)를 확인합니다. |
| 마감 경과 (`07`) | `07-after-close.json`에서 내용 변경 없이 마감 시각 통과 시 `window_changed`로 `silent` 전환을 확인합니다. |
| 실행 기록 내보내기 | `export-traces --out tmp/traces`로 `traces.json`과 요약 `traces.md`(판단 근거·거절 사유 포함)를 한 번에 생성합니다. |
| 실전 청약 산출물 내보내기 | `apply <이벤트_ID> [--notice <공고_ID>] --out tmp/briefing`으로 근거 페이지가 연결된 `briefing.md`(체크리스트·전환보증금 비교·일정)와 `schedule.ics`를 생성합니다(복수 공고가 제안된 다중 공고 이벤트는 `--notice`로 선택). |
| 다중 공고·일반화 파싱 | 여러 공고를 저장해 `profile.updated` 시 조건에 맞는 공고만 `propose`하고 공고별로 독립 `apply`/`approve`를 처리하며, `26A1`·`36B` 등 주택형 코드와 페이지 내용 기반 역할 탐지를 지원합니다. |
| 개인화 · 거절 피드백 | `preferred_regions` 복수 지역·`preference_priority`(`min_deposit`/`min_rent`/`max_area`), 거절 주택형 건너뛰기, 월평균소득 `0원` 대학생 계층 처리 및 전 경로 PII/인젝션 출력 필터링을 적용합니다. |

```sh
uv run pytest -q
```

테스트는 모델 응답을 스크립트로 제공해 실제 Deep Agents 그래프의 로컬 읽기 도구 실행을 검증합니다. 별도의 로컬 HTTP 서버를 띄워 응답 유실 후 재시도, 이전 버전 승인 차단, 승인 거절도 확인합니다.

## 데이터와 구현 범위

- **공고 자료**는 2026년 12월 7일 부천시 행복주택 예비입주자 모집공고의 부천상동 단지 부분입니다. 숫자와 표를 읽기 쉽게 정리한 자료에 PDF 페이지 번호를 붙였습니다. PDF 원문은 [LH 공개 PDF](https://apply.lh.or.kr/lhapply/lhFile.do?fileid=69791421)에서 볼 수 있습니다.
- **신청 범위**는 미혼·무자녀 1인 청년이며, 소득이 있으면 기본 임대조건 표, 월평균소득 0원이면 대학생 계층 임대조건 표가 있을 때만 제안(없으면 `clarify`)합니다. 페이지 번호가 달라도 본문 역할(임대조건·자격·일정·전환·서류)을 자동 탐지하며, 입력한 값을 공고의 해당 항목과 확인하는 사전 검토로 실제 LH의 자격 확정과 접수는 공식 절차를 따릅니다.
- **이벤트와 접수는 데모용**입니다. 로컬 이벤트의 KST 시각으로 접수기간을 비교합니다. 일정 정정과 신청자 프로필은 가상 데이터이고, 접수번호는 로컬 서버에서 `MOCK-` 접두어로 발급됩니다.
- **Deep Agents**는 공고 정리본과 저장된 프로필을 읽어 후보와 근거를 반환합니다. **Python과 SQLite**는 예산·일정 비교, 중복 이벤트, 신청 의사, 초안 버전과 승인 상태를 관리합니다. 실제 접수 연동에는 [LH가 허용하는 제출 및 본인 전자서명 절차](https://apply.lh.or.kr/lhapply/apply/lohScamDmg/vicPy01.do) 확인이 필요합니다.

### 메신저에서 질문하고 모의 접수하기

```sh
uv run housing-agent --db tmp/demo.sqlite bot telegram
uv run housing-agent --db tmp/demo.sqlite bot webhooks --listen-port 8080
```

봇은 기본적으로 CLI `chat --offline`과 같은 방식으로 로컬 자료와 예제 공고를 사용합니다. 모의 접수에는 별도 터미널에서 `uv run housing-agent serve-mock`을 실행하세요. 제안이 있는 DB에서 `상태` → `신청할래` → `승인해줘` 순으로 보내고 요약을 확인한 다음 같은 계정과 플랫폼에서 바로 다음 메시지로 `승인 확인`을 보내세요.

`bot webhooks --online --model openai:gpt-4.1-mini` 또는 `bot telegram --online`으로 온라인 모드를 켭니다. `--model`만 지정하면 오프라인으로 유지됩니다. 저장된 공고 질문은 공개 키워드로 주제를 분류합니다. 모델에 따라 `OPENAI_API_KEY` 또는 `OPENROUTER_API_KEY`가 필요합니다.

`ask`, `chat`, 봇에서 “부천 공고 목록 보여줘”를 입력하면 `fetch-notices`와 같은 조건으로 조회합니다. 온라인은 `DATA_GO_KR_SERVICE_KEY`로 공공데이터를 조회하고 오프라인은 예제 자료를 사용합니다. 대화 중 조회는 새 공고 알림을 읽음 처리하지 않습니다.

환경 변수 또는 로컬 `.env`에 채널별 허용 사용자 ID를 쉼표로 구분해 설정하세요. 비어 있으면 해당 채널은 서명된 연결 확인 요청도 차단합니다.

| 채널 | 허용 목록 | 추가 설정 |
| --- | --- | --- |
| Telegram | `HOUSING_AGENT_TELEGRAM_ALLOWLIST` | `HOUSING_AGENT_TELEGRAM_BOT_TOKEN`으로 개인 채팅만 롱폴링합니다. 기존 웹훅은 먼저 해제하세요. |
| Slack | `HOUSING_AGENT_SLACK_ALLOWLIST` | `HOUSING_AGENT_SLACK_SIGNING_SECRET`을 설정하고 Slash Command 요청을 `/slack`으로 보냅니다. Events API의 `message.im`을 사용하려면 같은 경로와 `HOUSING_AGENT_SLACK_BOT_TOKEN` 및 `chat:write` 권한을 설정하세요. |
| Discord | `HOUSING_AGENT_DISCORD_ALLOWLIST` | 앱의 16진수 공개키를 `HOUSING_AGENT_DISCORD_PUBLIC_KEY`에 설정하고 Interactions URL을 `/discord`로 지정하세요. 문자열 옵션 하나를 받는 명령 또는 본인 메시지 대상 명령을 사용하세요. |

웹훅 서버는 127.0.0.1에 바인딩합니다. HTTPS 프록시에서 원본 POST 본문과 서명·시간 헤더를 그대로 전달하세요. Slack과 Discord는 서버 시각과 5분 넘게 차이 나는 요청을 거부합니다. 온라인 Discord는 비공개 처리 중 응답을 먼저 보내고 원본 메시지를 수정합니다. 긴 Discord 답변은 2,000자 제한에 맞춰 앞부분을 표시합니다. 같은 계정의 이전 요청이 끝난 뒤 다음 명령을 보내세요. Slack은 동기 처리하므로 지연 시 응답 제한을 넘길 수 있습니다.

승인 대기 상태는 플랫폼과 사용자별로 분리하며 프로세스를 재시작하면 중복 요청 기록과 함께 사라집니다. **동일 DB의 프로필, 신청서와 변경 권한은 모든 허용 계정이 공유합니다.** 본인의 신뢰하는 계정만 등록하고 다른 신청자에게는 별도 DB와 봇을 사용하세요.
