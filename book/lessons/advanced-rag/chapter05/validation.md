# Lesson 20 검증 기록 — 학생용 v0.6
정적 검토: 기존 Chapter 05는 이미지 계획뿐이었다. 강사용 PoC는 이미 StateGraph를 사용하지만 조건부 분기 이후 동일 specialist 함수를 호출하며 영속 체크포인트와 독립 인용 검증은 없다. 이번 모듈은 별도 교육용 그래프이며 운영 API 변경 없음.
| 검증 | 증거 | 상태 |
|---|---|---|
| 환경 | Python·langgraph·잠금 패키지·Chapter 01/03/04 SHA | NOT_RUN |
| 16 STEP | 기대/실제·실패/복구·시간 | NOT_RUN |
| 자동 테스트 14개 | unittest 로그 | NOT_RUN |
| 공통 평가 | Q01~05, 동일 k, direct/graph 동등성 | NOT_RUN |
| 실패 주입 | 검색/생성/인용 오류·보류·trace | NOT_RUN |
| 기존 API/UI | pytest/health/MOCK | NOT_RUN |
| LIVE/Preview | 승인 및 실제 실행 | HOLD |
| 이미지/4시간 리허설 | 등록·렌더링·실측 | NOT_RUN |

기록: 코드 SHA, 평가셋 해시, 버전, 모드, K, 결과 및 오류 상태, 노드별 이벤트, 실제 경과시간, 호출 수. Graph의 동등성은 정확도 향상이나 실제 LLM 검증을 의미하지 않는다. 합성 원문 검증과 실제 전문가 검증을 구분한다. Trace는 요청별 메모리 상태이며 영속 저장 아님. 운영 코드 및 기존 챕터 수정 없음.

추가 기록: langgraph 1.2.25, 절대 경로/UTF-8, STEP 08 종료 코드 2→0, STEP 10 question/search_question, STEP 11 정상 보류 trace OK와 STEP 14 REJECTED, STEP 12 물음표 비지원 사례. 비밀정보 제출 금지.
