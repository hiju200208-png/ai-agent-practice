-- Reverse of 002_gate_c_documents.sql. Run in ONE transaction, only after a backup.
-- DATA LOSS: drops every Gate C document/upload record and every chunk row that belongs to a Gate C document
-- (document_id IS NOT NULL). Legacy Gate B rows (document_id IS NULL) are kept with their original columns; the two
-- added columns are dropped, which restores the Gate B table shape exactly. Storage objects are NOT touched.
set search_path = public, extensions;
drop function if exists public.poc_consistency();
drop function if exists public.poc_match_active_chunks(vector, integer, boolean);
drop function if exists public.poc_activate_document(text, integer, text, text);
drop function if exists public.poc_store_chunks(text, jsonb);
drop function if exists public.poc_register_document(text, text, text, bigint, text, text, integer, text, text);
delete from public.poc_chunks where document_id is not null;
drop index if exists public.poc_chunks_document;
alter table public.poc_chunks drop column if exists is_active;
alter table public.poc_chunks drop column if exists document_id;
drop table if exists public.poc_uploads;
drop table if exists public.poc_documents;
