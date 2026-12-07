"""Synthetic classroom fixture v0.2. No network, DB, embedding or LLM."""
import argparse
import json

DOCS = (
    {"id": "FALL-01", "page": 1, "version": "fixture-v1", "text": "안전대 실제 수량 8개", "terms": ["안전대", "실제 수량"], "answer": "실제 수량 8개"},
    {"id": "FALL-02", "page": 1, "version": "fixture-v1", "text": "안전대 필요 수량 10개", "terms": ["안전대", "필요 수량"], "answer": "필요 수량 10개"},
    {"id": "MGMT-01", "page": 2, "version": "fixture-v1", "text": "관리 절차 기록 확인", "terms": ["관리 절차"], "answer": "관리 절차 기록 확인"},
)
CASES = (
    ("Q01", "안전대 실제 수량", ["FALL-01"], ["실제 수량 8개"]),
    ("Q02", "안전대 필요 수량", ["FALL-02"], ["필요 수량 10개"]),
    ("Q03", "안전대 실제 수량과 관리 절차", ["FALL-01", "MGMT-01"], ["실제 수량 8개", "관리 절차 기록 확인"]),
    ("Q04", "날씨", [], []),
    ("Q05", "안전대 수량", [], []),
)

def run(question, k=3):
    if not 1 <= k <= 3:
        raise ValueError("k must be 1..3")
    ranked = sorted(
        [(sum(term in question for term in d["terms"]), d) for d in DOCS],
        key=lambda pair: (-pair[0], pair[1]["id"]),
    )
    hits = [{**d, "score": score} for score, d in ranked if score > 0][:k]
    # Exact classroom intent markers only; ambiguous questions must abstain.
    markers = {"실제 수량": "FALL-01", "필요 수량": "FALL-02", "관리 절차": "MGMT-01"}
    wanted = {v for t, v in markers.items() if t in question}
    selected = [h for h in hits if h["id"] in wanted]
    complete = bool(wanted) and {h["id"] for h in selected} == wanted
    return {"mode": "FIXTURE", "question": question, "top_k": k,
            "hits": hits, "answer": "; ".join(h["answer"] for h in selected) if complete else "근거 부족으로 보류",
            "sources": [{"id": h["id"], "page": h["page"], "version": h["version"]} for h in selected] if complete else [],
            "abstained": not complete, "model_api_calls": 0}

def evaluate(k=3):
    results = []
    for qid, question, ids, answers in CASES:
        result = run(question, k)
        expected = set(ids)
        actual = {s["id"] for s in result["sources"]}
        hit_ids = {h["id"] for h in result["hits"]}
        correct = all(a in result["answer"] for a in answers) if answers else result["abstained"]
        results.append({"id": qid, "answer_correct": correct,
                        "evidence_correct": actual == expected,
                        "coverage": len(expected & hit_ids)/len(expected) if expected else None,
                        "abstention_correct": result["abstained"] == (not expected)})
    return {"mode": "FIXTURE", "dataset": "fixture-v1", "top_k": k, "n": len(results),
            "results": results, "model_api_calls": 0}

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--question")
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--k", type=int, choices=[1, 2, 3], default=3)
    args = parser.parse_args()
    if args.evaluate == (args.question is not None):
        parser.error("choose exactly one of --question or --evaluate")
    print(json.dumps(evaluate(args.k) if args.evaluate else run(args.question, args.k), ensure_ascii=False, indent=2))
