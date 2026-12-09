# My Safety RAG Portfolio

## Chapter 01 — Basic RAG baseline

- 서비스 목적과 대상 사용자: 작업자와 안전관리자의 산업안전 문서 검색을 지원하는 교육용 서비스. 현장 안전 판단을 대체하지 않는다.

- 전체 아키텍처와 오늘 구현한 빌딩블록: React → FastAPI → 질문 분류 → 임베딩 → 개인 스키마의 pgvector 검색 → 모델 답변 생성. LangSmith에서 실제 실행 추적을 확인했다.

- 직접 수정한 기능 및 파일:
  - `src.jsx`: 제목·배경색 변경, 검색 후보의 문서명·페이지 표시 추가
  - `scripts/personal_db.py`: 개인 DB 계정·스키마 검증 및 청크 저장
  - `scripts/ingest.py`, `api/index.py`: 개인 DB 기반 적재·검색 연결
  - `api/index.py`: Swagger 인증 설정 수정
  - `scripts/pdf_engine.py` 및 테스트: PostgreSQL 오류 분류·오프라인 회귀 검사 보완

- 데이터셋 버전 / 모델 / 임베딩 / Top-K:
  - 웹용 PDF 1개, 3페이지·3청크
  - SHA256: `d0b34baa035331385acc5dd6929ce5e0ec5a227505ade3c69f2a37f84b6bd83b`
  - 채팅 모델: gpt-6-luna
  - 임베딩: `text-embedding-3-small`, 1536차원
  - Top-K: 4, 현재 저장된 후보는 3개

- 실제 측정한 지표와 한계:
  - 실제 PDF 적재: 임베딩 1회, DB 저장 배치 1회
  - 단일 질문: 답변·출처 반환 및 LangSmith Trace 확인
  - 복합 질문: 800토큰 설정에서 빈 답변 발생, 2000토큰 재평가에서 답변 생성 완료
  - 무관 질문: 근거 부족을 명시하며 보류. 일부 출처 ID 축약 표기 관찰
  - 개인 스키마 격리: 다른 학생 테이블 37개 중 접근 가능한 테이블 0개
  - 공통 개발셋 전체 평가·Hit@K·MRR·정답률: NOT_RUN
  - Fixture: 사용자 선택으로 미실행
  - UI: MOCK의 빈 검색 후보 표시 확인. LIVE 후보 표시 검증은 NOT_RUN
  - 답변의 원문 근거 일치 최종 판정: 별도 기록 필요

- 테스트/빌드 결과:
  - 개인 DB 변경 후 전체 회귀: 351 passed
  - React 근거 UI 추가 후 빌드 성공
  - 최종 UI 변경 후 전체 회귀: STEP 11에서 확인 예정

- Preview URL: 아직 배포 확인 전

- 다음 Chapter에서 개선할 점: 검색 후보와 검증된 인용을 구분하고, 복합 질문의 답변 완결성 및 출처 표기 품질을 개선한다.