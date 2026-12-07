# Chapter 02 — Lesson 17 Fixture 검증 기록 가이드

이 문서는 기존 `lesson17_lab.py`의 실행·기록 절차다. 코드가 GitHub에 존재한다는 사실은 테스트 통과를 의미하지 않는다. 승인된 로컬 환경에서 Python 3.12와 고정된 `requirements-labs.txt`를 사용한다.

```powershell
cd book/lessons/advanced-rag
python -m pip install -r requirements-labs.txt
python chapter02/lesson17_lab.py messages
python chapter02/lesson17_lab.py prompt
python chapter02/lesson17_lab.py invoke
python chapter02/lesson17_lab.py stages
python chapter02/lesson17_lab.py compare
python chapter02/lesson17_lab.py structured
python chapter02/lesson17_lab.py invalid
python chapter02/lesson17_lab.py adapter
python chapter02/lesson17_lab.py batch
python chapter02/lesson17_lab.py async
python chapter02/lesson17_lab.py stream
```

각 명령은 종료 코드 0, 실제 출력, 마지막 줄 `mode=FIXTURE model_api_calls=0`을 확인한다. `invalid`는 `VALIDATION_REJECTED`를 출력해야 한다. `structured`는 answer, sources, abstained를 검증한다. 모델 API 호출 수는 코드상 Fixture 설계 표시이며 외부 계측 결과를 뜻하지 않는다. 모든 명령의 실행 로그와 환경 버전을 기록한다.

| 항목 | 판정 |
|---|---|
| 메시지/프롬프트/LCEL | PASS / FAIL / NOT_RUN |
| 구조화 출력 및 잘못된 데이터 거부 | PASS / FAIL / NOT_RUN |
| batch / async / stream | PASS / FAIL / NOT_RUN |
| 기존 API 계약 회귀 | PASS / FAIL / NOT_RUN |
| document_id, chunk_id, page_start, page_end 보존 | PASS / FAIL / NOT_RUN |
| 실제 모델 LIVE | HOLD / NOT_RUN / PASS / FAIL |

Chapter 01의 PDF 원본 Storage 업로드, 서명 URL 및 브라우저 페이지 이동은 이 Fixture의 검증 대상이 아니다. 실제 연결되지 않았다면 NOT_RUN으로 기록한다. 개인 키를 제출하지 않고, 오류를 DB 초기화나 공개 버킷 설정으로 우회하지 않는다.
