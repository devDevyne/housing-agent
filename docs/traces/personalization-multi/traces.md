# 실행 기록 요약 (housing-agent)

- 총 실행 기록: 3건
- 모델 호출 건수: 4건
- 판단 결과 분포: `propose` 3건
- 초안 상태 분포: `rejected` 1건

## 모델 실행 메타데이터

- model_id: nvidia/nemotron-3.5-lightning:free
- duration_ms: 141480
- token_usage: input_tokens=38638, output_tokens=17331, total_tokens=55969
- run_id: 0e15234e-f397-4b0f-a1cd-6d14653f4f35; b0d7f407-ae8a-4889-aff8-ffcaf89b7439; a2d43cfd-eb1e-437c-9d9c-ed64be3de1ed; ad6d712a-9b03-45e0-8157-e5f8ade23134

| # | event_id | event_time | outcome | window | agent_invoked | draft_status | evidence_pages | reason |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | published-v1 | 2026-12-21T11:00:00+09:00 | propose | open | True | rejected | 3,4,5,8,9,15,16 | 부천상동 행복주택 26A형은 희망 지역과 예산에 맞습니다. 기본 보증금 67,096,000원, 월 임대료 279,570원입니다. |
| 2 | published-gwangmyeong-v1 | 2026-12-21T11:01:00+09:00 | propose | open | True | - | 10,12,18,22,25 | 광명시흥 행복주택 26A1형은 희망 지역과 예산에 맞습니다. 기본 보증금 48,000,000원, 월 임대료 195,000원입니다. |
| 3 | bump-budget-multi | 2026-12-21T11:02:00+09:00 | propose | open | True | - | 3,4,5,8,9,10,12,15,16,18,22,25 | 총 2건 공고 검토: lh-bucheon-20261207-sangdong(신청 제안), lh-gwangmyeong-20261215-demo(변경 없음) |

## 상세 내역

- `published-v1`: model_id: nvidia/nemotron-3.5-lightning:free · duration_ms: 43138 · token_usage: input_tokens=9905, output_tokens=4335, total_tokens=14240 · run_id: 0e15234e-f397-4b0f-a1cd-6d14653f4f35 · 도구 호출 8회 · 거절 사유: 26A 보증금 부담 · 판단 근거(필터링됨): 청년 계층 일반공급 자격(연령·무주택·미혼·소득 \[비공개\] 이하·자산 6.5억 이하)을 모두 충족하며, 선호 우선순위인 면적 최대화와 예산(보증금 7천만원 이하·월세 30만원 이하) 내에 26A형이 적합합니다. 16A형 대비 넓은 면적을 제공하면서도 보증금 6,709만원·월세 279,570원 내에서 예산을 초과하지 않습니다.
- `published-gwangmyeong-v1`: model_id: nvidia/nemotron-3.5-lightning:free · duration_ms: 35035 · token_usage: input_tokens=9484, output_tokens=4463, total_tokens=13947 · run_id: b0d7f407-ae8a-4889-aff8-ffcaf89b7439 · 도구 호출 6회 · 판단 근거(필터링됨): 본 공고의 청년 계층 자격(무주택·미혼·소득·자산 기준)을 모두 충족하며, 희망 지역인 광명시 주택에 지원 가능합니다. 보증금 4,800만원·월세 19만원으로 월평균소득 \[비공개\] 기준과 예산 범위 내이며, 26A1 호유형이 최대 면적 조건에 부합하여 추천합니다.
- `bump-budget-multi`: model_id: nvidia/nemotron-3.5-lightning:free · duration_ms: 63307 · token_usage: input_tokens=19249, output_tokens=8533, total_tokens=27782 · run_id: a2d43cfd-eb1e-437c-9d9c-ed64be3de1ed; ad6d712a-9b03-45e0-8157-e5f8ade23134 · lh-bucheon-20261207-sangdong(propose) model_id: nvidia/nemotron-3.5-lightning:free duration_ms: 37095 token_usage: input_tokens=9886, output_tokens=5298, total_tokens=15184 run_id: a2d43cfd-eb1e-437c-9d9c-ed64be3de1ed 도구 8회 근거(필터링됨): 청년 계층 월평균소득 \[비공개\](기준 4,576,036원 이하)과 총자산 \[비공개\](기준 251,000,000원 이하)이며, 부천시·광명시 희망 지역과 공고 주소가 일치합니다. 예산 범위(보증금 71,000,000원 이하, 월세 300,000원 이내) 내에 보증금 43,844,000원·월세 182,680원인 16A형이 적합하며, 기존 26A는 보증금 부담... · lh-gwangmyeong-20261215-demo(unchanged) model_id: nvidia/nemotron-3.5-lightning:free duration_ms: 26212 token_usage: input_tokens=9363, output_tokens=3235, total_tokens=12598 run_id: ad6d712a-9b03-45e0-8157-e5f8ade23134 도구 6회 근거: 지원자 조건(연령·소득·자산·무주택·미혼·자녀없음)이 모두 공고 자격 요건을 충족하며, 희망 지역인 광명시 주택에 해당합니다. 예산(보증금 최대 7100만 원·월세 최대 30만 원) 범위이며, 선호도 최대 면적에 부합하는 26A1형을 추천합니다.
