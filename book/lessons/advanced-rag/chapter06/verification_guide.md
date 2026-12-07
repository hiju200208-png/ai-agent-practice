# Chapter 06 — 상태·출처 이력 로컬 검증

실제 Python 3.12 가상환경에서 실행한다. GitHub 병합만으로 실행 PASS를 선언하지 않는다.

```powershell
python -m pip install -r book/lessons/advanced-rag/requirements-labs.txt
python book/lessons/advanced-rag/chapter06/lesson21_lab.py route
python book/lessons/advanced-rag/chapter06/lesson21_lab.py command
python book/lessons/advanced-rag/chapter06/lesson21_lab.py checkpoint
python book/lessons/advanced-rag/chapter06/lesson21_lab.py memory
python book/lessons/advanced-rag/chapter06/lesson21_lab.py isolation
python book/lessons/advanced-rag/chapter06/lesson21_lab.py restart
python book/lessons/advanced-rag/chapter06/lesson21_lab.py stream
python book/lessons/advanced-rag/chapter06/lesson21_lab.py approval --decision approve
python book/lessons/advanced-rag/chapter06/lesson21_lab.py approval --decision reject
python book/lessons/advanced-rag/chapter06/lesson21_lab.py approval --decision invalid
python book/lessons/advanced-rag/chapter06/lesson21_lab.py evaluate
python book/lessons/advanced-rag/chapter06/lesson21_lab.py diagram
python -m unittest discover -s book/lessons/advanced-rag/chapter06 -p "test_lesson21_lab.py"
```

코드 변경 핵심: 새 질문을 시작할 때 현재 sources는 초기화하되, 직전 완료·보류·오류 턴의 sources는 source_history에 저장한다. 이력 항목은 이전 질문과 문서 ID, 원본 source, page, version, chunk_id를 포함한다. 다음 질문에 과거 출처를 현재 근거로 재사용하지 않는다.

회귀 테스트의 test_provenance_survives_next_turn과 test_provenance_isolation_and_memory_only_restart에서 정상 답변 후 무관 질문, 스레드 격리, 재시작 시 메모리 소실을 검증한다. 각 실행의 종료 코드, JSON 결과, 테스트 성공/실패 수를 기록한다.

| 항목 | 판정 |
|---|---|
| 조건부 라우팅 및 오류 경로 | PASS / FAIL / NOT_RUN |
| 출처 이력 보존 및 현재 근거 초기화 | PASS / FAIL / NOT_RUN |
| 스레드 격리·메모리 재시작 한계 | PASS / FAIL / NOT_RUN |
| 승인 대기·재개 및 회귀 테스트 | PASS / FAIL / NOT_RUN |
| LIVE·실제 인증·DB 영속화·Storage·브라우저 E2E | HOLD / NOT_RUN / PASS / FAIL |

InMemorySaver와 합성 owners는 실제 영속 저장 또는 인증이 아니다. Supabase와 PDF signed URL 연동은 별도 작업이다.
