-- Gate D: integrated agent (additive only). Gate B rows, poc_chunks data, poc_match_chunks, the 002/003 functions and
-- existing privileges are not changed (IMP-46 stays a separate backlog item). New tables: RLS on, no policies,
-- service_role gets SELECT/INSERT/UPDATE only (no DELETE / TRUNCATE).
--
--  pg_trgm keyword channel   trigram GIN index on poc_chunks.content (index only, rows unchanged) + poc_match_hybrid
--  agent state               threads (owner, lease, status), paid-call ledger, cumulative usage caps, LangGraph
--                            checkpoints/writes, memory (context notes, conversation turns), run events
--  online metadata (IMP-52)  poc_uploads.material / notice (ticket carries the classification to registration)

create extension if not exists pg_trgm with schema extensions;
create index if not exists poc_chunks_content_trgm on public.poc_chunks using gin (content extensions.gin_trgm_ops);

alter table public.poc_uploads
  add column material text check (material in ('synthetic', 'real')),
  add column notice   text check (notice is null or length(notice) between 1 and 500);

create table public.poc_agent_threads (
  thread_id        text primary key check (thread_id ~ '^[0-9a-f-]{36}$'),
  owner            text not null check (owner ~ '^[0-9a-f]{32}$'),
  status           text not null check (status in ('RUNNING', 'DONE', 'ABSTAINED', 'BLOCKED', 'STOPPED', 'CANCELLED',
                                                   'FAILED', 'INTERRUPTED', 'UNCERTAIN')),
  run_id           text,
  lease_owner      text,
  lease_until      timestamptz,
  cancel_requested boolean not null default false,
  attempts         integer not null default 1,
  question_sha     text check (question_sha is null or question_sha ~ '^[0-9a-f]{64}$'),
  result           jsonb,
  error            jsonb,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);
create index poc_agent_threads_owner on public.poc_agent_threads (owner);

create table public.poc_agent_calls (
  run_id     text not null,
  call_key   text not null,
  kind       text not null check (kind in ('embedding', 'llm', 'langsmith_trace')),
  scope      text not null,
  status     text not null check (status in ('PENDING', 'DONE', 'FAILED', 'UNCERTAIN')),
  result     jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (run_id, call_key)
);

create table public.poc_agent_usage (
  scope text not null,
  kind  text not null,
  used  integer not null default 0 check (used >= 0),
  primary key (scope, kind)
);

create table public.poc_agent_checkpoints (
  thread_id            text not null,
  checkpoint_ns        text not null default '',
  checkpoint_id        text not null,
  parent_checkpoint_id text,
  type                 text not null,
  checkpoint           text not null,
  metadata             jsonb not null default '{}'::jsonb,
  created_at           timestamptz not null default now(),
  primary key (thread_id, checkpoint_ns, checkpoint_id)
);

create table public.poc_agent_writes (
  thread_id     text not null,
  checkpoint_ns text not null default '',
  checkpoint_id text not null,
  task_id       text not null,
  idx           integer not null,
  channel       text not null,
  type          text not null,
  value         text not null,
  task_path     text not null default '',
  created_at    timestamptz not null default now(),
  primary key (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

create table public.poc_agent_memory (
  owner      text not null check (owner ~ '^[0-9a-f]{32}$'),
  ref        text not null check (ref ~ '^[0-9a-f]{64}$'),
  thread_id  text not null,
  kind       text not null check (kind in ('context', 'turn')),
  content    text not null check (length(content) <= 200000),
  created_at timestamptz not null default now(),
  primary key (owner, ref)
);
create index poc_agent_memory_thread on public.poc_agent_memory (owner, thread_id, kind, created_at);

create table public.poc_agent_events (
  thread_id  text not null,
  run_id     text not null,
  seq        integer not null,
  node       text not null,
  payload    jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  primary key (thread_id, run_id, seq)
);

alter table public.poc_agent_threads enable row level security;
alter table public.poc_agent_calls enable row level security;
alter table public.poc_agent_usage enable row level security;
alter table public.poc_agent_checkpoints enable row level security;
alter table public.poc_agent_writes enable row level security;
alter table public.poc_agent_memory enable row level security;
alter table public.poc_agent_events enable row level security;
revoke all on public.poc_agent_threads, public.poc_agent_calls, public.poc_agent_usage, public.poc_agent_checkpoints,
  public.poc_agent_writes, public.poc_agent_memory, public.poc_agent_events from public, anon, authenticated, service_role;
grant select, insert, update on public.poc_agent_threads, public.poc_agent_calls, public.poc_agent_usage,
  public.poc_agent_checkpoints, public.poc_agent_writes, public.poc_agent_memory, public.poc_agent_events to service_role;

-- ---------------- thread lease / status ----------------
create or replace function public.poc_agent_claim(p_thread_id text, p_owner text, p_lease_owner text, p_lease_s integer,
                                                  p_create boolean, p_question_sha text default null, p_run_id text default null)
returns jsonb language plpgsql security invoker set search_path = public as $$
declare t public.poc_agent_threads;
begin
  perform pg_advisory_xact_lock(hashtextextended('poc_agent_thread:' || p_thread_id, 0));
  select * into t from public.poc_agent_threads where thread_id = p_thread_id for update;
  if not found then
    if not p_create then return jsonb_build_object('result', 'NOT_FOUND'); end if;
    insert into public.poc_agent_threads (thread_id, owner, status, run_id, lease_owner, lease_until, question_sha)
    values (p_thread_id, p_owner, 'RUNNING', p_run_id, p_lease_owner, now() + make_interval(secs => greatest(p_lease_s, 1)),
            p_question_sha);
    return jsonb_build_object('result', 'NEW');
  end if;
  if t.owner <> p_owner then return jsonb_build_object('result', 'FORBIDDEN'); end if;
  if t.status in ('DONE', 'ABSTAINED', 'BLOCKED', 'STOPPED', 'CANCELLED') then
    return jsonb_build_object('result', 'COMPLETED', 'status', t.status);
  end if;
  if t.status = 'UNCERTAIN' then return jsonb_build_object('result', 'UNCERTAIN'); end if;
  if t.status = 'RUNNING' and t.lease_until > now() and t.lease_owner is distinct from p_lease_owner then
    return jsonb_build_object('result', 'BUSY');
  end if;
  update public.poc_agent_threads set status = 'RUNNING', lease_owner = p_lease_owner,
         lease_until = now() + make_interval(secs => greatest(p_lease_s, 1)), attempts = attempts + 1,
         cancel_requested = false, updated_at = now()
   where thread_id = p_thread_id;
  return jsonb_build_object('result', 'RESUME', 'previous_status', t.status);
end $$;

create or replace function public.poc_agent_renew(p_thread_id text, p_lease_owner text, p_lease_s integer)
returns boolean language sql security invoker set search_path = public as $$
  with u as (update public.poc_agent_threads set lease_until = now() + make_interval(secs => greatest(p_lease_s, 1)),
                    updated_at = now()
              where thread_id = p_thread_id and lease_owner = p_lease_owner and status = 'RUNNING' returning 1)
  select exists (select 1 from u);
$$;

create or replace function public.poc_agent_release(p_thread_id text, p_lease_owner text, p_status text,
                                                    p_result jsonb default null, p_error jsonb default null)
returns boolean language sql security invoker set search_path = public as $$
  with u as (update public.poc_agent_threads set status = p_status, lease_owner = null, lease_until = null,
                    result = p_result, error = p_error, updated_at = now()
              where thread_id = p_thread_id and lease_owner = p_lease_owner returning 1)
  select exists (select 1 from u);
$$;

create or replace function public.poc_agent_cancel(p_thread_id text, p_owner text)
returns text language plpgsql security invoker set search_path = public as $$
declare t public.poc_agent_threads;
begin
  select * into t from public.poc_agent_threads where thread_id = p_thread_id for update;
  if not found or t.owner <> p_owner then return 'NOT_FOUND'; end if;
  if t.status in ('DONE', 'ABSTAINED', 'BLOCKED', 'STOPPED', 'CANCELLED') then return 'ALREADY_FINAL'; end if;
  update public.poc_agent_threads set cancel_requested = true, updated_at = now() where thread_id = p_thread_id;
  return 'REQUESTED';
end $$;

-- ---------------- paid-call ledger + cumulative caps ----------------
create or replace function public.poc_agent_begin_call(p_run_id text, p_call_key text, p_kind text, p_scope text,
                                                       p_cap integer default null)
returns jsonb language plpgsql security invoker set search_path = public as $$
declare c public.poc_agent_calls; u integer;
begin
  perform pg_advisory_xact_lock(hashtextextended('poc_agent_usage:' || p_scope || ':' || p_kind, 0));
  select * into c from public.poc_agent_calls where run_id = p_run_id and call_key = p_call_key for update;
  if found then
    if c.status = 'DONE' then return jsonb_build_object('status', 'DONE', 'result', c.result); end if;
    if c.status in ('PENDING', 'UNCERTAIN') then return jsonb_build_object('status', 'UNCERTAIN'); end if;
  end if;
  select used into u from public.poc_agent_usage where scope = p_scope and kind = p_kind for update;
  u := coalesce(u, 0);
  if p_cap is not null and u >= p_cap then return jsonb_build_object('status', 'CAP', 'used', u); end if;
  insert into public.poc_agent_usage (scope, kind, used) values (p_scope, p_kind, 1)
    on conflict (scope, kind) do update set used = public.poc_agent_usage.used + 1;
  insert into public.poc_agent_calls (run_id, call_key, kind, scope, status) values (p_run_id, p_call_key, p_kind, p_scope, 'PENDING')
    on conflict (run_id, call_key) do update set status = 'PENDING', result = null, updated_at = now();
  return jsonb_build_object('status', 'GO', 'used', u + 1);
end $$;

create or replace function public.poc_agent_end_call(p_run_id text, p_call_key text, p_status text, p_result jsonb default null)
returns void language sql security invoker set search_path = public as $$
  update public.poc_agent_calls set status = p_status, result = p_result, updated_at = now()
   where run_id = p_run_id and call_key = p_call_key and p_status in ('DONE', 'FAILED', 'UNCERTAIN');
$$;

-- ---------------- hybrid retrieval (vector + pg_trgm keyword) ----------------
create or replace function public.poc_match_hybrid(query_embedding jsonb, query_terms jsonb default '[]'::jsonb,
                                                   match_count integer default 8, p_materials text[] default null,
                                                   include_legacy boolean default true)
returns table(channel text, rank integer, id text, source text, page integer, content text, similarity double precision,
              keyword_score double precision, document_id text, document_key text, version integer, material text,
              notice text)
language plpgsql stable security invoker set search_path = public, extensions as $$
declare k integer := least(greatest(match_count, 1), 10);
begin
  if query_terms is not null and jsonb_typeof(query_terms) <> 'array' then
    raise exception 'query_terms must be a JSON array';
  end if;
  return query
  with pool as (
    select c.id, c.source, c.page, c.content, c.embedding, c.document_id, d.document_key, d.version, d.material, d.notice
    from public.poc_chunks c left join public.poc_documents d on d.doc_id = c.document_id
    where (c.document_id is not null and c.is_active is true and d.state = 'ACTIVE'
           and (p_materials is null or d.material = any (p_materials)))
       or (include_legacy and p_materials is null and c.document_id is null)
  ),
  terms as (
    select distinct t from jsonb_array_elements_text(coalesce(query_terms, '[]'::jsonb)) as t
    where t ~ '^[가-힣A-Za-z0-9]{2,30}$' limit 8
  ),
  idf as (
    select t.t, ln(1 + ((select count(*) from pool) + 1)::double precision
                       / ((select count(*) from pool p where p.content ilike '%' || t.t || '%') + 1)) as w
    from terms t
  ),
  vec as (
    select 'vector'::text as channel, (row_number() over (order by p.embedding <=> (query_embedding::text)::vector(1536)))::integer as rank,
           p.id, p.source, p.page, p.content, 1 - (p.embedding <=> (query_embedding::text)::vector(1536)) as similarity,
           null::double precision as keyword_score, p.document_id, p.document_key, p.version, p.material, p.notice
    from pool p
    where query_embedding is not null and jsonb_typeof(query_embedding) = 'array'
    order by p.embedding <=> (query_embedding::text)::vector(1536)
    limit k
  ),
  kw as (
    select s.*, (row_number() over (order by s.keyword_score desc, s.id))::integer as rank from (
      select p.id, p.source, p.page, p.content, p.document_id, p.document_key, p.version, p.material, p.notice,
             sum(i.w) + 0.1 * max(extensions.word_similarity((select string_agg(t, ' ') from terms), p.content)) as keyword_score
      from pool p join idf i on p.content ilike '%' || i.t || '%'
      group by p.id, p.source, p.page, p.content, p.document_id, p.document_key, p.version, p.material, p.notice
    ) s order by s.keyword_score desc, s.id limit k
  )
  select v.channel, v.rank, v.id, v.source, v.page, v.content, v.similarity, v.keyword_score, v.document_id, v.document_key,
         v.version, v.material, v.notice from vec v
  union all
  select 'keyword', w.rank, w.id, w.source, w.page, w.content, null, w.keyword_score, w.document_id, w.document_key,
         w.version, w.material, w.notice from kw w
  order by 1 desc, 2;
end $$;

create or replace function public.poc_agent_corpus(p_materials text[] default null, include_legacy boolean default true)
returns table(id text, source text, page integer, content text, document_id text, document_key text, version integer,
              material text, notice text)
language sql stable security invoker set search_path = public as $$
  select c.id, c.source, c.page, c.content, c.document_id, d.document_key, d.version, d.material, d.notice
  from public.poc_chunks c left join public.poc_documents d on d.doc_id = c.document_id
  where (c.document_id is not null and c.is_active is true and d.state = 'ACTIVE' and (p_materials is null or d.material = any (p_materials)))
     or (include_legacy and p_materials is null and c.document_id is null)
  order by c.id limit 2000;
$$;

create or replace function public.poc_agent_get_chunks(p_ids text[])
returns table(id text, source text, page integer, content text, document_id text, document_key text, version integer,
              material text, notice text)
language sql stable security invoker set search_path = public as $$
  select c.id, c.source, c.page, c.content, c.document_id, d.document_key, d.version, d.material, d.notice
  from public.poc_chunks c left join public.poc_documents d on d.doc_id = c.document_id
  where c.id = any (p_ids[1:8])
    and ((c.document_id is not null and c.is_active is true and d.state = 'ACTIVE') or c.document_id is null);
$$;

create or replace function public.poc_agent_document_status(p_document_key text)
returns jsonb language sql stable security invoker set search_path = public as $$
  select coalesce(jsonb_agg(jsonb_build_object('doc_id', doc_id, 'document_key', document_key, 'version', version,
                                               'state', state, 'material', material, 'chunk_count', chunk_count)
                            order by version), '[]'::jsonb)
  from public.poc_documents where document_key = p_document_key;
$$;

do $$
declare f text;
begin
  foreach f in array array[
    'public.poc_agent_claim(text,text,text,integer,boolean,text,text)', 'public.poc_agent_renew(text,text,integer)',
    'public.poc_agent_release(text,text,text,jsonb,jsonb)', 'public.poc_agent_cancel(text,text)',
    'public.poc_agent_begin_call(text,text,text,text,integer)', 'public.poc_agent_end_call(text,text,text,jsonb)',
    'public.poc_match_hybrid(jsonb,jsonb,integer,text[],boolean)', 'public.poc_agent_corpus(text[],boolean)',
    'public.poc_agent_get_chunks(text[])', 'public.poc_agent_document_status(text)'] loop
    execute format('revoke execute on function %s from public, anon, authenticated', f);
    execute format('grant execute on function %s to service_role', f);
  end loop;
end $$;

notify pgrst, 'reload schema';
