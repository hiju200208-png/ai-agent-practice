-- Reverse of 004_gate_d_agent.sql: removes only Gate D objects (agent tables and functions, the trigram index and the
-- poc_uploads metadata columns). Gate B/C rows and functions are untouched. The pg_trgm extension is left installed
-- (harmless; dropping it could affect objects created outside this PoC); drop it manually only if 004 created it.

drop function if exists public.poc_agent_claim(text,text,text,integer,boolean,text,text);
drop function if exists public.poc_agent_renew(text,text,integer);
drop function if exists public.poc_agent_release(text,text,text,jsonb,jsonb);
drop function if exists public.poc_agent_cancel(text,text);
drop function if exists public.poc_agent_begin_call(text,text,text,text,integer);
drop function if exists public.poc_agent_end_call(text,text,text,jsonb);
drop function if exists public.poc_match_hybrid(jsonb,jsonb,integer,text[],boolean);
drop function if exists public.poc_agent_corpus(text[],boolean);
drop function if exists public.poc_agent_get_chunks(text[]);
drop function if exists public.poc_agent_document_status(text);
drop table if exists public.poc_agent_events, public.poc_agent_memory, public.poc_agent_writes, public.poc_agent_checkpoints,
  public.poc_agent_usage, public.poc_agent_calls, public.poc_agent_threads;
drop index if exists public.poc_chunks_content_trgm;
alter table public.poc_uploads drop column if exists material, drop column if exists notice;
notify pgrst, 'reload schema';
