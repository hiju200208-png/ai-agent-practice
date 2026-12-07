# Chapter 08 — Harness 출처 감사 검증

기존 Lesson 23은 외부 API를 호출하지 않는 로컬 Fixture다. 실제 Python 환경에서 종료 코드와 JSON 결과를 기록한다.

```powershell
python -m pip install -r book/lessons/advanced-rag/requirements-labs.txt
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask --fault transient
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask --fault timeout
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask --fault fallback
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask --fault permanent
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask --fault citation
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask --fault conflict
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ask --deadline 0
python book/lessons/advanced-rag/chapter08/lesson23_lab.py guard
python book/lessons/advanced-rag/chapter08/lesson23_lab.py ledger
python book/lessons/advanced-rag/chapter08/lesson23_lab.py approval --decision approve
python book/lessons/advanced-rag/chapter08/lesson23_lab.py approval --decision reject
python book/lessons/advanced-rag/chapter08/lesson23_lab.py evaluate
python book/lessons/advanced-rag/chapter08/lesson23_lab.py recovery
python -m unittest discover -s book/lessons/advanced-rag/chapter08 -p "test_lesson23_lab.py"
```

새 `evidence_trace`는 매 시도의 call_id, tool, attempt, error, sources를 보존한다. 성공한 검색 출처에는 document_id, source, page, version, chunk_id가 있어야 한다. 오류·타임아웃 시도의 sources는 빈 목록이다. 인용 불일치 시 검색 감사 기록이 있어도 최종 답변 sources는 비어야 한다.

| 항목 | 판정 |
|---|---|
| 재시도·타임아웃·호출 예산 | PASS / FAIL / NOT_RUN |
| 시도별 출처 감사와 최종 인용 분리 | PASS / FAIL / NOT_RUN |
| 근거 충돌·입력 차단 | PASS / FAIL / NOT_RUN |
| 승인·중복 게시·복구 시뮬레이션 | PASS / FAIL / NOT_RUN |
| unittest 회귀 | PASS / FAIL / NOT_RUN |
| 실제 인증·LIVE·Supabase·PDF·배포 E2E | HOLD / NOT_RUN / PASS / FAIL |

Ledger는 프로세스 로컬 순차 시뮬레이션이며 영속성과 동시성 보장을 제공하지 않는다. 동기 검색 호출의 강제 취소도 구현하지 않는다.
