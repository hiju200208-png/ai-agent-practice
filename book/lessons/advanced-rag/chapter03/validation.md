# Lesson 18 검증 기록 — 학생용 v0.6
정적 검토: 기존 Chapter 03은 이미지 계획만 포함. PoC는 pypdf 초기 적재, 1536차원 RPC, top4, 후보 출처 반환이며 활성 버전·OCR·증분/롤백 미구현. 기존 운영 코드 유지.
| 항목 | 증거 | 상태 |
|---|---|---|
| 환경 | 승인 Python/패키지 버전, pip check | NOT_RUN |
| 16 STEP | 예상/실제, 실패/복구, 시간 | NOT_RUN |
| 15 unittest | 실행 로그 | NOT_RUN |
| PDF 품질 | 승인·해시·페이지·원문 대조 | HOLD |
| pgvector | 읽기 권한·스키마·순위 | HOLD |
| 공통 평가 | Q01~05, Hit@K, coverage, answer, evidence IDs, abstention | NOT_RUN |
| 실제 인용 검증 | 원문/페이지/버전 대조 | NOT_RUN |
| 기존 API/UI | pytest, health, MOCK | NOT_RUN |
| Vercel Preview (필수) | URL, SHA, Ready, UI, health, MOCK | NOT_RUN |
| LIVE (선택) | 권리·모델·비용 승인 및 실행 증거 | HOLD |
| 이미지/4시간 리허설 | SVG 등록·렌더링·실측 시간 | NOT_RUN |

기록: 코드 SHA, 날짜, 모드, 모델/차원, 청크 설정, Top-K, 데이터/평가셋 버전, 분모, 호출 수, 실제 지연·비용. 무관 질문은 Hit@K/coverage 분모에서 제외. 고정 규칙과 실제 모델 평가를 분리한다. evidence_ids_correct는 출처 ID 일치만 평가하며 실제 원문 근거 검증을 대신하지 않는다. Chapter 01의 fixture_rag.py가 같은 상대 경로에 있어야 한다. 승인 의존성 잠금 및 테스트 전 학생 릴리스 HOLD.

STEP 01~16 각각 예상/실제/판정/복구를 기록한다. STEP 09 Supabase 실제 SQL, STEP 16 Vercel 실제 Preview 필수. 비밀키 및 원문 제출 금지. HOLD는 완료 아님.
