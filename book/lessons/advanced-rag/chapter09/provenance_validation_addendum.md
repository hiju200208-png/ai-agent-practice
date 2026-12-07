# Chapter 09 — PDF 출처 인계 및 Multi-Agent/MCP 검증 보강

> Chapter 01~08에서 도입한 PDF 출처 추적 기능을 Chapter 09 전문 역할 협업에 인계하기 위한 추가 검증 가이드. 기존 Lesson 24 실습을 대체하지 않는다. 상태: 정적 검토 완료 / 실제 Python·MCP·LIVE 실행 NOT_RUN.

## 인계 계약

각 전문 역할의 검색 결과에는 가능한 경우 document_id, chunk_id, page, version, source(원본 파일 참조), 그리고 문서 접근 범위를 보존한다. Supervisor는 task_id와 role을 함께 받아 작업 계획과 결과를 대조한다. PDF 페이지와 원문 참조는 검증 가능한 실제 검색 결과에서만 사용하며 모델이 임의로 채우지 않는다.

역할별 허용 문서 범위는 검색 전 적용하고 통합 시 재검사한다. fall 역할은 FALL-01/FALL-02, management 역할은 MGMT-01의 합성 문서만 접근한다. 실제 MCP 도구 호출에서 전달받은 role 문자열은 인증 근거가 아니므로 서버 측 인증·인가가 별도로 필요하다.

## 검증 순서 및 판정

1. **기준선**: `python lesson24_lab.py ask --question "안전대 실제 수량과 관리 절차"` 실행. task_id·role·document_id·chunk_id·page·version·source와 답변 인용의 연결을 기록한다.
2. **순차/병렬**: 같은 질문에 `--strategy sequential` 및 `--strategy parallel`을 적용. 결과 순서와 무관하게 동일한 근거 식별자 및 접근 범위가 유지되어야 PASS.
3. **부분 실패**: `--strategy parallel --fault management` 실행. 일부 전문 역할 실패 시 최종 인용을 확정하지 않고 보류해야 PASS.
4. **충돌/인용 변조**: `--fault conflict` 및 `--fault citation` 실행. 각각 EVIDENCE_CONFLICT 및 EVIDENCE_MISMATCH로 보류하고 sources가 비어야 PASS.
5. **예산/권한**: 복합 질문 `--budget 1`, `python lesson24_lab.py invalid` 실행. 예약 부족 시 도구 실행 전 보류하고 역할 외 도구 및 스키마 위반을 차단해야 PASS.
6. **자동 회귀**: `python -m unittest -v test_lesson24_lab` 및 `python lesson24_lab.py evaluate` 실행. 실제 종료 코드·테스트 수·실패 항목·평가 결과를 기록한다.
7. **실제 MCP**: 승인된 개발 환경에서만 `python lesson24_mcp_client.py`를 실행한다. tools/list, tools/call, 역할별 서버 측 권한, stdout 오염, 종료 시 세션 정리를 확인한다. 실행하지 않았으면 NOT_RUN.
8. **원문 접근**: 실제 Supabase PDF·서명 URL·페이지 이동은 별도 승인된 환경에서 확인한다. 합성 Fixture 통과를 실제 PDF 권한 검증으로 간주하지 않는다.

## 결과 기록

| 항목 | 결과(PASS/FAIL/NOT_RUN) | 실행 환경/커밋 SHA | 실제 출력 또는 이슈 |
|---|---|---|---|
| 순차/병렬 출처 인계 | NOT_RUN | 미기록 | |
| 역할별 권한·예산 | NOT_RUN | 미기록 | |
| 부분 실패·충돌·인용 변조 | NOT_RUN | 미기록 | |
| unittest 및 평가 | NOT_RUN | 미기록 | |
| MCP stdio | NOT_RUN | 미기록 | |
| 실제 PDF/Storage 접근 | NOT_RUN | 미기록 | |

**주의:** 기존 Lesson 24는 합성 corpus와 규칙 기반 전문 Subgraph 실습이다. 독립 LLM Agent, 원격 MCP 인증, 실제 Supabase PDF 업로드 및 운영 서비스 E2E가 구현·검증됐다고 표현하지 않는다. FAIL이면 원인을 기록하고 운영 DB 또는 실제 서비스에 무조건 재실행하지 않는다.
