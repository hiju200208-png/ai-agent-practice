-- Gate C / C-2: document + version management, active-only retrieval, upload tickets.
-- Apply AFTER supabase/schema.sql, in ONE transaction (scripts/gatec_migrate.py does: begin; this file; checks; commit).
-- Reverse: supabase/migrations/002_gate_c_documents.rollback.sql (drops only what this file adds).
--
-- Compatibility policy (Gate B):
--   * Existing poc_chunks rows are never updated by this migration. The two new columns are nullable/defaulted
--     metadata: document_id stays NULL and is_active stays NULL for the Gate B rows ("legacy chunks").
--   * poc_match_chunks (Gate B RPC) is not touched. NOTE: it searches every row, so it would also return chunks of
--     inactive versions; Gate C retrieval therefore uses poc_match_active_chunks.
--   * poc_match_active_chunks returns chunks of ACTIVE document versions, plus legacy chunks (document_id IS NULL)
--     when include_legacy = true (the default), so the Gate B document stays searchable exactly as before.
--   * A file whose chunk ids already exist as legacy chunks (same SHA-256) is refused at registration
--     (LEGACY_PROTECTED), so a Gate C run can never overwrite a Gate B row.
-- Identity: sha256 = file content (UNIQUE: the same bytes are never two versions); document_key = logical document;
-- (document_key, version) UNIQUE; at most one ACTIVE version per document_key (partial unique index).
-- Re-registering old bytes to "go back" is therefore a DUPLICATE: rollback to an old version is a re-activation,
-- not an upload (not implemented in Gate C).
-- Privileges: service_role only, and only SELECT/INSERT/UPDATE on the new tables (no DELETE/TRUNCATE): everything is
-- revoked first because Supabase default privileges grant new objects to anon/authenticated/service_role. RLS enabled
-- without policies. Existing poc_chunks grants are NOT changed (service_role has DELETE/TRUNCATE there since Gate B).

set search_path = public, extensions;

create table public.poc_documents (
  doc_id          text primary key,                       -- '<document_key>@v<version>'
  document_key    text not null check (length(document_key) between 1 and 120 and document_key !~ '[[:space:]/\\%@]'),
  version         integer not null check (version >= 1),
  sha256          text not null check (sha256 ~ '^[0-9a-f]{64}$'),
  filename        text not null check (length(filename) between 1 and 200),
  size_bytes      bigint not null check (size_bytes > 0),
  origin          text not null check (origin in ('local', 'online')),
  run_id          text not null check (run_id ~ '^[A-Za-z0-9_-]{1,64}$'),   -- isolates test runs (cleanup target)
  state           text not null check (state in ('PROCESSING', 'ACTIVE', 'SUPERSEDED', 'QUALITY_BLOCKED',
                                                 'LOCAL_REQUIRED', 'INVALID', 'FAILED')),
  is_active       boolean generated always as (state = 'ACTIVE') stored,
  reason          text,
  retryable       boolean not null default false,
  message         text,
  parser          text,
  parser_version  text,
  chunk_count     integer not null default 0 check (chunk_count >= 0),
  storage_bucket  text,
  storage_path    text,
  attempts        integer not null default 1,
  deadline_at     timestamptz,                            -- PROCESSING past this = interrupted (takeover allowed)
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  processed_at    timestamptz,
  constraint poc_documents_sha256_key unique (sha256),
  constraint poc_documents_key_version_key unique (document_key, version)
);
create unique index poc_documents_one_active on public.poc_documents (document_key) where state = 'ACTIVE';
create index poc_documents_run on public.poc_documents (run_id);

create table public.poc_uploads (
  upload_id       uuid primary key,
  secret_sha256   text not null check (secret_sha256 ~ '^[0-9a-f]{64}$'),  -- only the hash of the ticket secret
  bucket          text not null,
  object_path     text not null unique check (object_path ~ '^[A-Za-z0-9_-]+/[0-9a-f-]{36}\.pdf$'),
  filename        text not null check (length(filename) between 1 and 200),
  document_key    text not null,
  declared_bytes  bigint not null check (declared_bytes > 0),
  run_id          text not null check (run_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  state           text not null default 'ISSUED' check (state in ('ISSUED', 'CLAIMED', 'COMPLETED', 'REJECTED', 'EXPIRED')),
  result          text,
  doc_id          text references public.poc_documents (doc_id),
  expires_at      timestamptz not null,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);
create index poc_uploads_run on public.poc_uploads (run_id);

alter table public.poc_chunks add column document_id text references public.poc_documents (doc_id);
alter table public.poc_chunks add column is_active boolean;
create index poc_chunks_document on public.poc_chunks (document_id);

alter table public.poc_documents enable row level security;
alter table public.poc_uploads enable row level security;
revoke all on public.poc_documents, public.poc_uploads from public, anon, authenticated, service_role;
grant select, insert, update on public.poc_documents, public.poc_uploads to service_role;

-- Register a version atomically (advisory lock per document_key; SHA unique as the backstop).
-- Returns registration: NEW_DOCUMENT | NEW_VERSION | RETRY | TAKEOVER | DUPLICATE | LEGACY_PROTECTED
create or replace function public.poc_register_document(
  p_document_key text, p_sha256 text, p_filename text, p_size bigint, p_origin text, p_run_id text,
  p_deadline_s integer default 120, p_storage_bucket text default null, p_storage_path text default null)
returns jsonb language plpgsql security invoker set search_path = public, extensions as $$
declare
  existing public.poc_documents;
  next_version integer;
  new_id text;
begin
  perform pg_advisory_xact_lock(hashtextextended('poc_documents:' || p_document_key, 0));
  perform pg_advisory_xact_lock(hashtextextended('poc_sha:' || p_sha256, 0));
  if exists (select 1 from public.poc_chunks c where c.id like p_sha256 || ':%' and c.document_id is null) then
    return jsonb_build_object('registration', 'LEGACY_PROTECTED', 'document', null);
  end if;
  select * into existing from public.poc_documents where sha256 = p_sha256 for update;
  if found then
    if existing.state = 'FAILED' and existing.retryable then
      update public.poc_documents set state = 'PROCESSING', reason = null, message = null, retryable = false,
        attempts = attempts + 1, deadline_at = now() + make_interval(secs => p_deadline_s), updated_at = now()
        where doc_id = existing.doc_id returning * into existing;
      return jsonb_build_object('registration', 'RETRY', 'document', to_jsonb(existing));
    elsif existing.state = 'PROCESSING' and existing.deadline_at < now() then
      update public.poc_documents set attempts = attempts + 1,
        deadline_at = now() + make_interval(secs => p_deadline_s), updated_at = now()
        where doc_id = existing.doc_id returning * into existing;
      return jsonb_build_object('registration', 'TAKEOVER', 'document', to_jsonb(existing));
    end if;
    return jsonb_build_object('registration', 'DUPLICATE', 'document', to_jsonb(existing));
  end if;
  select coalesce(max(version), 0) + 1 into next_version from public.poc_documents where document_key = p_document_key;
  new_id := p_document_key || '@v' || next_version;
  insert into public.poc_documents (doc_id, document_key, version, sha256, filename, size_bytes, origin, run_id, state,
                                    storage_bucket, storage_path, deadline_at)
    values (new_id, p_document_key, next_version, p_sha256, p_filename, p_size, p_origin, p_run_id, 'PROCESSING',
            p_storage_bucket, p_storage_path, now() + make_interval(secs => p_deadline_s))
    returning * into existing;
  return jsonb_build_object('registration', case when next_version = 1 then 'NEW_DOCUMENT' else 'NEW_VERSION' end,
                            'document', to_jsonb(existing));
end $$;

-- Store chunks of ONE document version (inactive until activation). Rows whose id exists for another document or as
-- a legacy chunk are never touched: the call fails and nothing of this batch is written.
create or replace function public.poc_store_chunks(p_doc_id text, p_rows jsonb)
returns integer language plpgsql security invoker set search_path = public, extensions as $$
declare
  d public.poc_documents;
  n integer;
  foreign_rows integer;
begin
  select * into d from public.poc_documents where doc_id = p_doc_id for update;
  if not found or d.state <> 'PROCESSING' then
    raise exception 'document % is not PROCESSING', p_doc_id using errcode = 'P0001';
  end if;
  select count(*) into foreign_rows from jsonb_array_elements(p_rows) r
    join public.poc_chunks c on c.id = r->>'id'
    where c.document_id is distinct from p_doc_id;
  if foreign_rows > 0 then
    raise exception 'chunk ids belong to another document or to legacy rows' using errcode = 'P0001';
  end if;
  if exists (select 1 from jsonb_array_elements(p_rows) r where r->>'id' not like d.sha256 || ':%') then
    raise exception 'chunk id does not carry the document sha256' using errcode = 'P0001';
  end if;
  insert into public.poc_chunks (id, source, page, content, embedding, document_id, is_active)
    select r->>'id', r->>'source', (r->>'page')::integer, r->>'content', (r->'embedding')::text::vector, p_doc_id, false
    from jsonb_array_elements(p_rows) r
  on conflict (id) do update set source = excluded.source, page = excluded.page, content = excluded.content,
    embedding = excluded.embedding, is_active = false
    where public.poc_chunks.document_id = p_doc_id;
  get diagnostics n = row_count;
  return n;
end $$;

-- Activate a fully stored version: checks the stored chunk count and vector dimension first, then (one transaction)
-- supersedes the previous ACTIVE version and flips chunk visibility. Never activates a partial version.
create or replace function public.poc_activate_document(p_doc_id text, p_expected_chunks integer,
                                                         p_parser text default null, p_parser_version text default null)
returns jsonb language plpgsql security invoker set search_path = public, extensions as $$
declare
  d public.poc_documents;
  stored integer;
  bad_dims integer;
  old_ids text[];
begin
  select * into d from public.poc_documents where doc_id = p_doc_id;
  if not found then raise exception 'unknown document %', p_doc_id using errcode = 'P0001'; end if;
  perform pg_advisory_xact_lock(hashtextextended('poc_documents:' || d.document_key, 0));
  select * into d from public.poc_documents where doc_id = p_doc_id for update;
  if d.state <> 'PROCESSING' then
    raise exception 'document % is %, not PROCESSING', p_doc_id, d.state using errcode = 'P0001';
  end if;
  select count(*), count(*) filter (where vector_dims(embedding) <> 1536) into stored, bad_dims
    from public.poc_chunks where document_id = p_doc_id;
  if p_expected_chunks < 1 or stored <> p_expected_chunks or bad_dims > 0 then
    raise exception 'stored chunks % (bad dims %) <> expected %', stored, bad_dims, p_expected_chunks using errcode = 'P0001';
  end if;
  select coalesce(array_agg(doc_id order by version), '{}') into old_ids from public.poc_documents
    where document_key = d.document_key and state = 'ACTIVE' and doc_id <> p_doc_id;
  update public.poc_chunks set is_active = false where document_id = any(old_ids);
  update public.poc_documents set state = 'SUPERSEDED', updated_at = now() where doc_id = any(old_ids);
  update public.poc_chunks set is_active = true where document_id = p_doc_id;
  update public.poc_documents set state = 'ACTIVE', chunk_count = stored, reason = null, retryable = false,
    parser = coalesce(p_parser, parser), parser_version = coalesce(p_parser_version, parser_version),
    message = 'stored ' || stored || ' chunks; ACTIVE', processed_at = now(), updated_at = now()
    where doc_id = p_doc_id;
  return jsonb_build_object('doc_id', p_doc_id, 'chunks', stored, 'superseded', to_jsonb(old_ids));
end $$;

-- Gate C retrieval: ACTIVE versions only (+ legacy Gate B rows unless include_legacy = false).
create or replace function public.poc_match_active_chunks(query_embedding vector(1536), match_count integer default 4,
                                                          include_legacy boolean default true)
returns table(id text, source text, page integer, content text, similarity double precision, document_id text,
              document_key text, version integer)
language sql stable security invoker set search_path = public, extensions as $$
  select c.id, c.source, c.page, c.content, 1 - (c.embedding <=> query_embedding), c.document_id, d.document_key, d.version
  from public.poc_chunks c
  left join public.poc_documents d on d.doc_id = c.document_id
  where (c.document_id is not null and c.is_active is true and d.state = 'ACTIVE')
     or (include_legacy and c.document_id is null)
  order by c.embedding <=> query_embedding
  limit least(greatest(match_count, 1), 10)
$$;

-- C-10 read-only consistency report.
create or replace function public.poc_consistency()
returns jsonb language sql stable security invoker set search_path = public, extensions as $$
  select jsonb_build_object(
    'documents', (select count(*) from public.poc_documents),
    'active_documents', (select count(*) from public.poc_documents where state = 'ACTIVE'),
    'legacy_chunks', (select count(*) from public.poc_chunks where document_id is null),
    'document_chunks', (select count(*) from public.poc_chunks where document_id is not null),
    'searchable_chunks', (select count(*) from public.poc_chunks c left join public.poc_documents d on d.doc_id = c.document_id
                          where (c.document_id is not null and c.is_active and d.state = 'ACTIVE') or c.document_id is null),
    'problems', coalesce((select jsonb_agg(p) from (
        select 'more than one ACTIVE version: ' || document_key as p from public.poc_documents
          where state = 'ACTIVE' group by document_key having count(*) > 1
        union all
        select 'ACTIVE chunk count mismatch: ' || d.doc_id from public.poc_documents d
          where d.state = 'ACTIVE' and d.chunk_count <> (select count(*) from public.poc_chunks c where c.document_id = d.doc_id)
        union all
        select 'active chunk of a non-ACTIVE document: ' || c.id from public.poc_chunks c
          join public.poc_documents d on d.doc_id = c.document_id where c.is_active and d.state <> 'ACTIVE'
        union all
        select 'inactive chunk of an ACTIVE document: ' || c.id from public.poc_chunks c
          join public.poc_documents d on d.doc_id = c.document_id where c.is_active is not true and d.state = 'ACTIVE'
        union all
        select 'chunk id without its document sha256: ' || c.id from public.poc_chunks c
          join public.poc_documents d on d.doc_id = c.document_id where c.id not like d.sha256 || ':%'
        union all
        select 'embedding dimension <> 1536: ' || c.id from public.poc_chunks c where vector_dims(c.embedding) <> 1536
        union all
        select 'legacy chunk with is_active set: ' || c.id from public.poc_chunks c where c.document_id is null and c.is_active is not null
      ) x), '[]'::jsonb))
$$;

revoke execute on function public.poc_register_document(text, text, text, bigint, text, text, integer, text, text),
  public.poc_store_chunks(text, jsonb), public.poc_activate_document(text, integer, text, text),
  public.poc_match_active_chunks(vector, integer, boolean), public.poc_consistency()
  from public, anon, authenticated;
grant execute on function public.poc_register_document(text, text, text, bigint, text, text, integer, text, text),
  public.poc_store_chunks(text, jsonb), public.poc_activate_document(text, integer, text, text),
  public.poc_match_active_chunks(vector, integer, boolean), public.poc_consistency()
  to service_role;
