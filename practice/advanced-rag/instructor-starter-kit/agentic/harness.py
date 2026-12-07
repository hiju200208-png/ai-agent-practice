"""Harness: the control structure every agent run executes under.

A run gets one `Harness`. Every graph node passes `gate(node)` before doing work, and every paid or tool call is
admitted by `admit(kind)` BEFORE it is sent. Limits are hard stops (no silent truncation):

  max_steps         graph node executions (also enforced by LangGraph's recursion_limit)
  max_agent_calls   agent / subagent invocations
  max_tool_calls    tool invocations (search, evidence lookup, document status)
  max_llm_calls     LLM requests
  max_embedding_calls embedding requests
  token_budget      estimated input + reserved output tokens for LLM calls
  cost_budget_usd   estimated cost (prices are configuration; gpt-6-luna official price NOT_VERIFIED)
  deadline_s        wall-clock budget for the run (monotonic)

A stop raises `HarnessStop(code)`; the graph turns it into a STOPPED terminal state (safe end, no partial answer).
Errors are classified (`classify`) so the run status says whether a resume is safe.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field, asdict

# Prices per 1M tokens: the same assumption as the Gate B/C LIVE runs (third-party reference; official NOT_VERIFIED).
PRICE_IN, PRICE_OUT, PRICE_EMB = 0.1, 0.5, 0.02
PRICE_SOURCE = "third-party reference, NOT_VERIFIED (gpt-6-luna official price not confirmed; PM accepted risk)"


class HarnessStop(Exception):
    """A limit or gate stopped the run before the next action (nothing was sent for that action)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail


class Cancelled(HarnessStop):
    def __init__(self):
        super().__init__("CANCELLED", "cancel requested")


class UncertainCall(Exception):
    """A paid call may have been processed by the provider but its outcome was not recorded (crash or timeout
    between the response and the state write). Never retried automatically: a person decides."""

    def __init__(self, call_key: str):
        super().__init__(call_key)
        self.call_key = call_key


def _int(name: str, default: int) -> int:
    try:
        return max(int(os.getenv(name, "") or default), 0)
    except ValueError:
        return 0  # an invalid limit fails closed


def _float(name: str, default: float) -> float:
    try:
        return max(float(os.getenv(name, "") or default), 0.0)
    except ValueError:
        return 0.0


@dataclass(frozen=True)
class Limits:
    max_steps: int = 24
    max_agent_calls: int = 14     # worst legitimate path: planner + 3 parts + evidence, one re-plan (planner + 3 + evidence),
                                  # two answer/verify rounds = 14 (see test GD-H06)
    max_tool_calls: int = 8
    max_llm_calls: int = 2
    max_embedding_calls: int = 1
    token_budget: int = 9000
    cost_budget_usd: float = 0.002
    deadline_s: float = 90.0
    max_answer_attempts: int = 2      # first answer + at most one regeneration after a failed verification
    max_replans: int = 1              # at most one re-plan when a sub-question finds no evidence
    max_output_tokens: int = 700

    @classmethod
    def from_env(cls) -> "Limits":
        d = cls()
        return cls(max_steps=_int("AGENT_MAX_STEPS", d.max_steps), max_agent_calls=_int("AGENT_MAX_AGENT_CALLS", d.max_agent_calls),
                   max_tool_calls=_int("AGENT_MAX_TOOL_CALLS", d.max_tool_calls),
                   max_llm_calls=_int("AGENT_MAX_LLM_CALLS", d.max_llm_calls),
                   max_embedding_calls=_int("AGENT_MAX_EMBEDDING_CALLS", d.max_embedding_calls),
                   token_budget=_int("AGENT_TOKEN_BUDGET", d.token_budget),
                   cost_budget_usd=_float("AGENT_COST_BUDGET_USD", d.cost_budget_usd),
                   deadline_s=_float("AGENT_DEADLINE_S", d.deadline_s),
                   max_answer_attempts=min(_int("AGENT_MAX_ANSWER_ATTEMPTS", d.max_answer_attempts), 3),
                   max_replans=min(_int("AGENT_MAX_REPLANS", d.max_replans), 2),
                   max_output_tokens=min(max(_int("AGENT_MAX_OUTPUT_TOKENS", d.max_output_tokens), 1), 4000))


@dataclass
class Usage:
    steps: int = 0
    agent_calls: int = 0
    tool_calls: int = 0
    llm_calls: int = 0
    embedding_calls: int = 0
    mcp_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens_estimate: int = 0
    reserved_tokens: int = 0
    http_requests: dict = field(default_factory=dict)
    nodes: list = field(default_factory=list)

    def cost_usd(self) -> float:
        return (self.input_tokens * PRICE_IN + self.output_tokens * PRICE_OUT + self.embedding_tokens_estimate * PRICE_EMB) / 1e6


class Harness:
    """Per-run limits and accounting. Thread-safe enough for LangGraph's parallel Send tasks (counters under a lock)."""

    def __init__(self, limits: Limits | None = None, *, cancel_check=None, clock=time.monotonic, usage: dict | None = None):
        import threading
        self.limits = limits or Limits.from_env()
        self.clock = clock
        self.started = clock()
        self.cancel_check = cancel_check or (lambda: False)
        self.usage = Usage(**{k: v for k, v in (usage or {}).items() if k in Usage.__dataclass_fields__})
        self._lock = threading.Lock()

    # ---- gates ----
    def remaining_s(self) -> float:
        return self.limits.deadline_s - (self.clock() - self.started)

    def gate(self, node: str) -> None:
        """Called at the start of every node: deadline, cancel, step limit."""
        with self._lock:
            if self.cancel_check():
                raise Cancelled()
            if self.remaining_s() <= 0:
                raise HarnessStop("DEADLINE_EXCEEDED", node)
            if self.usage.steps >= self.limits.max_steps:
                raise HarnessStop("MAX_STEPS", node)
            self.usage.steps += 1
            self.usage.nodes.append(node)

    def admit(self, kind: str, *, tokens: int = 0, output_tokens: int = 0) -> None:
        """Admit one call of `kind` (agent / tool / llm / embedding / mcp) before it is made."""
        with self._lock:
            u, lim = self.usage, self.limits
            if self.cancel_check():
                raise Cancelled()
            if self.remaining_s() <= 0:
                raise HarnessStop("DEADLINE_EXCEEDED", kind)
            if kind == "agent" and u.agent_calls >= lim.max_agent_calls:
                raise HarnessStop("MAX_AGENT_CALLS")
            if kind in ("tool", "mcp") and u.tool_calls >= lim.max_tool_calls:
                raise HarnessStop("MAX_TOOL_CALLS")
            if kind == "llm":
                if u.llm_calls >= lim.max_llm_calls:
                    raise HarnessStop("MAX_LLM_CALLS")
                need = u.reserved_tokens + tokens + output_tokens
                if need > lim.token_budget:
                    raise HarnessStop("TOKEN_BUDGET", f"{need}>{lim.token_budget}")
                worst = u.cost_usd() + (tokens * PRICE_IN + output_tokens * PRICE_OUT) / 1e6
                if worst > lim.cost_budget_usd:
                    raise HarnessStop("COST_BUDGET", f"{worst:.6f}>{lim.cost_budget_usd}")
                u.llm_calls += 1
                u.reserved_tokens = need
            elif kind == "embedding":
                if u.embedding_calls >= lim.max_embedding_calls:
                    raise HarnessStop("MAX_EMBEDDING_CALLS")
                u.embedding_calls += 1
                u.embedding_tokens_estimate += tokens
            elif kind == "agent":
                u.agent_calls += 1
            elif kind in ("tool", "mcp"):
                u.tool_calls += 1
                if kind == "mcp":
                    u.mcp_calls += 1
            else:
                raise ValueError(f"unknown call kind {kind}")

    def record_llm(self, input_tokens: int | None, output_tokens: int | None) -> None:
        with self._lock:
            self.usage.input_tokens += int(input_tokens or 0)
            self.usage.output_tokens += int(output_tokens or 0)

    def record_http(self, counts: dict) -> None:
        with self._lock:
            for k, v in counts.items():
                self.usage.http_requests[k] = self.usage.http_requests.get(k, 0) + v

    def snapshot(self) -> dict:
        with self._lock:
            d = asdict(self.usage)
        d["cost_usd_estimate"] = round(self.usage.cost_usd(), 8)
        d["elapsed_s"] = round(self.clock() - self.started, 3)
        d["limits"] = asdict(self.limits)
        return d


# ---- error classification (decides the terminal status and whether a resume is safe) ----
def classify(exc: BaseException) -> dict:
    """status: STOPPED (limit/gate) | CANCELLED | UNCERTAIN (paid call outcome unknown, no auto retry) |
    FAILED (error; resume allowed if retryable). Messages never include provider response bodies."""
    import httpx
    name = type(exc).__name__
    if isinstance(exc, Cancelled):
        return {"status": "CANCELLED", "code": "CANCELLED", "retryable": False, "error_type": name}
    if isinstance(exc, HarnessStop):
        return {"status": "STOPPED", "code": exc.code, "retryable": False, "error_type": name}
    if isinstance(exc, UncertainCall):
        return {"status": "UNCERTAIN", "code": "PAID_CALL_OUTCOME_UNKNOWN", "retryable": False, "error_type": name}
    timeout_types = (httpx.TimeoutException, TimeoutError)
    try:
        import openai
        timeout_types = timeout_types + (openai.APITimeoutError,)
        if isinstance(exc, openai.APIStatusError):
            code = getattr(exc, "status_code", 0) or 0
            return {"status": "FAILED", "code": f"PROVIDER_HTTP_{code}", "retryable": code in (429, 500, 502, 503, 504),
                    "error_type": name}
        if isinstance(exc, openai.APIConnectionError) and not isinstance(exc, openai.APITimeoutError):
            return {"status": "FAILED", "code": "PROVIDER_CONNECTION", "retryable": True, "error_type": name}
    except ImportError:  # pragma: no cover
        pass
    if isinstance(exc, timeout_types):
        # the request may have reached the provider: treat like an uncertain paid call
        return {"status": "UNCERTAIN", "code": "TIMEOUT", "retryable": False, "error_type": name}
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return {"status": "FAILED", "code": "INVALID_DATA", "retryable": False, "error_type": name}
    return {"status": "FAILED", "code": "ERROR", "retryable": True, "error_type": name}
