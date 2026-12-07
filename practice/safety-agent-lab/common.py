"""Mode gates, deterministic or approved provider vectors, and persistent lab telemetry.

OFFLINE is the default and never creates a provider client. REAL_DATA (provider
embeddings) and LIVE (provider embeddings + Responses API agent) run only when the
model approval flags, an API key, model IDs and a non-zero database budget all exist.
Whether real documents may be processed is a separate approval (LAB_DATA).
"""
import hashlib
import json
import math
import os
import re
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

load_dotenv(Path(__file__).with_name(".env"))
CATEGORIES = ("fall", "equipment", "management", "accidents")
FIXTURE_SUBJECT = "SAFETY_AGENT_SYNTHETIC_FIXTURE"
VECTOR_SIZE = 1536
CALL_KINDS = ("ingestion_embedding_calls", "query_embedding_calls", "llm_generation_calls")
USAGE_KINDS = CALL_KINDS + ("failed_calls", "retry_calls", "input_tokens", "output_tokens")
EMBEDDING_MODELS = ("hash-v1", "hash-v2", "hash-ko-v1")
MODES = ("OFFLINE", "REAL_DATA", "LIVE")
DATA_SOURCES = ("synthetic", "approved_real")
DATA_PERMISSIONS = ("local_processing", "external_embedding", "external_llm")
APPROVAL_ID = re.compile(r"[A-Za-z0-9._-]{3,64}")


class ModeBlocked(RuntimeError):
    """Raised before data processing or provider interaction in restricted modes."""


class Missing(ValueError):
    """A requested document, version or trace was not found."""


class Conflict(ValueError):
    """The request conflicts with current document state."""


class BudgetExceeded(RuntimeError):
    """The atomic team request limit was reached."""


def current_mode():
    return os.getenv("LAB_MODE", "OFFLINE").strip().upper()


def data_source():
    return os.getenv("LAB_DATA", "synthetic").strip().lower()


def require_offline():
    if current_mode() != "OFFLINE":
        raise ModeBlocked("REAL_DATA and LIVE require separate data, transfer and model approvals.")


def is_live_provider():
    return current_mode() in ("REAL_DATA", "LIVE")


def require_model_approval(mode=None):
    """Model approval only: flags, approval ID, key and model IDs. No network access."""
    mode = mode or current_mode()
    if os.getenv("ENABLE_PAID_CALLS", "0").strip() != "1":
        raise ModeBlocked("Paid provider calls are disabled (ENABLE_PAID_CALLS=1 required after approval).")
    if not APPROVAL_ID.fullmatch(os.getenv("LIVE_APPROVAL_ID", "").strip()):
        raise ModeBlocked("LIVE_APPROVAL_ID must record the PM approval reference.")
    if not os.getenv("OPENAI_API_KEY", "").strip():
        raise ModeBlocked("OPENAI_API_KEY is not configured.")
    if not os.getenv("OPENAI_EMBEDDING_MODEL", "").strip():
        raise ModeBlocked("OPENAI_EMBEDDING_MODEL is not configured.")
    if mode == "LIVE" and not os.getenv("OPENAI_MODEL", "").strip():
        raise ModeBlocked("OPENAI_MODEL is not configured.")


def data_approvals():
    """Return {(document_id, sha256): permissions} from the approved-data file."""
    path = Path(os.getenv("LAB_DATA_APPROVAL_FILE", "approvals/real-data.json"))
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ModeBlocked("Real-data approval file is missing or unreadable.") from None
    if not isinstance(payload, dict) or not APPROVAL_ID.fullmatch(str(payload.get("approval_id", ""))):
        raise ModeBlocked("Real-data approval file needs an approval_id.")
    approvals = {}
    for row in payload.get("documents", []):
        if not isinstance(row, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(row.get("sha256", ""))):
            raise ModeBlocked("Each approved document needs a lowercase SHA-256.")
        approvals[(str(row.get("document_id")), row["sha256"])] = {
            key: row.get(key) is True for key in DATA_PERMISSIONS
        }
    return approvals


def require_data_permission(document_id, sha256, permission):
    """Synthetic fixtures need no document approval; real documents need an explicit flag."""
    if permission not in DATA_PERMISSIONS:
        raise ValueError("Unknown data permission.")
    if data_source() == "synthetic":
        return
    if not data_approvals().get((document_id, str(sha256).lower()), {}).get(permission):
        raise ModeBlocked(f"Document {document_id} is not approved for {permission}.")


def require_mode():
    """Gate for every DB, search and provider path. OFFLINE behaviour is unchanged."""
    mode = current_mode()
    source = data_source()
    if mode not in MODES or source not in DATA_SOURCES:
        raise ModeBlocked("Unknown lab mode or data source.")
    if mode == "OFFLINE":
        if source != "synthetic":
            raise ModeBlocked("OFFLINE accepts generated synthetic documents only.")
        return mode
    require_model_approval(mode)
    if source == "approved_real":
        data_approvals()
    return mode


def db(readonly=False):
    require_mode()
    key = "READ_DATABASE_URL" if readonly else "DATABASE_URL"
    conn = psycopg.connect(
        os.environ[key], row_factory=dict_row, connect_timeout=5,
        options="-c statement_timeout=30000 -c lock_timeout=10000",
    )
    try:
        register_vector(conn)
    except Exception:
        conn.close()
        raise
    return conn


def profile():
    size = int(os.getenv("LAB_CHUNK_SIZE", "700"))
    overlap = int(os.getenv("LAB_CHUNK_OVERLAP", "100"))
    if not 100 <= size <= 2000 or not 0 <= overlap < size:
        raise ValueError("Invalid chunk size or overlap.")
    if is_live_provider():
        model = os.getenv("OPENAI_EMBEDDING_MODEL", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", model):
            raise ValueError("Invalid provider embedding model ID.")
        return size, overlap, "openai:" + model
    model = os.getenv("LAB_EMBEDDING_MODEL", EMBEDDING_MODELS[0])
    if model not in EMBEDDING_MODELS:
        raise ValueError("Unsupported offline embedding model.")
    return size, overlap, model


CHUNKING_STRATEGIES = ("baseline", "improved", "advanced")
CHUNKING_TAGS = {"baseline": "page-char-v2", "improved": "structure-v1", "advanced": "adaptive-v1"}


def chunking_strategy():
    strategy = os.getenv("LAB_CHUNKING", "baseline").strip().lower()
    if strategy not in CHUNKING_STRATEGIES:
        raise ValueError("LAB_CHUNKING must be baseline, improved or advanced.")
    return strategy


def processing_version():
    """Documents, versions and searches are matched on this string. Baseline keeps the original
    value; advanced also records the OCR engine because it changes what is extracted."""
    size, overlap, model = profile()
    prefix = "OFFLINE" if current_mode() == "OFFLINE" else "PROVIDER"
    strategy = chunking_strategy()
    tag = CHUNKING_TAGS[strategy]
    if strategy == "advanced":
        from ocr import engine_name, settings_tag
        tag += f"+ocr-{engine_name()}"
        if engine_name() != "none" and settings_tag():
            tag += f"-{settings_tag()}"
    return f"{prefix}:{tag}:{size}:{overlap}:{model}:{VECTOR_SIZE}"


# Limits are never removed, only chosen per mode. "classroom" is the original behaviour
# (one transaction per document). "large" processes page batches that commit separately,
# can resume after a failure and becomes searchable only after explicit activation.
LIMIT_PROFILES = {
    "classroom": {"max_bytes": 10 * 1024 * 1024, "max_pages": 80, "max_chunks": 1000, "time_limit": 30,
                  "embed_batch": 32, "page_batch": None, "max_embedding_calls": 100},
    "large": {"max_bytes": 100 * 1024 * 1024, "max_pages": 200, "max_chunks": 10000, "time_limit": 900,
              "embed_batch": 32, "page_batch": 20, "max_embedding_calls": 400},
}


def limits():
    name = os.getenv("LAB_LIMIT_PROFILE", "classroom").strip().lower()
    if name not in LIMIT_PROFILES:
        raise ValueError("LAB_LIMIT_PROFILE must be classroom or large.")
    result = dict(LIMIT_PROFILES[name], name=name)
    override = os.getenv("LAB_TIME_LIMIT_SECONDS", "").strip()
    if override:  # may only shorten the profile limit (used to rehearse an interrupted run)
        seconds = int(override)
        if not 1 <= seconds <= result["time_limit"]:
            raise ValueError("LAB_TIME_LIMIT_SECONDS must be between 1 and the profile limit.")
        result["time_limit"] = seconds
    return result


def synthetic_registry():
    """Instructor-registered synthetic PDFs: {sha256: entry}. Lives under the data directory."""
    path = data_root() / "synthetic-registry.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError("synthetic-registry.json is not valid JSON.") from None
    entries = {}
    for row in payload.get("documents", []):
        if (isinstance(row, dict) and row.get("confirmed_synthetic") is True
                and re.fullmatch(r"[0-9a-f]{64}", str(row.get("sha256", ""))) and str(row.get("registered_by", "")).strip()):
            entries[row["sha256"]] = row
    return entries


def data_root():
    root = Path(os.getenv("LAB_DATA_DIR", "data")).expanduser()
    return (Path(__file__).resolve().parent / root).resolve()


def reserve_usage(category, trace_id=None):
    """Reserve one call. OFFLINE uses lab_budget; provider modes use live_budget (default 0)."""
    require_mode()
    if category not in CALL_KINDS:
        raise ValueError("Unknown call type.")
    readonly = category == "query_embedding_calls"
    live = is_live_provider()
    with db(readonly=readonly) as conn:
        if readonly:
            function = "reserve_live_query" if live else "reserve_safety_query"
            row = conn.execute(f"SELECT {function}(%s) AS reserved", (trace_id,)).fetchone()
        else:
            function = "reserve_live_call" if live else "reserve_safety_call"
            row = conn.execute(f"SELECT {function}(%s,%s) AS reserved", (category, trace_id)).fetchone()
    if not row["reserved"]:
        raise BudgetExceeded("Team request budget exhausted." if live else "Offline team request budget exhausted.")


def record_usage(category, trace_id=None, amount=1, *, readonly=False):
    require_mode()
    if category not in USAGE_KINDS or category in CALL_KINDS or type(amount) is not int or amount < 0:
        raise ValueError("Invalid usage record.")
    with db(readonly=readonly) as conn:
        if is_live_provider():
            function = "record_live_query_usage" if readonly else "record_live_usage"
            conn.execute(f"SELECT {function}(%s,%s,%s)", (category, trace_id, amount))
        else:
            conn.execute("INSERT INTO lab_usage(kind,trace_id,amount) VALUES(%s,%s,%s)", (category, trace_id, amount))


def usage(trace_id=None):
    with db() as conn:
        if trace_id is None:
            rows = conn.execute("SELECT kind, SUM(amount) AS count FROM lab_usage GROUP BY kind").fetchall()
        else:
            rows = conn.execute("SELECT kind, SUM(amount) AS count FROM lab_usage WHERE trace_id=%s GROUP BY kind", (trace_id,)).fetchall()
    counts = dict.fromkeys(USAGE_KINDS, 0)
    counts.update({row["kind"]: int(row["count"]) for row in rows})
    return counts


def offline_vector(text, model):
    if model not in EMBEDDING_MODELS:
        raise ValueError("Unsupported offline embedding model.")
    vector = [0.0] * VECTOR_SIZE
    tokens = re.findall(r"[^\W_]+", text.casefold())
    if not tokens:
        raise ValueError("No searchable tokens.")
    if model == "hash-ko-v1":
        # Korean attaches particles to words ("배치도에서" vs "배치도"); whole-word hashing then
        # finds no overlap. Adding Hangul character bigrams lets the stems still match.
        tokens = tokens + [token[i:i + 2] for token in tokens if re.search("[가-힣]", token)
                           for i in range(len(token) - 1)]
    for token in tokens:
        digest = hashlib.sha256(f"{model}:{token}".encode()).digest()
        vector[int.from_bytes(digest[:4], "big") % VECTOR_SIZE] += 1
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]


def provider_timeout():
    try:
        seconds = float(os.getenv("LIVE_TIMEOUT_SECONDS", "30"))
    except ValueError:
        raise ValueError("LIVE_TIMEOUT_SECONDS must be a number.") from None
    if not 5 <= seconds <= 120:
        raise ValueError("LIVE_TIMEOUT_SECONDS must be between 5 and 120.")
    return seconds


def openai_client():
    """The only place a provider client is created. Never called in OFFLINE."""
    if not is_live_provider():
        raise ModeBlocked("Provider clients are unavailable in OFFLINE mode.")
    require_model_approval()
    from openai import OpenAI
    return OpenAI(api_key=os.environ["OPENAI_API_KEY"], timeout=provider_timeout(), max_retries=0)


def token_upper_bound(texts):
    """A BPE token covers at least one UTF-8 byte, so bytes bound the input tokens."""
    return sum(len(text.encode("utf-8")) for text in texts)


def _reserve_tokens(trace_id, amount, *, readonly, kind="input_tokens"):
    if kind == "output_tokens":
        if readonly:
            raise ValueError("Output tokens are reserved by the writer only.")
        function = "reserve_live_output_tokens"
    else:
        function = "reserve_live_query_tokens" if readonly else "reserve_live_tokens"
    with db(readonly=readonly) as conn:
        return conn.execute(f"SELECT {function}(%s,%s) AS id", (trace_id, amount)).fetchone()["id"]


def _settle_tokens(reservation, actual, *, readonly):
    function = "settle_live_query_tokens" if readonly else "settle_live_tokens"
    with db(readonly=readonly) as conn:
        conn.execute(f"SELECT {function}(%s,%s)", (reservation, actual))


def provider_vectors(texts, category, trace_id):
    """Approved embeddings: reserve the call and a token upper bound first, never retry,
    then settle the reservation to the provider-reported tokens and validate the vectors."""
    readonly = category == "query_embedding_calls"
    reserve_usage(category, trace_id)
    reservation = _reserve_tokens(trace_id, token_upper_bound(texts), readonly=readonly)
    if reservation is None:
        raise BudgetExceeded("Input token budget cannot cover this request.")
    model = os.environ["OPENAI_EMBEDDING_MODEL"].strip()
    try:
        response = openai_client().embeddings.create(model=model, input=list(texts))
    except Exception:
        _settle_tokens(reservation, 0, readonly=readonly)
        record_usage("failed_calls", trace_id, readonly=readonly)
        raise
    tokens = getattr(getattr(response, "usage", None), "prompt_tokens", None)
    # Without a provider count the conservative reservation stays charged.
    actual = tokens if type(tokens) is int and tokens >= 0 else token_upper_bound(texts)
    _settle_tokens(reservation, actual, readonly=readonly)
    rows = sorted(response.data, key=lambda item: item.index)
    vectors = [list(item.embedding) for item in rows]
    if len(vectors) != len(texts) or any(len(vector) != VECTOR_SIZE for vector in vectors):
        record_usage("failed_calls", trace_id, readonly=readonly)
        raise RuntimeError("Provider embedding count or dimension mismatch.")
    return vectors


def embed(texts, category="ingestion_embedding_calls", trace_id=None):
    require_mode()
    if not 1 <= len(texts) <= 32:
        raise ValueError("Embedding batch must contain 1–32 items.")
    if is_live_provider():
        return provider_vectors(texts, category, trace_id)
    reserve_usage(category, trace_id)
    model = profile()[2]
    return [offline_vector(text, model) for text in texts]
