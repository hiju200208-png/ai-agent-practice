# Chapter 15 Safety Agent Starter Kit

Windows PowerShell · Python 3.12 · Offline synthetic classroom lab with an approval-gated LIVE adapter. Do not use the generated documents or any model output as safety guidance or work authorization.

Lecture (Korean, every exercise with expected result before and interpretation after running): [PART 1 — PDF data engineering and RAG](https://github.com/GilbertMoon/ai-agent-engineering-book/blob/main/book/chapter15/chapter15_part1.md) · [PART 2 — DataOps, MCP, Agent, LLMOps](https://github.com/GilbertMoon/ai-agent-engineering-book/blob/main/book/chapter15/chapter15_part2.md). Earlier 13-step summary: [chapter15_ex.md](https://github.com/GilbertMoon/ai-agent-engineering-book/blob/main/book/chapter15/chapter15_ex.md). Instructor checklist: chapter15.md, section "교수자 준비 체크리스트".

## Startup

From this directory, run the following. Stop if any verification port is occupied by another process.

```powershell
./scripts/preflight.ps1
./scripts/setup.ps1 -Backend Local -PgBin 'C:/Program Files/PostgreSQL/18/bin'
./.venv/Scripts/python.exe scripts/seed.py
```

A second checkout can run beside the first with its own port: `./scripts/setup.ps1 -Backend Local -DbPort 55433` (the port is stored in `.lab/db.json`; 55432 stays the default).

The native path needs pgvector installed in the selected PostgreSQL installation. It creates a separate cluster, DB and login under this checkout. The optional Docker path is `./scripts/setup.ps1 -Backend Docker`; it uses a checkout-specific Compose project. Do not remove its volume to recover from a command error. Database setup is local-only. Keep the generated `.env` private. To keep a setup log, `./scripts/setup.ps1 ... *>&1 | Tee-Object setup.log` works in Windows PowerShell 5.1 and PowerShell 7.

Use three terminals in this directory:

```powershell
./.venv/Scripts/python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
./.venv/Scripts/python.exe -m streamlit run dashboard.py --server.address 127.0.0.1 --server.port 8501 --server.headless true
./.venv/Scripts/python.exe scripts/smoke_test.py
```

Run the first two commands in separate terminals. Open `http://127.0.0.1:8000/docs` and `http://127.0.0.1:8501`. Use Ctrl+C in those terminals and `./scripts/stop.ps1` when finished.

## DataOps and evaluation

`scripts/generate_fixture.py` generates v1/v2/additional PDFs per category, blank/low-text pages, a broken PDF, and a SHA-256 manifest at `data/fixtures/manifest.json`. `scripts/seed.py --variant v2` stages revisions. Activate a candidate only after checking its reference page. Seed the four v1 files first in a clean DB to obtain version IDs 1–4 for the checked-in evaluation file. On a reused DB, verify the active version IDs and create a new dataset version when changing reference pages.

`scripts/seed.py --variant extra` adds an active `LAB-*-EXTRA` document with a different lab code in each category. While those documents are active, single-category questions abstain because the evidence conflicts, `scripts/smoke_test.py` fails its answer check, and the checked-in evaluation drops to 2/12 for both profiles. After observing that effect, deactivate the four extra documents (`DELETE /documents/LAB-FALL-EXTRA` and the other three, or the DataOps tab) before running the smoke test or the evaluation.

```powershell
./.venv/Scripts/python.exe evaluate.py evaluation/synthetic-v1.json --profile baseline
./.venv/Scripts/python.exe evaluate.py evaluation/synthetic-v1.json --profile improved
./.venv/Scripts/python.exe -m unittest discover -s tests -v
```

Compare the profiles with the same data and SHA. Baseline searches the first requested category, improved searches all requested categories. Reference coverage requires every expected document/version/page in the union of selected per-tool results, with at most five hits per tool. This measure is distinct from global Hit@5.

## Six PDF types, adaptive chunking and large PDFs (Chapter 15 FIX-04…FIX-09)

Run these in a **separate checkout** (`-DbPort 55433`): the extra documents share the four categories with the 12-question classroom set.

```powershell
./.venv/Scripts/python.exe -m pip install -r requirements-ocr.txt      # optional local OCR (RapidOCR)
./.venv/Scripts/python.exe scripts/generate_pdf_types.py               # 8 synthetic PDFs, ground truth, 30 questions
./.venv/Scripts/python.exe scripts/pdf_types_lab.py verify             # extraction vs ground truth
./.venv/Scripts/python.exe scripts/pdf_types_lab.py compare            # baseline / improved / advanced
./.venv/Scripts/python.exe scripts/large_pdf_lab.py run                # limits, partial failure, resume, rollback
```

| Setting | Values | Effect |
|---|---|---|
| `LAB_CHUNKING` | `baseline` (default) · `improved` · `advanced` | Level 1 page windows 700/100 (unchanged) · Level 2 heading/paragraph/sentence · Level 3 per element: table rows with headers, chart points, image OCR + caption, page OCR, footnotes. Part of `processing_version`, so versions of different strategies never mix. |
| `LAB_OCR` | `auto` · `rapidocr` · `off` | Advanced only. Without an engine scanned pages/images get status `UNAVAILABLE` instead of empty text. OCR results keep per-line confidence (`LAB_OCR_MIN_CONFIDENCE`, default 0.80). |
| `LAB_OCR_ANSWER_POLICY` | `verify` (default) · `off` | Answers read from OCR evidence (`ocr_text`, `image`) are withheld when the value shows a segmentation artefact (digits split by a space, a space beside a hyphen/slash in a code, Latin fragments of 2 letters or fewer) or its source line was low-confidence. Confidence alone is not used because wrong OCR lines scored as high as correct ones. The agent returns `evidence_review` (evidence type, withheld values and reasons) and `abstain_reason: ocr_value_unverified`; the dashboard shows an OCR notice. |
| `LAB_EMBEDDING_MODEL` | `hash-v1` (default) · `hash-v2` · `hash-ko-v1` | `hash-ko-v1` adds Hangul character bigrams so Korean particles (`배치도에서` vs `배치도`) still overlap. Still lexical, not multilingual. |
| `LAB_LIMIT_PROFILE` | `classroom` (default) · `large` | classroom: 10 MiB / 80 pages / 1000 chunks / 30 s, one transaction. large: 100 MiB / 200 pages / 10000 chunks / 900 s / 400 embedding calls per run, 20-page batches that commit separately; a failed run leaves a `FAILED` version that the next run resumes; only `READY` versions can be activated. `LAB_TIME_LIMIT_SECONDS` may only shorten the limit. `LAB_FAIL_AFTER_PAGE` injects a failure for rehearsal (synthetic data only). |

Supported and not supported: ruled tables (`find_tables`; merged cells are kept empty, never filled), vector bar charts (values from the axis scale), raster charts (`RASTER_NOT_PARSED`), images (position, caption, OCR text; shapes/colours/spatial relations need an approved vision model), scanned pages (OCR; no deskew), two-column reading order, footnotes. Results of every run are written to `data/results/`.

Instructor-made synthetic PDFs (for example `data/manual_test/table_test.pdf`) are refused in OFFLINE because they lack the fixture marker. Register them explicitly instead of disabling the check; the registration is bound to the SHA-256:

```powershell
./.venv/Scripts/python.exe scripts/register_synthetic.py data/manual_test/table_test.pdf --by instructor --how "PyMuPDF script, fictional table" --confirm-synthetic
```

The API accepts optional explicit routing for non-lab-code questions: `POST /agent/run {"question": "...", "categories": ["equipment"]}`. OFFLINE then answers with the deterministic key-value reader (`reader.py`, not an LLM); without `categories` the original behaviour (lab-code rule, no search otherwise) is unchanged. `evaluate.py <file> --route-category` sends each question's category. `scripts/pdf_types_lab.py export-eval` writes `data/results/extended-v1.resolved.json` with this database's version IDs for `evaluate.py`.

## Modes and approvals

Two settings are independent. `LAB_MODE` decides which model path runs; `LAB_DATA` decides which documents may be processed.

| `LAB_MODE` | Embedding | Answer | Provider calls |
|---|---|---|---|
| `OFFLINE` (default) | deterministic hash vectors | deterministic rule agent | none, no client is created |
| `REAL_DATA` | OpenAI embeddings (`OPENAI_EMBEDDING_MODEL`) | deterministic rule agent | embeddings only |
| `LIVE` | OpenAI embeddings | `live_agent.py`: Responses API + MCP tool calling | embeddings and responses |

| `LAB_DATA` | Allowed documents |
|---|---|
| `synthetic` (default) | generated fixtures only (`https://example.invalid/` sources) |
| `approved_real` | only `(document_id, sha256)` pairs in `approvals/real-data.json` with the matching flag: `local_processing` to parse and store, `external_embedding` to embed with a provider, `external_llm` to send excerpts to the model. `approvals/real-data.example.json` lists the first nine RAG League documents with every flag `false`. |

`OFFLINE` accepts `synthetic` only. `REAL_DATA` and `LIVE` refuse to start (HTTP 403, `ModeBlocked`) unless all of these exist: `ENABLE_PAID_CALLS=1`, a `LIVE_APPROVAL_ID` that records the PM approval, `OPENAI_API_KEY`, `OPENAI_EMBEDDING_MODEL`, and for `LIVE` also `OPENAI_MODEL`. Model IDs are never hard-coded; whether a model is reachable is confirmed only by an approved call.

Every provider call first reserves the central `live_budget` table in PostgreSQL. All limits start at `0`, so even a fully configured `.env` cannot call a provider until an instructor sets limits after approval. Before an embedding request is sent, its input tokens are reserved with a conservative upper bound (UTF-8 bytes; a token is at least one byte), so an approved token limit cannot be overrun by the request in flight. The reservation is then settled once to the provider-reported `prompt_tokens`. Response tokens of generation calls are added after each response, and a generation call is refused once the input or output token limit is spent. Provider usage rows are stored with `simulated=false`; OFFLINE rows stay `simulated=true` with their own 1500-call classroom budget.

```powershell
./.venv/Scripts/python.exe scripts/live_budget.py --show
./.venv/Scripts/python.exe scripts/live_budget.py --set ingestion_embedding_calls=4 --set query_embedding_calls=8 --set input_tokens=3000
```

Provider embeddings change the processing version (`PROVIDER:...:openai:<model>:1536`), so OFFLINE vectors are not reused. Run a provider stage in a separate clean checkout so the four v1 fixtures again receive version IDs 1–4 for the checked-in evaluation file.

## LIVE adapter

`agent.run` sends questions to `live_agent.run` only when `LAB_MODE=LIVE`. Per question:

1. The adapter lists the MCP tools over stdio and exposes only `search_fall`, `search_equipment`, `search_management` and `search_accidents` as Responses function tools. The model never sees `trace_id`; the adapter adds it.
2. Model call 1 (`tool_choice=auto`; `baseline` allows one tool, `improved` up to `LIVE_MAX_TOOL_CALLS`, max 4) chooses searches. Any tool outside the allow-list stops the run before anything executes. Invalid arguments (empty query, `top_k` outside 1–5, unknown keys) are not executed and are reported back to the model.
3. Allowed calls run over MCP. Excerpts are returned as `untrusted_document_excerpts`; real documents without `external_llm` approval are withheld.
4. Model call 2 (`tool_choice=none`, JSON schema `answer/abstained/citations`) writes the answer. A tool call at this stage fails the run (`tool_after_final`).
5. Each citation must equal a retrieved `(document_id, version, page)`, otherwise the run fails (`unsupported_citation`). An answer without citations becomes an abstention.

Both calls use `max_output_tokens=LIVE_MAX_OUTPUT_TOKENS` (default 800), `reasoning.effort=LIVE_REASONING_EFFORT` (default `low`; reasoning tokens count toward the output limit), `store=False`, `timeout=LIVE_TIMEOUT_SECONDS` and `max_retries=0`. Before each call the adapter reserves the call, an input upper bound (request JSON bytes) and `max_output_tokens`, and settles them to the reported usage afterwards. Only `status=completed` responses with non-empty text are accepted. Failures are stored in the trace with a code such as `api_timeout`, `api_auth`, `model_incomplete_max_output_tokens`, `empty_response`, `search_failed`, `tool_call_limit` or `live_budget_exhausted`, and the API returns HTTP 503 with that code.

`tests/test_live_adapter.py` checks these paths with response fixtures validated by the installed `openai` SDK models. Those tests show the adapter's control flow only; they are not a measurement of a real model.

Approved live validation on synthetic data (2026-12-01, `gpt-6-luna` with reasoning `low` and `service_tier=default`, `text-embedding-3-small`): single, multi-category (parallel tools) and Korean questions answered with citations matching the retrieved document/version/page; an out-of-scope question abstained; the Dashboard showed the LIVE answer, MCP steps and tokens. On `synthetic-v1.json` the first LIVE run scored answer accuracy 0.083 (sentence answers, one-tool baseline, an out-of-scope citation); after the prompt and routing changes it scored 0.917 with evidence accuracy 1.0 and false answer rate 0. The remaining failure was a `tool_call_limit` stop before any tool ran. With provider embeddings the retrieval-quality set scored Hit@1 12/13, similar-but-wrong 4/5, outdated excluded 13/13, and unrelated questions stayed below 0.22 while relevant ones were above 0.50. These are small synthetic results, not accuracy on real safety documents.

## Retrieval-quality experiment (optional)

The classroom fixtures have one chunk per category, so their evidence coverage says little about retrieval quality. `scripts/retrieval_quality.py` adds a small Korean synthetic set: A/B documents that differ only in site and code (similar but wrong), an unrelated cafeteria notice, an outdated version (7 → 14 days), unrelated questions and cross-category questions (`evaluation/retrieval-v1.json`). Run it only in a separate clean checkout because the extra documents change the main evaluation.

```powershell
./.venv/Scripts/python.exe scripts/retrieval_quality.py generate
./.venv/Scripts/python.exe scripts/retrieval_quality.py seed
./.venv/Scripts/python.exe scripts/retrieval_quality.py eval --mcp
```

It reports Hit@1, Hit@5 (evidence coverage), similar-but-wrong ranked lower, outdated version excluded, cross-category top-1, and the top scores of relevant versus unrelated questions. In OFFLINE the hash vectors measure word overlap only; with approved provider embeddings (REAL_DATA) the same run takes 13 ingestion and 37 query embedding calls.

## Cost confirmation (instructor)

Billing is not part of the student exercise. After an approved run, the instructor compares `scripts/live_budget.py --show` (calls and tokens recorded with `simulated=false`) with the provider usage page for the same time window and model, and multiplies tokens by the official price. Provider billing is not queried automatically.

Actual document ingestion or external transmission, paid calls, and public deployment still require separate approval. Manual candidate approval remains the course path. Automatic quality-gate activation, production authentication, job queues, external deployment and real safety decisions are outside the local exercise.
