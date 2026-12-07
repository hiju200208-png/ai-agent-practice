"""LangSmith tracing for agent runs: OFF by default.

A run is traced only when ALL hold:
  AGENT_TRACING=1, LANGSMITH_API_KEY set, the request asks for tracing, and the run's material scope is synthetic-only
  (AGENT_MATERIAL_SCOPE=synthetic: retrieval returns synthetic documents only, and the evidence agent stops the run if
  anything else appears). Real documents (Gate B) and unclassified material are therefore never sent.
Inputs/outputs/metadata pass a redaction hook (key/token-like strings) before they leave the process. Every HTTP request
the SDK sends is counted. The SDK never retries here (retry_config total=0). A run that is not traced is forced off
with tracing_context(enabled=False), even if LANGSMITH_TRACING is set in the environment.

The trace tree is LangChain/LangGraph's own: root graph run -> node runs -> retrieval subgraph runs -> retriever runs,
LLM runs (answer chain) and tool runs (traceable tools).
"""
from __future__ import annotations

import contextlib
import os
import re

SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9._-]{12,}|lsv2_[A-Za-z0-9_]{12,})")


def redact(obj):
    if isinstance(obj, str):
        return SECRET.sub("[REDACTED]", obj)
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj


def material_scope() -> list[str] | None:
    v = (os.getenv("AGENT_MATERIAL_SCOPE") or "all").strip().lower()
    if v == "synthetic":
        return ["synthetic"]
    if v == "all":
        return None
    raise ValueError("AGENT_MATERIAL_SCOPE must be synthetic or all")


def tracing_allowed(requested: bool) -> tuple[bool, str]:
    if not requested:
        return False, "not requested"
    if os.getenv("AGENT_TRACING") != "1":
        return False, "AGENT_TRACING is not 1"
    if not os.getenv("LANGSMITH_API_KEY"):
        return False, "no LANGSMITH_API_KEY"
    if material_scope() != ["synthetic"]:
        return False, "material scope is not synthetic-only"
    return True, "ok"


class CountingSession:
    """requests.Session factory that counts every HTTP request the LangSmith SDK sends."""

    @staticmethod
    def make(counter: dict, adapter=None):
        import requests
        s = requests.Session()
        if adapter is not None:
            s.mount("http://", adapter)
            s.mount("https://", adapter)

        def hook(resp, *a, **k):
            counter["langsmith_http"] = counter.get("langsmith_http", 0) + 1
            if resp.status_code >= 400:
                counter["langsmith_http_errors"] = counter.get("langsmith_http_errors", 0) + 1
        s.hooks["response"].append(hook)
        return s


def make_client(counter: dict, *, session=None, batch: bool = True, error_counter: dict | None = None, adapter=None):
    """adapter: tests only. langsmith.Client mounts its own HTTPAdapter on the session in __init__, so a transport
    replacement has to be mounted AFTER the client is built (otherwise it is silently overridden)."""
    from langsmith import Client
    from urllib3.util import Retry
    errors = error_counter if error_counter is not None else counter

    def on_error(exc):  # tracing failures never change the run's result; they are counted
        errors["langsmith_errors"] = errors.get("langsmith_errors", 0) + 1
    c = Client(api_key=os.getenv("LANGSMITH_API_KEY"), api_url=os.getenv("LANGSMITH_ENDPOINT") or None,
                  session=session or CountingSession.make(counter), auto_batch_tracing=batch,
                  retry_config=Retry(total=0), hide_inputs=redact, hide_outputs=redact, hide_metadata=redact,
                  tracing_error_callback=on_error)
    if adapter is not None:
        c.session.mount("http://", adapter)
        c.session.mount("https://", adapter)
    return c


@contextlib.contextmanager
def run_tracing(enabled: bool, client=None, *, project: str | None = None, metadata: dict | None = None):
    from langsmith import tracing_context
    if not enabled:
        with tracing_context(enabled=False):
            yield None
        return
    with tracing_context(enabled=True, client=client, project_name=project or os.getenv("LANGSMITH_PROJECT") or "gate-d-poc",
                         metadata=redact(metadata or {}), tags=["gate-d", "synthetic-only"]):
        yield client
