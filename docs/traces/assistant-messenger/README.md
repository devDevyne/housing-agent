# 자연어 질의와 메신저 알림 실행 기록

기준 커밋 `1d23cb7`. 저장소의 예제 프로필과 공고 스냅샷을 임시 SQLite DB에서 실행했습니다. 모든 HTTP 요청은 루프백 모의 서버에서 처리했습니다.

| 기록 | 실행과 확인 결과 |
| --- | --- |
| [ask.json](ask.json) | `ask --offline --json`으로 보증금 3천만 원 목표를 물었습니다. 16A형 보증금 29,844,000원과 월세 223,513원을 산출했습니다. 제출서류 질문에는 공고 16쪽을 인용했습니다. |
| [chat.txt](chat.txt) | 예제 이벤트 01·02를 `replay --offline`으로 적재한 뒤 `chat --offline`에서 `신청할래 → 승인해줘 → 승인 확인 → 종료`를 입력했습니다. 신청서·공고 버전·접수 기간이 첫 승인 응답에 표시되고, 다음 확인에서 로컬 서버가 `MOCK-` 접수번호를 반환했습니다. |
| [watch.json](watch.json) | 별도 DB에서 `fetch-notices --offline --as-of 2026-12-12 --notify slack --dry-run`으로 미리보기 1건과 POST 0건을 확인했습니다. 같은 DB에 `watch --offline --as-of 2026-12-12 --notify slack --interval-seconds 1`을 실행하자 첫 주기에 루프백 POST 1건, 둘째 주기에 신규 알림 0건이 기록됐습니다. |
