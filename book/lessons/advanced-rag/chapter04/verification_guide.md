# Chapter 04 — Lesson 19 검색 전략 비교 검증 가이드

실제 실행 로그가 없는 항목은 PASS로 표시하지 않는다. 저장소 루트에서 Python 3.12 및 고정된 requirements-labs.txt를 사용한다.

```powershell
python -m pip install -r book/lessons/advanced-rag/requirements-labs.txt
python book/lessons/advanced-rag/chapter04/lesson19_lab.py search --profile baseline
python book/lessons/advanced-rag/chapter04/lesson19_lab.py search --profile keyword
python book/lessons/advanced-rag/chapter04/lesson19_lab.py search --profile hybrid
python book/lessons/advanced-rag/chapter04/lesson19_lab.py search --profile rewrite
python book/lessons/advanced-rag/chapter04/lesson19_lab.py search --profile improved
python book/lessons/advanced-rag/chapter04/lesson19_lab.py ask
python book/lessons/advanced-rag/chapter04/lesson19_lab.py rewrite --question "안전대 보유 수량"
python book/lessons/advanced-rag/chapter04/lesson19_lab.py filter
python book/lessons/advanced-rag/chapter04/lesson19_lab.py evaluate
python book/lessons/advanced-rag/chapter04/lesson19_lab.py tune
python -m unittest discover -s book/lessons/advanced-rag/chapter04 -p "test_lesson19_lab.py"
```

각 명령의 종료 코드, JSON 결과, 테스트 통과/실패 수를 기록한다. 프로필 비교는 동일 질문, 데이터셋, top-k를 기준으로 한다. evaluate 결과의 hit_at_k, reciprocal_rank, coverage, answer_correct, evidence_ids_correct, abstention_correct, latency_ms와 각 지표의 n을 확인한다. 성능 향상은 가정하지 않으며 Fixture의 latency_ms는 실제 서비스 지연 시간이 아니다.

검색과 답변 결과에서 document_id, source, page, version, chunk_id가 유지되는지 확인한다. 기존 Chapter 01 PDF 출처 메타데이터를 실제 Supabase Storage/signed URL과 연결하는 구현은 별도이며 이 Fixture로 검증되지 않는다.

| 항목 | 기록 |
|---|---|
| 5개 검색 프로필 비교 | PASS / FAIL / NOT_RUN |
| 출처 보존 및 근거 부족 보류 | PASS / FAIL / NOT_RUN |
| 평가 지표 및 표본 수 | PASS / FAIL / NOT_RUN |
| unittest 회귀 | PASS / FAIL / NOT_RUN |
| LIVE 모델·Supabase·배포 E2E | HOLD / NOT_RUN / PASS / FAIL |

오류 시 버전, 경로, 실행 로그를 확인한다. 외부 호출이나 DB 초기화로 Fixture 실패를 우회하지 않는다.
