create extension if not exists vector with schema extensions;
set search_path = public, extensions;
create table if not exists public.poc_chunks (
 id text primary key, source text not null, page integer not null,
 content text not null, embedding vector(1536) not null
);
alter table public.poc_chunks enable row level security;
revoke all on public.poc_chunks from public, anon, authenticated;
grant select, insert, update on public.poc_chunks to service_role;
create or replace function public.poc_match_chunks(query_embedding vector(1536), match_count integer default 4)
returns table(id text, source text, page integer, content text, similarity double precision)
language sql stable security invoker set search_path = public, extensions
as $$ select c.id,c.source,c.page,c.content,1-(c.embedding <=> query_embedding)
from public.poc_chunks c order by c.embedding <=> query_embedding limit least(greatest(match_count,1),10) $$;
revoke execute on function public.poc_match_chunks(vector,integer) from public, anon, authenticated;
grant execute on function public.poc_match_chunks(vector,integer) to service_role;
