# 실행 기록 요약 (housing-agent)

- 총 실행 기록: 7건
- 모델 호출 건수: 3건
- 판단 결과 분포: `clarify` 1건, `propose` 3건, `silent` 3건
- 초안 상태 분포: `rejected` 1건, `submitted` 1건, `superseded` 1건

## 모델 실행 메타데이터

- model_id: nvidia/nemotron-3.5-lightning:free
- duration_ms: 91111
- token_usage: input_tokens=73296, output_tokens=11707, total_tokens=85003
- run_id: e3364f36-feec-4dd1-ab5c-ac5514c46512; 147e07d5-a97c-47bd-9dbe-cbd54571237f; 71fbdb57-19ee-4f1c-8cbd-6e9c08d6a92b

| # | event_id | event_time | outcome | window | agent_invoked | draft_status | evidence_pages | reason |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | published-v1 | 2026-12-21T11:00:00+09:00 | silent | open | False | - | 3,8,9 | 선호 또는 검토한 공고 조건에 맞지 않습니다. |
| 2 | budget-increased | 2026-12-21T11:01:00+09:00 | propose | open | True | superseded | 3,4,8,9,15,16 | 부천상동 행복주택 16A형은 희망 지역과 예산에 맞습니다. 기본 보증금 43,844,000원, 월 임대료 182,680원입니다. |
| 3 | correction-v2 | 2026-12-21T11:02:00+09:00 | propose | open | True | rejected | 3,4,8,9,15 | 부천상동 행복주택 16A형은 희망 지역과 예산에 맞습니다. 기본 보증금 43,844,000원, 월 임대료 182,680원입니다. |
| 4 | income-unknown | 2026-12-21T11:03:00+09:00 | clarify | open | False | - | 8,9 | 신청 판단 전에 프로필 정보를 확인해 주세요. |
| 5 | income-restored | 2026-12-21T11:04:00+09:00 | propose | open | True | submitted | 3,4,8,9,15 | 부천상동 행복주택 16A형은 희망 지역과 예산에 맞습니다. 기본 보증금 43,844,000원, 월 임대료 182,680원입니다. |
| 6 | savings-proof-unavailable | 2026-12-21T11:05:00+09:00 | silent | open | False | - | 3,8,9 | 선호 또는 검토한 공고 조건에 맞지 않습니다. |
| 7 | after-close | 2026-12-23T16:01:00+09:00 | silent | closed | False | - | 15 | 접수 기간이 끝났습니다. |

## 상세 내역

- `published-v1`: duration_ms: 0
- `budget-increased`: model_id: nvidia/nemotron-3.5-lightning:free · duration_ms: 24943 · token_usage: input_tokens=9734, output_tokens=2940, total_tokens=12674 · run_id: e3364f36-feec-4dd1-ab5c-ac5514c46512 · 중복 재생 1회 · 도구 호출 8회 · 판단 근거: 신청자 연령·미혼·무자녀·1인 가구 조건이 행복주택 청년 일반공급 자격(생년월일 1986~2007, 월소득 4,576,036원 이하)에 모두 부합합니다. 최선호 조건인 최소 보증금(16A: 43,844,000원·월세 182,680원)이 최대 보증금 5,000만원·월세 23만원 이내이며, 희망 지역 부천시와도 일치합니다.
- `correction-v2`: model_id: nvidia/nemotron-3.5-lightning:free · duration_ms: 24874 · token_usage: input_tokens=49205, output_tokens=2865, total_tokens=52070 · run_id: 147e07d5-a97c-47bd-9dbe-cbd54571237f · 도구 호출 8회 · 거절 사유: 일정 재검토 필요 · 판단 근거(필터링됨): 본 청구자는 부천시 거주 미혼 1인 청년으로, 월평균소득 \[비공개\]·총자산 65억원으로 청년 계층 자격(연소득 457만원 이하, 총자산 251억원 이하)을 모두 충족합니다. 공고 제16A 호실은 보증금 43.844만원·월세 182,680원으로, 사용자 최대 보증금 5천만원·월세 23만원 조건을 모두 만족하며 min_deposit 선호에 부합합니다.
- `income-unknown`: duration_ms: 0
- `income-restored`: model_id: nvidia/nemotron-3.5-lightning:free · duration_ms: 41294 · token_usage: input_tokens=14357, output_tokens=5902, total_tokens=20259 · run_id: 71fbdb57-19ee-4f1c-8cbd-6e9c08d6a92b · 도구 호출 8회 · 모의 접수번호 `MOCK-C0648D134F04` · 판단 근거(필터링됨): 만 26세, 미혼, 무자녀 요건과 월평균소득 \[비공개\], 총자산 \[비공개\] 등 모든 자격 요건을 충족합니다. 선호도 우선순위인 최소 보증금 조건을 만족하는 16A형을 추천합니다.
- `savings-proof-unavailable`: duration_ms: 0
- `after-close`: duration_ms: 0
