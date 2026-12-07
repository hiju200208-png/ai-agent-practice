# Chapter 10 — PDF 원문 연결·권한·통합 검증 Gate

> Chapter 01~09 PDF 출처 정보의 최종 서비스 인계 검증. 로컬 합성 Fixture와 실제 Supabase/Storage/LIVE를 엄격히 구분한다. 작성 시점: 검증 절차 정의, 실제 실행 NOT_RUN.

## 서비스 응답 계약

`/api/query`의 각 `sources` 항목은 검색·검증된 `document_id`, `chunk_id`, `page`, `version`, `source`를 기반으로 원문과 연결한다. 없는 메타데이터나 임의 페이지를 생성하지 않는다. 사용자에게 보여줄 PDF 링크는 서버가 해당 사용자의 문서 접근 권한을 재검증한 뒤에만 발급한다. 원본 Storage 경로와 서명 URL은 로그·공유 trace에 기록하지 않는다. 만료된 URL은 재인증 후 재발급하며 클라이언트가 권한을 추측하지 않는다.

**현 구현 경계:** `lesson25_lab.py`는 합성 검색 결과를 반환하고, `lesson25_api.py`의 임시 토큰은 실제 Supabase Auth가 아니다. 실제 PDF Storage 업로드, signed URL 발급, 브라우저 페이지 점프, DB RLS, 원격 MCP는 별도 구현·승인·검증 전까지 NOT_VERIFIED다.

## 단계별 검증

1. **정적 계약:** Chapter 09의 `provenance_validation_addendum.md`와 Chapter 10 API의 `sources` 구조를 대조. 문서/청크/페이지/버전/원문 식별자 누락을 기록한다.
2. **로컬 API:** `python -m unittest -v test_lesson25_lab`, `python lesson25_lab.py evaluate`. 미인증 401, 교차 사용자 403, LIVE 422, 정상/보류 응답과 인용 ID 확인. 종료 코드 및 출력 증거 저장.
3. **원문 연결:** 승인된 테스트 PDF의 document_id → chunk_id → page → source → Storage object 경로를 DB와 대조. SHA256 및 활성 버전 확인. 일치하지 않으면 링크 발급 금지.
4. **권한:** 사용자 A만 접근 가능한 PDF를 사용자 B가 직접 URL, API, Storage 경로로 요청. 전 경로 차단 여부 확인. 서명 URL의 만료·재발급·폐기 정책 확인. URL이 발급된 뒤의 접근 가능 시간은 별도 정책으로 관리.
5. **페이지 이동:** 인용 페이지 번호와 실제 PDF 뷰어 페이지(1-based/0-based 변환 포함)를 대조. 페이지 누락·범위 초과 시 링크를 제공하지 않고 보류.
6. **문서 교체:** 후보 버전 검증→활성 전환→구버전 인용 처리→롤백. 합성 `ManifestStore` 결과와 실제 DB 원자적 전환을 혼동하지 않는다.
7. **AgentOps:** trace_id와 검증된 출처 식별자만 최소 기록. 사용자 질문 원문, PDF 본문, 비밀키, signed URL은 수집하지 않는다. 실패·비용·지연 및 배포/롤백 증거는 실제 측정 후 기록.
8. **릴리스 Gate:** 로컬, 데이터, 배포, 운영, 학생 전환의 각 Gate에 실제 증거를 연결. 하나라도 미검증이면 운영 배포 및 실서비스 완료 판정 HOLD.

## 실행 증거 표

| 항목 | 상태 | 커밋/환경 | 실제 증거 |
|---|---|---|---|
| 로컬 단위·API 테스트 | NOT_RUN | 미기록 | |
| PDF ID·페이지·SHA256 일치 | NOT_RUN | 미기록 | |
| Supabase Auth·RLS·Storage | NOT_RUN | 미기록 | |
| 서명 URL·만료·원문 페이지 이동 | NOT_RUN | 미기록 | |
| 활성 버전 전환·롤백 | NOT_RUN | 미기록 | |
| LIVE·MCP·브라우저 E2E | NOT_RUN | 미기록 | |
| CI·Preview·배포·AgentOps | NOT_RUN | 미기록 | |

**판정:** PASS는 실제 출력과 기대 결과가 일치하고 증거가 보존된 경우만, FAIL은 불일치 또는 보안 위반, NOT_RUN은 실행하지 않은 경우. 운영 DB에서 검증용 DDL/DML을 실행하지 않는다. 오류 시 무조건 재실행하지 않고 중단·원인 확인·복구 절차를 따른다.
