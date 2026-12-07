# Chapter 03 — Lesson 18 로컬 검증 가이드

이 문서는 **검증 절차**다. GitHub 병합은 실행 성공 증거가 아니다. 승인된 Python 3.12 가상환경에서 저장소 루트 기준으로 실행한다.

```powershell
python -m pip install -r book/lessons/advanced-rag/requirements-labs.txt
python book/lessons/advanced-rag/chapter03/lesson18_lab.py load
python book/lessons/advanced-rag/chapter03/lesson18_lab.py metadata
python book/lessons/advanced-rag/chapter03/lesson18_lab.py split
python book/lessons/advanced-rag/chapter03/lesson18_lab.py embed
python book/lessons/advanced-rag/chapter03/lesson18_lab.py store
python book/lessons/advanced-rag/chapter03/lesson18_lab.py search
python book/lessons/advanced-rag/chapter03/lesson18_lab.py retrieve
python book/lessons/advanced-rag/chapter03/lesson18_lab.py prompt
python book/lessons/advanced-rag/chapter03/lesson18_lab.py ask
python book/lessons/advanced-rag/chapter03/lesson18_lab.py evaluate
python book/lessons/advanced-rag/chapter03/lesson18_lab.py manifest
```

각 명령의 종료 코드와 실제 JSON 출력을 저장한다. `store`는 메모리 전용이며 영구 DB 저장이 아니다. `ask`는 Fixture의 명시적 규칙 기반 응답이고 실제 LLM 호출이 아니다. `evaluate`의 hit_at_k, coverage, answer_correct, evidence_ids_correct, abstention_correct를 각각 검토한다.

`split`, `search`, `ask`의 출처 정보에서 document_id, source, page, version, chunk_id를 확인한다. PDF는 **사용 승인을 받은 로컬 파일**만 사용한다. 예:

```powershell
python book/lessons/advanced-rag/chapter03/lesson18_lab.py pdf --pdf .\approved.pdf --document-id DOC-001 --version v1 --approved --parser pypdf
```

PDF 결과의 SHA256, 페이지, extracted_chars, hangul_ratio를 기록한다. 글자가 깨지면 고정 의존성의 pypdfium2 파서로 비교하되 추출 품질을 자동 합격 처리하지 않는다.

| 검증 | 결과 |
|---|---|
| Fixture 로더/청킹/임베딩/검색 | PASS / FAIL / NOT_RUN |
| 출처 메타데이터 보존 | PASS / FAIL / NOT_RUN |
| 평가 지표 및 보류 처리 | PASS / FAIL / NOT_RUN |
| 실제 PDF 추출 | PASS / FAIL / NOT_RUN |
| Supabase DB·Storage / signed URL / LIVE / 배포 E2E | HOLD / NOT_RUN / PASS / FAIL |

DB의 page_start/page_end 연결, 실제 Storage 업로드, 권한 검증은 이 Fixture로 완성되지 않는다. 오류를 공개 버킷이나 DB 초기화로 우회하지 않는다.
