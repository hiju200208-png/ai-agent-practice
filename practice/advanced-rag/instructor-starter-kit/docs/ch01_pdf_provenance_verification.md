# Chapter 01 — PDF 출처 추적 2단계 실행 및 검증

이 PR은 기존 Gate C 문서/청크 파이프라인을 변경하지 않는 **추가형 기반 작업**입니다. 실제 PDF 업로드, 기존 ingest 자동 연결, PDF 뷰어 이동, 서명 URL 발급은 아직 구현되지 않았습니다.

## 1. 로컬 테스트

```bash
cd practice/advanced-rag/instructor-starter-kit
python -m pytest tests/test_source_provenance.py -q
```

테스트는 네트워크 없이 실행할 수 있으며, 성공했다면 실제 콘솔 결과를 기록합니다. 이 문서에 성공 여부를 미리 기입하지 않습니다.

## 2. 기존 데이터 백업 및 DB 마이그레이션

Supabase 프로젝트의 실제 데이터와 Gate C `002_gate_c_documents.sql` 적용 여부를 먼저 확인합니다. **개발/스테이징 DB에서** 백업과 스키마 점검을 마친 후 `supabase/migrations/003_pdf_source_provenance.sql`을 한 번 적용합니다. 운영 DB에는 검증 전에 적용하지 않습니다. 기존 `poc_chunks`는 삭제하지 않으며, 기존 `page` 값에서 `page_start`와 `page_end`를 채웁니다.

실행 후 다음 조회를 사용합니다.

```sql
select count(*) as invalid_page_ranges
from public.poc_chunks
where (page_start is null) <> (page_end is null)
   or (page_start is not null and (page_start < 1 or page_end < page_start));

select count(*) as mapped_pages
from public.poc_chunks
where page_start is not null and page_end is not null;
```

`invalid_page_ranges = 0`이어야 합니다. `mapped_pages`는 기존 데이터에 따라 달라집니다.

## 3. 로컬 PDF 출처 기록 예시

```python
from pathlib import Path
from scripts.source_provenance import source_manifest, chunk_provenance

manifest = source_manifest(Path("approved.pdf"), document_id="manual-01")
chunk = chunk_provenance({"id": "chunk-1", "page": 2, "content": "example"}, document_id="manual-01")
print(manifest["upload_status"])  # NOT_UPLOADED
print(chunk["page_start"])        # 2
```

`storage_path`는 계획된 객체 경로일 뿐 실제 업로드 증거가 아닙니다. 원본 PDF 사용 및 업로드 권한을 확인한 뒤 별도의 서버 측 업로드 절차가 필요합니다.

## 4. 후속 통합을 위한 명시적 제한

- 기존 `scripts/ingest.py` 및 `scripts/pdf_engine.py`는 아직 `source_manifest`를 호출하지 않습니다.
- Gate C `poc_store_chunks`는 기존 `page`를 저장하며 새 페이지 범위 컬럼을 자동 채우지 않습니다. 실제 ingest 연동 시 저장 RPC도 함께 개정해야 합니다.
- Supabase Storage 버킷 생성/업로드 및 접근 권한 검증은 별도 작업입니다.
- 브라우저에 관리자 키를 전달하지 않으며, 서명 URL은 서버에서 권한 검사 후 발급해야 합니다.
- GitHub PR 커밋과 실제 DB 적용 여부는 별개입니다.

검증 기록: 테스트 NOT_RUN / DB 마이그레이션 NOT_RUN / Storage 업로드 NOT_RUN / 브라우저 E2E NOT_RUN.
