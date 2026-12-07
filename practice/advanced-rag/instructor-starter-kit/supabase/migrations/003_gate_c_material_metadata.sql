-- Gate C / C-4 remediation (IMP-47, IMP-48, IMP-49). Additive only: Gate B rows, poc_chunks, poc_match_chunks and
-- the 002 functions are not changed, and no privilege is widened (IMP-46 stays a separate backlog item).
--
-- IMP-48  Material metadata. Whether a document is synthetic training material, and the usage notice printed in it,
--         become explicit document fields. The stored PDF and chunks are untouched: the notice stays in the source
--         text; the query path shows it separately and does not treat it as cited evidence.
-- IMP-49  One RPC call returns ranked candidates for up to 3 query vectors (the question and up to 2 parts of a
--         composite question), so candidate expansion costs no extra embedding or HTTP request.
-- IMP-47  Same active-only filter as poc_match_active_chunks (ACTIVE versions + legacy Gate B rows).

alter table public.poc_documents
  add column material text check (material in ('synthetic', 'real')),
  add column notice   text check (notice is null or length(notice) between 1 and 500);

comment on column public.poc_documents.material is 'synthetic = fictional training material; real = approved real document; null = unclassified';
comment on column public.poc_documents.notice is 'usage notice printed in the document (shown to users, never cited as a fact)';

create or replace function public.poc_match_active_chunks_multi(query_embeddings jsonb, match_count integer default 8,
                                                                include_legacy boolean default true)
returns table(query_index integer, rank integer, id text, source text, page integer, content text,
              similarity double precision, document_id text, document_key text, version integer,
              material text, notice text)
language plpgsql stable security invoker set search_path = public, extensions as $$
begin
  if jsonb_typeof(query_embeddings) is distinct from 'array'
     or jsonb_array_length(query_embeddings) not between 1 and 3 then
    raise exception 'query_embeddings must be a JSON array of 1 to 3 vectors';
  end if;
  return query
  select (q.ord - 1)::integer, m.rk::integer, m.id, m.source, m.page, m.content, m.similarity, m.document_id,
         m.document_key, m.version, m.material, m.notice
  from jsonb_array_elements(query_embeddings) with ordinality as q(vec, ord)
  cross join lateral (
    select c.id, c.source, c.page, c.content, 1 - (c.embedding <=> (q.vec::text)::vector(1536)) as similarity,
           c.document_id, d.document_key, d.version, d.material, d.notice,
           row_number() over (order by c.embedding <=> (q.vec::text)::vector(1536)) as rk
    from public.poc_chunks c
    left join public.poc_documents d on d.doc_id = c.document_id
    where (c.document_id is not null and c.is_active is true and d.state = 'ACTIVE')
       or (include_legacy and c.document_id is null)
    order by c.embedding <=> (q.vec::text)::vector(1536)
    limit least(greatest(match_count, 1), 10)
  ) m
  order by 1, 2;
end
$$;

revoke execute on function public.poc_match_active_chunks_multi(jsonb, integer, boolean) from public, anon, authenticated;
grant execute on function public.poc_match_active_chunks_multi(jsonb, integer, boolean) to service_role;

notify pgrst, 'reload schema';
