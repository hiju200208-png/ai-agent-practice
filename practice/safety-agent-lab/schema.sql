CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS documents (
  id text PRIMARY KEY,
  category text NOT NULL CHECK(category IN ('fall','equipment','management','accidents')),
  title text NOT NULL, source_url text NOT NULL,
  active_version bigint
);
CREATE TABLE IF NOT EXISTS versions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id text NOT NULL REFERENCES documents(id),
  sha256 text NOT NULL, processing_version text NOT NULL,
  file_path text NOT NULL, created_at timestamptz DEFAULT now(),
  UNIQUE(document_id,sha256,processing_version),
  UNIQUE(document_id,id)
);
DO $$ BEGIN
  IF NOT EXISTS (
    SELECT FROM pg_constraint WHERE conrelid='public.documents'::regclass
      AND conname='documents_active_version_same_document'
  ) THEN
    ALTER TABLE documents ADD CONSTRAINT documents_active_version_same_document
      FOREIGN KEY (id, active_version) REFERENCES versions(document_id,id);
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS pages (
  version_id bigint REFERENCES versions(id), page int CHECK(page>0),
  raw_text text NOT NULL, PRIMARY KEY(version_id,page)
);
CREATE TABLE IF NOT EXISTS chunks (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  version_id bigint NOT NULL, page int NOT NULL, chunk_index int NOT NULL CHECK(chunk_index>=0),
  content text NOT NULL, embedding vector(1536) NOT NULL,
  FOREIGN KEY(version_id,page) REFERENCES pages(version_id,page),
  UNIQUE(version_id,page,chunk_index)
);
-- Chapter 15 FIX-05/06/07 (additive migration). Rows created before it keep their meaning:
-- a version is READY, a page is plain text and a chunk is a baseline text chunk.
ALTER TABLE versions ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'READY';
ALTER TABLE versions ADD COLUMN IF NOT EXISTS pages_total int;
ALTER TABLE versions ADD COLUMN IF NOT EXISTS pages_done int NOT NULL DEFAULT 0;
ALTER TABLE versions ADD COLUMN IF NOT EXISTS detail jsonb NOT NULL DEFAULT '{}';
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.versions'::regclass AND conname='versions_status_check') THEN
    ALTER TABLE versions ADD CONSTRAINT versions_status_check CHECK(status IN ('PROCESSING','READY','FAILED'));
  END IF;
END $$;
ALTER TABLE pages ADD COLUMN IF NOT EXISTS page_type text NOT NULL DEFAULT 'text';
ALTER TABLE pages ADD COLUMN IF NOT EXISTS analysis jsonb NOT NULL DEFAULT '{}';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS content_type text NOT NULL DEFAULT 'text';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS chunking_strategy text NOT NULL DEFAULT 'baseline';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS metadata jsonb NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS pipeline_runs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id text NOT NULL, action text NOT NULL, status text NOT NULL,
  detail jsonb NOT NULL, created_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS agent_runs (
  trace_id text PRIMARY KEY, question text NOT NULL, result jsonb NOT NULL,
  created_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS evaluation_runs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  dataset_sha text NOT NULL, result jsonb NOT NULL, created_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS feedback (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  trace_id text REFERENCES agent_runs(trace_id), helpful boolean,
  note text, created_at timestamptz DEFAULT now()
);

-- The startup script provisions safety_reader with a generated password first.
CREATE TABLE IF NOT EXISTS lab_budget (
  id smallint PRIMARY KEY CHECK(id=1),
  max_calls bigint NOT NULL CHECK(max_calls>=0),
  used_calls bigint NOT NULL DEFAULT 0 CHECK(used_calls>=0)
);
INSERT INTO lab_budget(id,max_calls) VALUES(1,1500) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS lab_usage (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  trace_id text,
  kind text NOT NULL CHECK(kind IN (
    'ingestion_embedding_calls','query_embedding_calls','llm_generation_calls',
    'failed_calls','retry_calls','input_tokens','output_tokens'
  )),
  amount bigint NOT NULL CHECK(amount>=0),
  simulated boolean NOT NULL DEFAULT true CHECK(simulated),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS lab_usage_trace_idx ON lab_usage(trace_id);

CREATE OR REPLACE FUNCTION reserve_safety_call(call_kind text, call_trace text)
RETURNS boolean
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF call_kind NOT IN ('ingestion_embedding_calls','query_embedding_calls','llm_generation_calls') THEN
    RAISE EXCEPTION 'Invalid call type';
  END IF;
  UPDATE public.lab_budget SET used_calls=used_calls+1 WHERE id=1 AND used_calls<max_calls;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO public.lab_usage(kind,trace_id,amount) VALUES(call_kind, call_trace, 1);
  RETURN true;
END $$;

-- Allow the otherwise read-only MCP account to reserve query telemetry only.
CREATE OR REPLACE FUNCTION reserve_safety_query(call_trace text)
RETURNS boolean
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$ SELECT public.reserve_safety_call('query_embedding_calls', call_trace) $$;

-- Provider (REAL_DATA/LIVE) usage is billable, so it is recorded with simulated=false
-- against a separate budget whose limits start at 0. Only an instructor sets them
-- (scripts/live_budget.py) after the PM approves call and token limits.
ALTER TABLE lab_usage DROP CONSTRAINT IF EXISTS lab_usage_simulated_check;
CREATE TABLE IF NOT EXISTS live_budget (
  kind text PRIMARY KEY CHECK(kind IN (
    'ingestion_embedding_calls','query_embedding_calls','llm_generation_calls',
    'input_tokens','output_tokens'
  )),
  max_amount bigint NOT NULL DEFAULT 0 CHECK(max_amount>=0),
  used_amount bigint NOT NULL DEFAULT 0 CHECK(used_amount>=0)
);
INSERT INTO live_budget(kind) VALUES
  ('ingestion_embedding_calls'),('query_embedding_calls'),('llm_generation_calls'),
  ('input_tokens'),('output_tokens')
ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION reserve_live_call(call_kind text, call_trace text)
RETURNS boolean
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF call_kind NOT IN ('ingestion_embedding_calls','query_embedding_calls','llm_generation_calls') THEN
    RAISE EXCEPTION 'Invalid call type';
  END IF;
  -- A call is refused once a token budget it consumes is spent.
  IF EXISTS (
    SELECT 1 FROM public.live_budget
    WHERE used_amount >= max_amount
      AND (kind = 'input_tokens' OR (kind = 'output_tokens' AND call_kind = 'llm_generation_calls'))
  ) THEN
    RETURN false;
  END IF;
  UPDATE public.live_budget SET used_amount=used_amount+1
   WHERE kind=call_kind AND used_amount<max_amount;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO public.lab_usage(kind,trace_id,amount,simulated) VALUES(call_kind, call_trace, 1, false);
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION record_live_usage(usage_kind text, usage_trace text, usage_amount bigint)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF usage_kind NOT IN ('failed_calls','retry_calls','input_tokens','output_tokens')
     OR usage_amount < 0 OR usage_amount > 1000000 THEN
    RAISE EXCEPTION 'Invalid live usage record';
  END IF;
  IF usage_kind IN ('input_tokens','output_tokens') THEN
    UPDATE public.live_budget SET used_amount=used_amount+usage_amount WHERE kind=usage_kind;
  END IF;
  INSERT INTO public.lab_usage(kind,trace_id,amount,simulated) VALUES(usage_kind, usage_trace, usage_amount, false);
END $$;

-- The read-only MCP account may reserve query embeddings and record their usage only.
CREATE OR REPLACE FUNCTION reserve_live_query(call_trace text)
RETURNS boolean
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$ SELECT public.reserve_live_call('query_embedding_calls', call_trace) $$;

CREATE OR REPLACE FUNCTION record_live_query_usage(usage_kind text, usage_trace text, usage_amount bigint)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF usage_kind NOT IN ('failed_calls','input_tokens') THEN
    RAISE EXCEPTION 'Invalid query usage record';
  END IF;
  PERFORM public.record_live_usage(usage_kind, usage_trace, usage_amount);
END $$;

-- Input tokens are reserved before an embedding request using a conservative upper
-- bound, so the approved token limit cannot be exceeded by the request in flight.
-- A reservation can be settled exactly once, so no caller can release more than it held.
CREATE TABLE IF NOT EXISTS live_token_reservations (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  trace_id text,
  amount bigint NOT NULL CHECK(amount>=0),
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE live_token_reservations ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'input_tokens'
  CHECK(kind IN ('input_tokens','output_tokens'));

CREATE OR REPLACE FUNCTION reserve_live_tokens(token_trace text, token_amount bigint)
RETURNS bigint
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE reservation bigint;
BEGIN
  IF token_amount < 0 OR token_amount > 1000000 THEN
    RAISE EXCEPTION 'Invalid token reservation';
  END IF;
  UPDATE public.live_budget SET used_amount=used_amount+token_amount
   WHERE kind='input_tokens' AND used_amount+token_amount<=max_amount;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  INSERT INTO public.live_token_reservations(trace_id,amount) VALUES(token_trace, token_amount)
  RETURNING id INTO reservation;
  RETURN reservation;
END $$;

-- Generation calls also reserve max_output_tokens before the request (writer only).
CREATE OR REPLACE FUNCTION reserve_live_output_tokens(token_trace text, token_amount bigint)
RETURNS bigint
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE reservation bigint;
BEGIN
  IF token_amount < 0 OR token_amount > 1000000 THEN
    RAISE EXCEPTION 'Invalid token reservation';
  END IF;
  UPDATE public.live_budget SET used_amount=used_amount+token_amount
   WHERE kind='output_tokens' AND used_amount+token_amount<=max_amount;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  INSERT INTO public.live_token_reservations(trace_id,amount,kind) VALUES(token_trace, token_amount, 'output_tokens')
  RETURNING id INTO reservation;
  RETURN reservation;
END $$;

-- Replace one reservation by the provider-reported amount and log it as billable usage.
CREATE OR REPLACE FUNCTION settle_live_tokens(reservation bigint, actual bigint)
RETURNS boolean
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE held bigint; held_trace text; held_kind text;
BEGIN
  IF actual < 0 OR actual > 1000000 THEN
    RAISE EXCEPTION 'Invalid token settlement';
  END IF;
  DELETE FROM public.live_token_reservations WHERE id=reservation
  RETURNING amount, trace_id, kind INTO held, held_trace, held_kind;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Unknown or settled token reservation';
  END IF;
  UPDATE public.live_budget SET used_amount=GREATEST(used_amount-held+actual,0) WHERE kind=held_kind;
  IF actual > 0 THEN
    INSERT INTO public.lab_usage(kind,trace_id,amount,simulated) VALUES(held_kind, held_trace, actual, false);
  END IF;
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION reserve_live_query_tokens(token_trace text, token_amount bigint)
RETURNS bigint
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$ SELECT public.reserve_live_tokens(token_trace, token_amount) $$;

CREATE OR REPLACE FUNCTION settle_live_query_tokens(reservation bigint, actual bigint)
RETURNS boolean
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$ SELECT public.settle_live_tokens(reservation, actual) $$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON FUNCTION reserve_live_tokens(text,bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION reserve_live_output_tokens(text,bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION settle_live_tokens(bigint,bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION reserve_live_query_tokens(text,bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION settle_live_query_tokens(bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reserve_live_query_tokens(text,bigint) TO safety_reader;
GRANT EXECUTE ON FUNCTION settle_live_query_tokens(bigint,bigint) TO safety_reader;
REVOKE ALL ON FUNCTION reserve_safety_call(text,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION reserve_safety_query(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION reserve_live_call(text,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION record_live_usage(text,text,bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION reserve_live_query(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION record_live_query_usage(text,text,bigint) FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO safety_reader;
GRANT SELECT ON documents,versions,pages,chunks TO safety_reader;
GRANT EXECUTE ON FUNCTION reserve_safety_query(text) TO safety_reader;
GRANT EXECUTE ON FUNCTION reserve_live_query(text) TO safety_reader;
GRANT EXECUTE ON FUNCTION record_live_query_usage(text,text,bigint) TO safety_reader;
