-- Chapter 01 PDF provenance: additive only. Run AFTER 002_gate_c_documents.sql.
-- Existing document identifiers, rows, embedding dimensions, and RPC signatures are unchanged.
-- This migration does not upload PDFs or create a public Storage bucket.
begin;

alter table public.poc_documents
  add column if not exists source_url text,
  add column if not exists storage_verified_at timestamptz;

alter table public.poc_chunks
  add column if not exists page_start integer,
  add column if not exists page_end integer;

-- Backfill from the existing 1-based page value, including legacy rows.
update public.poc_chunks
set page_start = page
where page_start is null and page >= 1;
update public.poc_chunks
set page_end = page
where page_end is null and page >= 1;

-- Nullable for legacy/unknown-page data, but prohibit invalid new ranges.
alter table public.poc_chunks
  add constraint poc_chunks_page_range_valid
  check (
    (page_start is null and page_end is null)
    or (page_start is not null and page_end is not null
        and page_start >= 1 and page_end >= page_start)
  );

-- No public/anon/authenticated access to provenance metadata.
-- Existing RLS and service_role permissions remain unchanged.
commit;
