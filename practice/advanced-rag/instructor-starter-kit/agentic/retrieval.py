"""Hybrid retrieval as LangChain components.

  BatchedEmbeddings  langchain `Embeddings`: one embedding request for all planned queries (`prefetch`), guarded by
                     the harness and the paid-call ledger; later `embed_query` calls are served from that batch.
  LocalHashEmbeddings deterministic offline `Embeddings` (character n-gram hashing) for MOCK mode and tests.
  HybridRetriever    langchain `BaseRetriever`: vector channel (pgvector) + keyword channel (pg_trgm in the database,
                     or Python BM25) -> reciprocal-rank fusion -> rerank by weighted query-term coverage ->
                     de-duplicated Documents with channel ranks and scores in metadata. strategy="baseline" keeps the
                     Gate C behaviour (vector rank order only) for like-for-like comparisons.
  select_final       evidence selection across sub-questions: round-robin, duplicate removal, per-document cap.

No rule here knows a document, page or evaluation question: only sentence structure, term statistics over the
candidate pool and ranks are used.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from typing import Any

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.retrievers import BaseRetriever
from pydantic import ConfigDict

from scripts.evidence import strip_notice

FINAL_K = 4
CANDIDATES = 8
PER_DOC_CAP = 2
MIN_SIMILARITY = 0.22       # below this the vector channel alone does not count as evidence (see Gate D report)
MIN_COVERAGE = 0.5          # weighted term coverage that counts as keyword evidence
MAX_DF = 0.5                # pool document frequency above which a query term carries no weight in coverage

# Korean particles / endings removed from the end of a token, longest first (generic grammar, no domain words).
_SUFFIXES = sorted(["으로부터", "에서는", "에서도", "으로는", "이라는", "이라고", "입니까", "습니까", "인가요", "하나요", "합니까", "하는지", "되나요", "됩니까", "해야", "나요", "은지", "는지",
                    "인지", "에서", "으로", "부터", "까지", "에게", "보다", "처럼", "이며", "이고", "이나", "하고", "에는", "와의", "과의",
                    "의", "은", "는", "이", "가", "을", "를", "에", "로", "와", "과", "도", "만", "요",
                    "하"], key=len, reverse=True)   # "하": verb stem left by clause splitting ("확인하고," -> "확인하")
# Question words and generic request words (not content terms).
_STOP = {"무엇", "무엇인가", "무엇입니까", "몇", "어떤", "어떻게", "언제", "어디", "누구", "왜", "무슨", "얼마", "얼마나",
         "있나", "있나요", "있습니까", "있는지", "합니까", "하나", "하는", "해야", "하며", "되나", "되는", "되어", "입니다",
         "알려", "알려줘", "알려주세요", "주세요", "설명", "대해", "대한", "관련", "경우", "내용", "사항", "기준은", "그리고",
         "또는", "각각", "모두", "해당"}


def _strip(token: str) -> str:
    for s in _SUFFIXES:
        if token.endswith(s) and len(token) - len(s) >= 2:
            return token[: -len(s)]
    return token


def keyword_terms(text: str, max_terms: int = 8) -> list[str]:
    out = []
    for tok in re.findall(r"[가-힣A-Za-z0-9]+", text):
        t = _strip(tok.lower())
        if len(t) < 2 or t in _STOP or tok in _STOP or t.isdigit():
            continue
        if t not in out:
            out.append(t)
    return out[:max_terms]


def bm25_rank(terms: list[str], docs: list[dict], k1: float = 1.5, b: float = 0.75) -> list[tuple[float, dict]]:
    """BM25 over a list of {id, content, ...}. Substring term matching (Korean compounds), same formula as Ch04."""
    if not docs or not terms:
        return []
    lens = [max(len(d["content"]), 1) for d in docs]
    avg = sum(lens) / len(lens)
    df = {t: sum(t in d["content"] for d in docs) for t in terms}
    out = []
    for d, ln in zip(docs, lens):
        s = 0.0
        for t in terms:
            tf = d["content"].count(t)
            if tf:
                idf = math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * ln / avg))
        if s > 0:
            out.append((s, d))
    return sorted(out, key=lambda x: (-x[0], x[1]["id"]))


class LocalHashEmbeddings(Embeddings):
    """Offline, deterministic embeddings (character bigram/trigram hashing, L2-normalised). Not semantic: used only
    for MOCK mode and tests, never reported as a LIVE result."""

    def __init__(self, dim: int = 256):
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        s = re.sub(r"\s+", "", text)
        for n in (2, 3):
            for i in range(len(s) - n + 1):
                h = int(hashlib.md5(s[i:i + n].encode()).hexdigest()[:8], 16)
                v[h % self.dim] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


class BatchedEmbeddings(Embeddings):
    """Wraps a provider `Embeddings`. `prefetch(texts)` sends ONE request (through `guard`, which admits and records the
    paid call); `embed_query` then serves cached vectors and refuses to send an unplanned request."""

    def __init__(self, base: Embeddings, guard=None):
        self.base, self.guard = base, guard
        self.cache: dict[str, list[float]] = {}

    def prefetch(self, texts: list[str]) -> None:
        todo = [t for t in dict.fromkeys(texts) if t not in self.cache]
        if not todo:
            return
        vecs = self.guard(lambda: self.base.embed_documents(todo), todo) if self.guard else self.base.embed_documents(todo)
        if len(vecs) != len(todo):
            raise ValueError("embedding count mismatch")
        self.cache.update(zip(todo, vecs))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.prefetch(texts)
        return [self.cache[t] for t in texts]

    def embed_query(self, text: str) -> list[float]:
        if text not in self.cache:
            raise ValueError("query was not planned (embedding requests are batched by the planner)")
        return self.cache[text]


# ---------------- search backends ----------------
def _row_doc(r: dict) -> dict:
    return {"id": r["id"], "source": r.get("source"), "page": r.get("page"), "content": r.get("content") or "",
            "document_id": r.get("document_id"), "document_key": r.get("document_key"), "version": r.get("version"),
            "material": r.get("material"), "notice": r.get("notice")}


class LocalSearchBackend:
    """In-process corpus: vector channel by cosine over LocalHashEmbeddings, keyword channel by BM25. Same row shape as
    the database RPC (channel, rank, similarity, keyword_score)."""

    name = "local"

    def __init__(self, corpus: list[dict], embeddings: Embeddings | None = None):
        self.docs = [_row_doc(d) for d in corpus]
        self.emb = embeddings or LocalHashEmbeddings()
        self.vecs = self.emb.embed_documents([strip_notice(d["content"], d.get("notice")) for d in self.docs])

    def search(self, vector: list[float] | None, terms: list[str], k: int, materials: list[str] | None = None,
               keyword: bool = True) -> list[dict]:
        pool = [(d, v) for d, v in zip(self.docs, self.vecs) if materials is None or d.get("material") in materials]
        rows = []
        if vector is not None:
            scored = sorted(((sum(a * b for a, b in zip(vector, v)), d) for d, v in pool), key=lambda x: (-x[0], x[1]["id"]))
            rows += [{**d, "channel": "vector", "rank": i + 1, "similarity": s, "keyword_score": None}
                     for i, (s, d) in enumerate(scored[:k])]
        if keyword and terms:
            ranked = bm25_rank(terms, [{**d, "content": strip_notice(d["content"], d.get("notice"))} for d, _ in pool])
            by_id = {d["id"]: d for d, _ in pool}
            rows += [{**by_id[d["id"]], "channel": "keyword", "rank": i + 1, "similarity": None, "keyword_score": s}
                     for i, (s, d) in enumerate(ranked[:k])]
        return rows

    def get_chunks(self, ids: list[str]) -> list[dict]:
        want = set(ids)
        return [d for d in self.docs if d["id"] in want]

    def documents(self, document_key: str) -> list[dict]:
        seen = {}
        for d in self.docs:
            if d.get("document_key") == document_key:
                seen[d["document_id"]] = {"doc_id": d["document_id"], "document_key": document_key, "version": d.get("version"),
                                          "state": "ACTIVE", "material": d.get("material")}
        return list(seen.values())


class SupabaseSearchBackend:
    """RPC poc_match_hybrid (migration 004): vector + pg_trgm keyword channels for ACTIVE versions (+ legacy Gate B rows
    unless a material scope excludes them). keyword="bm25" asks the RPC for the vector channel only and ranks keywords in
    Python over poc_agent_corpus (the fallback the PM approved if pg_trgm is not effective for Korean)."""

    name = "supabase"

    def __init__(self, url: str, key: str, *, counter: dict, timeout_s: float = 15.0, keyword: str = "pg_trgm", transport=None):
        import httpx
        if keyword not in ("pg_trgm", "bm25"):
            raise ValueError("AGENT_KEYWORD must be pg_trgm or bm25")
        self.keyword = keyword
        self.base = url.rstrip("/") + "/rest/v1"
        self.counter = counter
        hooks = {"request": [lambda req: self.counter.__setitem__("db", self.counter.get("db", 0) + 1)]}
        self._c = httpx.Client(timeout=httpx.Timeout(timeout_s), transport=transport or httpx.HTTPTransport(retries=0),
                               headers={"apikey": key, "Authorization": "Bearer " + key}, event_hooks=hooks)
        self._corpus = None

    def _rpc(self, name, args):
        r = self._c.post(f"{self.base}/rpc/{name}", json=args)
        if r.status_code >= 400:
            raise RuntimeError(f"search RPC HTTP {r.status_code}")
        rows = r.json()
        if not isinstance(rows, list) or any(not isinstance(x, dict) or "id" not in x or "content" not in x for x in rows):
            raise ValueError("Invalid retrieval result")
        return rows

    def search(self, vector, terms, k, materials=None, keyword=True):
        use_sql_kw = keyword and self.keyword == "pg_trgm"
        rows = self._rpc("poc_match_hybrid", {"query_embedding": vector, "query_terms": terms if use_sql_kw else [],
                                              "match_count": k, "p_materials": materials, "include_legacy": materials is None})
        if keyword and self.keyword == "bm25" and terms:
            if self._corpus is None:
                self._corpus = [_row_doc(x) for x in self._rpc("poc_agent_corpus", {"p_materials": materials,
                                                                                    "include_legacy": materials is None})]
            ranked = bm25_rank(terms, [{**d, "content": strip_notice(d["content"], d.get("notice"))} for d in self._corpus])
            by_id = {d["id"]: d for d in self._corpus}
            rows += [{**by_id[d["id"]], "channel": "keyword", "rank": i + 1, "similarity": None, "keyword_score": s}
                     for i, (s, d) in enumerate(ranked[:k])]
        return rows

    def get_chunks(self, ids):
        return [_row_doc(x) for x in self._rpc("poc_agent_get_chunks", {"p_ids": list(ids)})]

    def documents(self, document_key):
        r = self._c.post(f"{self.base}/rpc/poc_agent_document_status", json={"p_document_key": document_key})
        if r.status_code >= 400:
            raise RuntimeError(f"status RPC HTTP {r.status_code}")
        return r.json()


# ---------------- fusion, rerank, selection ----------------
def doc_prefix(chunk_id: str) -> str:
    return chunk_id.split(":", 1)[0]


def document_titles(backend, rows: list[dict]) -> dict[str, str]:
    """Contextual retrieval: the title line (first line of page 1, usage notice removed) of every candidate document.
    A chunk on page 2+ often lacks the document's subject words ("what is this document about"); term coverage is
    computed over chunk text + its document title. One extra read (no paid call) per sub-question, at most 8 documents."""
    titles, need = {}, []
    for r in rows:
        pre = doc_prefix(r["id"])
        if pre in titles or pre in need:
            continue
        if r["id"] == f"{pre}:1:0":
            titles[pre] = _first_line(strip_notice(r.get("content") or "", r.get("notice")))
        else:
            need.append(pre)
    need = [p for p in need if p not in titles][:8]
    if need:
        try:
            for r in backend.get_chunks([f"{p}:1:0" for p in need]):
                titles[doc_prefix(r["id"])] = _first_line(strip_notice(r.get("content") or "", r.get("notice")))
        except Exception:  # noqa: BLE001 - titles are an optional signal; ranking still works without them
            pass
    return titles


def _first_line(text: str) -> str:
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), "")[:120]


def fuse_and_rerank(rows: list[dict], terms: list[str], *, strategy: str = "hybrid", c: int = 60,
                    titles: dict[str, str] | None = None) -> list[dict]:
    """rows: one query's candidates from both channels. Returns unique candidates, best first, with scores.

    baseline: vector channel in rank order (Gate C behaviour).
    hybrid:   RRF over channels, then final = 0.5 * normalised RRF + 0.5 * weighted term coverage, where a term's
              weight is its inverse frequency in the candidate pool (terms every candidate has carry little weight).
              Coverage is computed over the chunk text plus its document title when `titles` is given.
    """
    cands: dict[str, dict] = {}
    for r in rows:
        if strategy == "baseline" and r["channel"] != "vector":
            continue
        d = cands.setdefault(r["id"], {**_row_doc(r), "ranks": {}, "similarity": None, "keyword_score": None})
        d["ranks"][r["channel"]] = r["rank"]
        if r.get("similarity") is not None:
            d["similarity"] = r["similarity"]
        if r.get("keyword_score") is not None:
            d["keyword_score"] = r["keyword_score"]
    items = list(cands.values())
    for d in items:
        d["text"] = strip_notice(d["content"], d.get("notice"))
    if strategy == "baseline":
        for d in items:
            d["score"] = d["similarity"] or 0.0
            d["coverage"] = None
        return sorted(items, key=lambda d: (d["ranks"].get("vector", 99), d["id"]))
    n = len(items) or 1
    for d in items:
        d["title"] = (titles or {}).get(doc_prefix(d["id"]), "")
        d["_ctx"] = d["text"] + " " + d["title"]
    df = {t: sum(t in d["_ctx"] for d in items) for t in terms}
    w = {t: math.log(1 + (n + 1) / (df[t] + 1)) for t in terms}
    # pool-level max_df: a term that more than half of the candidates contain does not discriminate between them
    # (cf. max_df=0.5 in TF-IDF vectorisers); it gets no weight unless every term is that common.
    sharp = {t: (v if df[t] <= MAX_DF * n else 0.0) for t, v in w.items()}
    if sum(sharp.values()) > 0:
        w = sharp
    total = sum(w.values()) or 1.0
    for d in items:
        d["rrf"] = sum(1 / (c + rk) for rk in d["ranks"].values())
        ctx = d.pop("_ctx")
        d["coverage"] = sum(w[t] for t in terms if t in ctx) / total if terms else 0.0
    top = max((d["rrf"] for d in items), default=1.0) or 1.0
    for d in items:
        d["score"] = 0.5 * d["rrf"] / top + 0.5 * d["coverage"]
    return sorted(items, key=lambda d: (-d["score"], d["id"]))


def is_relevant(d: dict) -> bool:
    return (d.get("similarity") or 0) >= MIN_SIMILARITY or (d.get("coverage") or 0) >= MIN_COVERAGE


def select_final(per_task: list[list[dict]], k: int = FINAL_K, per_doc: int = PER_DOC_CAP) -> list[dict]:
    """Round-robin over the sub-questions' ranked lists; skip duplicates (id or identical text) and irrelevant
    candidates; at most `per_doc` chunks per document while other documents still have candidates."""
    def norm(t):
        return re.sub(r"\s+", "", t)
    order = [lst[i] for i in range(max((len(x) for x in per_task), default=0)) for lst in per_task if i < len(lst)]
    order = [d for d in order if is_relevant(d)]
    picked, ids, texts, per = [], set(), set(), Counter()
    for capped in (True, False):
        for d in order:
            if len(picked) == k:
                break
            key = norm(d["text"])
            doc = d.get("document_id") or d.get("source")
            if d["id"] in ids or not key or key in texts or (capped and per[doc] >= per_doc):
                continue
            ids.add(d["id"]); texts.add(key); per[doc] += 1
            picked.append(d)
    return picked


class HybridRetriever(BaseRetriever):
    """LangChain retriever over a search backend. One call = one sub-question."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    backend: Any
    embeddings: Any = None
    k: int = CANDIDATES
    strategy: str = "hybrid"
    materials: list[str] | None = None
    on_search: Any = None          # callback(n_rows) for accounting (tool calls)

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        terms = keyword_terms(query)
        vector = self.embeddings.embed_query(query) if self.embeddings is not None else None
        rows = self.backend.search(vector, terms, self.k, self.materials, keyword=self.strategy != "baseline")
        if self.on_search:
            self.on_search(len(rows))
        titles = document_titles(self.backend, rows) if self.strategy != "baseline" else None
        ranked = fuse_and_rerank(rows, terms, strategy=self.strategy, titles=titles)
        return [Document(page_content=d["text"], id=d["id"],
                         metadata={k: d.get(k) for k in ("id", "source", "page", "document_id", "document_key", "version",
                                                          "material", "notice", "similarity", "keyword_score", "coverage",
                                                          "score", "ranks", "title")} | {"terms": terms})
                for d in ranked]


def doc_to_candidate(doc: Document) -> dict:
    m = dict(doc.metadata)
    return {**m, "text": doc.page_content, "content": doc.page_content}
