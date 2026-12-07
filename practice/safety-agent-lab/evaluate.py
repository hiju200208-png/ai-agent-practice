"""Run a reproducible evaluation against the localhost lab API (OFFLINE or approved LIVE)."""
import argparse
import hashlib
import json
import math
import re
import sys
import time
from pathlib import Path
from statistics import median
from typing import Literal

import requests
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, ValidationError, model_validator
from typing_extensions import Annotated

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
QuestionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]
NonnegativeReal = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Evidence(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)
    document_id: NonBlank
    version: PositiveInt
    page: PositiveInt


class Question(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    question_id: NonBlank
    category: NonBlank
    question: QuestionText
    expected_answer: NonBlank
    answerable: bool
    expected_evidence: list[Evidence]

    @model_validator(mode="after")
    def validate_reference(self):
        if self.answerable != bool(self.expected_evidence):
            raise ValueError("only answerable questions must provide evidence")
        if len(self.expected_evidence) != len(set(self.expected_evidence)):
            raise ValueError("duplicate evidence in reference")
        return self


class Dataset(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    dataset_id: NonBlank
    dataset_version: NonBlank
    data_type: Literal["synthetic"]
    questions: Annotated[list[Question], Field(min_length=1)]

    @model_validator(mode="after")
    def validate_question_ids(self):
        if len({question.question_id for question in self.questions}) != len(self.questions):
            raise ValueError("duplicate question_id")
        return self


class AgentResult(BaseModel):
    model_config = ConfigDict(strict=True)
    mode: Literal["OFFLINE", "REAL_DATA", "LIVE"]
    status: Literal["success", "failed"]
    answer: str
    abstained: bool
    citations: list[Evidence]
    hits: list[Evidence]
    trace_id: NonBlank
    latency_ms: NonnegativeReal
    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]


def load_dataset(path: Path) -> tuple[Dataset, str]:
    """Validate every question before making requests and fingerprint exact bytes."""
    raw = path.read_bytes()
    return Dataset.model_validate_json(raw), hashlib.sha256(raw).hexdigest()


def _rate(key, rows):
    return sum(bool(row[key]) for row in rows) / len(rows) if rows else None


def score(rows):
    answerable = [row for row in rows if row["answerable"]]
    unanswerable = [row for row in rows if not row["answerable"]]
    latencies = sorted(row["latency_ms"] for row in rows if row["latency_ms"] is not None)
    usage = [row for row in rows if row["input_tokens"] is not None]
    return {
        "answer_accuracy": _rate("correct", rows),
        "evidence_accuracy": _rate("evidence_correct", answerable),
        "retrieval_evidence_coverage": _rate("retrieval_evidence_covered", answerable),
        "abstention_accuracy": _rate("abstention_correct", unanswerable),
        "false_answer_rate": _rate("false_answer", rows),
        "failure_rate": sum(row["error"] is not None for row in rows) / len(rows) if rows else None,
        "p50_ms": median(latencies) if latencies else None,
        "p95_ms": latencies[math.ceil(.95 * len(latencies)) - 1] if latencies else None,
        "token_usage": {
            "input": sum(row["input_tokens"] for row in usage),
            "output": sum(row["output_tokens"] for row in usage),
            "reported_items": len(usage),
        },
    }


def _normalize(text):
    return " ".join(text.casefold().split())


def _evaluate_question(question, profile, post):
    start = time.perf_counter()
    row = dict(question_id=question.question_id, category=question.category,
               answerable=question.answerable, expected_answer=question.expected_answer,
               expected_evidence=[item.model_dump() for item in question.expected_evidence],
               trace_id=None, answer=None, citations=[], retrieved_evidence=[], correct=False,
               evidence_correct=False, retrieval_evidence_covered=False,
               abstention_correct=False, false_answer=False, input_tokens=None,
               output_tokens=None, latency_ms=None, agent_latency_ms=None, agent_mode=None, error=None)
    try:
        response = AgentResult.model_validate(post(question.question, profile))
    except requests.Timeout:
        row["error"] = "timeout"
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        row["error"] = f"http_{status}" if status is not None else "http_error"
        if exc.response is not None:
            try:
                payload = exc.response.json()
            except ValueError:
                payload = None
            trace_id = payload.get("trace_id") if isinstance(payload, dict) else None
            if isinstance(trace_id, str) and re.fullmatch("[0-9a-f]{32}", trace_id):
                row["trace_id"] = trace_id
    except (json.JSONDecodeError, requests.exceptions.JSONDecodeError):
        row["error"] = "json_error"
    except ValidationError:
        row["error"] = "schema_error"
    except requests.RequestException:
        row["error"] = "transport_error"
    else:
        row.update(trace_id=response.trace_id, answer=response.answer, agent_mode=response.mode,
                   citations=[item.model_dump() for item in response.citations],
                   retrieved_evidence=[item.model_dump() for item in response.hits],
                   input_tokens=response.input_tokens, output_tokens=response.output_tokens,
                   agent_latency_ms=response.latency_ms)
        if response.status == "failed":
            row["error"] = "system_error"
        else:
            expected = set(question.expected_evidence)
            abstained = response.abstained
            row.update(correct=(not abstained and _normalize(response.answer) == _normalize(question.expected_answer))
                       if question.answerable else abstained,
                       evidence_correct=bool(expected) and set(response.citations) == expected,
                       retrieval_evidence_covered=bool(expected) and expected.issubset(response.hits),
                       abstention_correct=not question.answerable and abstained)
            row["false_answer"] = not abstained and not row["correct"]
    row["latency_ms"] = round((time.perf_counter() - start) * 1000, 3)
    return row


def evaluate(dataset: Dataset, digest: str, profile: str, post) -> dict:
    items = [_evaluate_question(question, profile, post) for question in dataset.questions]
    modes = sorted({row["agent_mode"] for row in items if row.get("agent_mode")})
    return {
        "agent_mode": modes[0] if len(modes) == 1 else ("mixed" if modes else None),
        "dataset_id": dataset.dataset_id, "dataset_version": dataset.dataset_version,
        "dataset_sha256": digest, "data_type": dataset.data_type, "profile": profile,
        "review_method": "offline_exact_normalized_synthetic", "items": items,
        "metrics": score(items),
        "denominators": {
            "all": len(items),
            "answerable": sum(row["answerable"] for row in items),
            "unanswerable": sum(not row["answerable"] for row in items),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--profile", choices=("baseline", "improved"), default="improved")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--route-category", action="store_true",
                        help="send each question's category as explicit routing (extended PDF-type set)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    try:
        dataset, digest = load_dataset(args.dataset)
    except (OSError, ValueError) as exc:
        message = "invalid or unreadable synthetic dataset"
        if isinstance(exc, ValidationError):
            fields = ["/".join(map(str, item["loc"])) or "dataset" for item in exc.errors()]
            message += ": " + ", ".join(fields)
        print(message, file=sys.stderr)
        return 2
    known = ("fall", "equipment", "management", "accidents")
    routes = {q.question: [q.category] for q in dataset.questions if q.category in known} if args.route_category else {}
    with requests.Session() as session:
        session.trust_env = False

        def post(question, profile):
            body = {"question": question, "profile": profile}
            if question in routes:
                body["categories"] = routes[question]
            response = session.post(f"http://127.0.0.1:{args.port}/agent/run",
                                    json=body,
                                    timeout=(3, 90), allow_redirects=False)
            if 300 <= response.status_code < 400:
                raise requests.HTTPError(response=response)
            response.raise_for_status()
            return response.json()

        result = evaluate(dataset, digest, args.profile, post)
    return save(digest, result)


def save(digest, result):
    """Store the run. The evaluator never calls a provider, so it uses the writer DB directly
    instead of the provider approval gate; results are kept in a file even if storing fails."""
    import os

    import psycopg
    from dotenv import load_dotenv
    from psycopg.types.json import Jsonb

    backup = Path(__file__).with_name("data") / "results" / f"evaluation-{digest[:12]}-{result['profile']}-{int(time.time())}.json"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    load_dotenv(Path(__file__).with_name(".env"))
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
            run_id = conn.execute("INSERT INTO evaluation_runs(dataset_sha,result) VALUES(%s,%s) RETURNING id",
                                  (digest, Jsonb(result))).fetchone()[0]
    except (KeyError, psycopg.Error):
        print(f"evaluation not stored in DB; result kept at {backup}", file=sys.stderr)
        print(json.dumps({"run_id": None, **result}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps({"run_id": run_id, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
