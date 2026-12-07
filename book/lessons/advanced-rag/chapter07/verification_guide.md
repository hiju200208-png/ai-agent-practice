# Chapter 07 — Agentic RAG 출처 추적 검증

실제 Python 3.12 환경에서 실행하고 각 명령의 종료 코드와 결과를 저장한다. 기존 Fixture는 외부 모델·DB 호출이 없는 결정적 정책 기반 실습이다.

```powershell
python -m pip install -r book/lessons/advanced-rag/requirements-labs.txt
python book/lessons/advanced-rag/chapter07/lesson22_lab.py schema
python book/lessons/advanced-rag/chapter07/lesson22_lab.py tool
python book/lessons/advanced-rag/chapter07/lesson22_lab.py invalid
python book/lessons/advanced-rag/chapter07/lesson22_lab.py ask
python book/lessons/advanced-rag/chapter07/lesson22_lab.py ask --question "안전대 실제 수량과 관리 절차"
python book/lessons/advanced-rag/chapter07/lesson22_lab.py ask --question "안전대 실제 수량과 관리 절차" --budget 1
python book/lessons/advanced-rag/chapter07/lesson22_lab.py ask --fault transient
python book/lessons/advanced-rag/chapter07/lesson22_lab.py ask --fault permanent
python book/lessons/advanced-rag/chapter07/lesson22_lab.py ask --fault citation
python book/lessons/advanced-rag/chapter07/lesson22_lab.py compare
python book/lessons/advanced-rag/chapter07/lesson22_lab.py evaluate
python book/lessons/advanced-rag/chapter07/lesson22_lab.py diagram
python -m unittest discover -s book/lessons/advanced-rag/chapter07 -p "test_lesson22_lab.py"
```

새 `evidence_trace`는 각 검색 호출의 call_id, tool, sources를 보존한다. sources 항목은 document_id, source, page, version, chunk_id를 담는다. 최종 답변의 `sources`는 별도로 검증된 인용이다. 영구 도구 오류에서는 빈 출처 이력을, citation 오류에서는 검색 이력이 있어도 최종 인용이 비워지는지 확인한다.

| 검증 | 상태 |
|---|---|
| 도구 스키마 및 잘못된 입력 차단 | PASS / FAIL / NOT_RUN |
| 복합 질문의 도구 호출별 출처 | PASS / FAIL / NOT_RUN |
| 호출 예산 및 오류 처리 | PASS / FAIL / NOT_RUN |
| 인용 검증 실패와 최종 인용 분리 | PASS / FAIL / NOT_RUN |
| unittest 회귀 | PASS / FAIL / NOT_RUN |
| LIVE·Supabase·PDF Storage·브라우저 E2E | HOLD / NOT_RUN / PASS / FAIL |

GitHub 병합은 실행 검증 PASS가 아니다. 실제 인증·서명 URL·원문 PDF 페이지 이동은 별도 구현 및 검증 대상이다.
