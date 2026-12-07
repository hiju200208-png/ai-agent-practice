# Chapter 05 — Lesson 20 LangGraph 로컬 검증 가이드

기존 `lesson20_lab.py`는 외부 모델·DB 호출 없이 합성 RAG를 고정 그래프로 실행한다. 병합 사실만으로 PASS로 표시하지 않는다. 저장소 루트에서 Python 3.12 및 고정된 의존성을 사용한다.

```powershell
python -m pip install -r book/lessons/advanced-rag/requirements-labs.txt
python book/lessons/advanced-rag/chapter05/lesson20_lab.py state
python book/lessons/advanced-rag/chapter05/lesson20_lab.py reducer
python book/lessons/advanced-rag/chapter05/lesson20_lab.py diagram
python book/lessons/advanced-rag/chapter05/lesson20_lab.py ask
python book/lessons/advanced-rag/chapter05/lesson20_lab.py stream
python book/lessons/advanced-rag/chapter05/lesson20_lab.py compare
python book/lessons/advanced-rag/chapter05/lesson20_lab.py evaluate
python -m unittest discover -s book/lessons/advanced-rag/chapter05 -p "test_lesson20_lab.py"
```

실제 종료 코드와 JSON 출력, 테스트 통과·실패 수를 저장한다. `diagram`의 Mermaid 구조와 `stream`의 retrieve → generate → validate 순서를 확인한다. `ask`에서 정상·보류·실패 상태와 문서 출처 `document_id`, `source`, `page`, `version`, `chunk_id`의 유지 여부를 확인한다. `compare`는 Chapter 04 기준선과 같은 질문을 사용하고, `evaluate`의 표본 수와 결과를 기록한다.

| 검증 | 판정 |
|---|---|
| State·Reducer·Graph 구조 | PASS / FAIL / NOT_RUN |
| 노드 실행 순서 및 trace | PASS / FAIL / NOT_RUN |
| 정상·보류·실패 상태 | PASS / FAIL / NOT_RUN |
| 출처 보존 및 Chapter 04 비교 | PASS / FAIL / NOT_RUN |
| unittest 회귀 | PASS / FAIL / NOT_RUN |
| LIVE·Supabase·Storage·배포 E2E | HOLD / NOT_RUN / PASS / FAIL |

이 Fixture의 generate는 실제 LLM 호출이 아니다. 체크포인트 영속화, 재시도·승인 정책, PDF Storage 업로드 및 signed URL 클릭은 별도 구현/검증 대상이다. 외부 API나 DB 초기화로 실패를 우회하지 않는다.
