-- Rollback of 003: removes only what 003 added. Data in other columns, Gate B rows and 002 objects are untouched.
drop function if exists public.poc_match_active_chunks_multi(jsonb, integer, boolean);
alter table public.poc_documents drop column if exists notice, drop column if exists material;
notify pgrst, 'reload schema';
