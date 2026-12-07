"""Lesson 20: actual LangGraph workflow with synthetic RAG; no external APIs."""
import argparse
import importlib.util
import json
import operator
from pathlib import Path
from time import perf_counter
from typing import Annotated, TypedDict
from langgraph.graph import StateGraph, START, END

path=Path(__file__).resolve().parent.parent/"chapter04"/"lesson19_lab.py"
spec=importlib.util.spec_from_file_location("lesson19_lab",path)
spec_module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(spec_module)
L19=spec_module

class DemoState(TypedDict, total=False):
    value: str
    events: Annotated[list[str],operator.add]

def demo_graph():
    def a(s): return {"value":"A","events":["A"]}
    def b(s): return {"value":"B","events":["B"]}
    g=StateGraph(DemoState)
    g.add_node("a",a)
    g.add_node("b",b)
    g.add_edge(START,"a")
    g.add_edge("a","b")
    g.add_edge("b",END)
    return g.compile()

class State(TypedDict,total=False):
    question: str
    k: int
    fault: str
    search_question: str
    hits: list[dict]
    answer: str
    sources: list[dict]
    abstained: bool
    status: str
    error_code: str
    trace: Annotated[list[dict],operator.add]

def event(node,status):
    return [{"node":node,"status":status}]

def failed(node,code):
    return {"status":"ERROR","error_code":code,"answer":"실행 오류로 답변 보류",
            "sources":[],"abstained":True,"trace":event(node,"ERROR")}

def retrieve(s):
    try:
        if s.get("fault")=="retrieve": raise RuntimeError("synthetic")
        r=L19.search(s["question"],"improved",s["k"])
        return {"hits":r["hits"],"search_question":r["search_question"],
                "status":"RETRIEVED","trace":event("retrieve","OK")}
    except Exception:
        return {**failed("retrieve","RETRIEVAL_FAILED"),"hits":[]}

def expected(s):
    supported={c[1] for c in L19.L18.FIXTURE.CASES}|{"안전대 보유 수량"}
    if s["question"] not in supported:
        return {"answer":"지원 범위 밖으로 보류","sources":[],"abstained":True}
    return L19.L18.answer_from_evidence({"question":s["search_question"],"hits":s["hits"]})

def generate(s):
    if s["status"]=="ERROR":
        return {"trace":event("generate","SKIPPED")}
    try:
        if s.get("fault")=="generate": raise RuntimeError("synthetic")
        r=expected(s)
        sources=[dict(x) for x in r["sources"]]
        if s.get("fault")=="citation" and sources:
            sources[0]["page"]=999
        return {"answer":r["answer"],"sources":sources,"abstained":r["abstained"],
                "status":"GENERATED","trace":event("generate","OK")}
    except Exception:
        return failed("generate","GENERATION_FAILED")

def validate(s):
    if s["status"]=="ERROR":
        return {"trace":event("validate","SKIPPED")}
    try:
        canonical={d["chunk_id"]:d for d in L19.corpus()}
        keys=("document_id","source","page","version","chunk_id")
        valid_hits=all(h["chunk_id"] in canonical and
                       all(h[x]==canonical[h["chunk_id"]][x] for x in (*keys,"text"))
                       for h in s["hits"])
        r=expected(s)
        valid=valid_hits and all(s[x]==r[x] for x in ("answer","sources","abstained"))
        if not valid:
            return {"status":"ABSTAINED","answer":"근거 검증 실패로 보류","sources":[],
                    "abstained":True,"error_code":"EVIDENCE_MISMATCH","trace":event("validate","REJECTED")}
        return {"status":"ABSTAINED" if s["abstained"] else "COMPLETED",
                "trace":event("validate","OK")}
    except Exception:
        return failed("validate","VALIDATION_FAILED")

def build_graph():
    g=StateGraph(State)
    for name,fn in (("retrieve",retrieve),("generate",generate),("validate",validate)):
        g.add_node(name,fn)
    g.add_edge(START,"retrieve")
    g.add_edge("retrieve","generate")
    g.add_edge("generate","validate")
    g.add_edge("validate",END)
    return g.compile()

GRAPH=build_graph()

def initial(q,k=3,fault="none"):
    if not isinstance(q,str) or not q.strip() or len(q)>1000:
        raise ValueError("question must contain 1..1000 characters")
    if not 1<=k<=3 or fault not in ("none","retrieve","generate","citation"):
        raise ValueError("invalid k or fault")
    return {"question":q,"k":k,"fault":fault,"trace":[]}

def run(q,k=3,fault="none"):
    return {**GRAPH.invoke(initial(q,k,fault),config={"recursion_limit":8}),
            "mode":"FIXTURE","model_api_calls":0}

def compare(q,k=3):
    direct=L19.ask(q,"improved",k)
    graph=run(q,k)
    keys=("answer","sources","abstained","hits")
    return {"equal":all(direct[x]==graph[x] for x in keys),
            "direct":{x:direct[x] for x in keys},"graph":{x:graph[x] for x in keys}}

def evaluate(k=3):
    rows=[]
    for qid,q,ids,answers in L19.L18.FIXTURE.CASES:
        start=perf_counter()
        r=run(q,k)
        elapsed=(perf_counter()-start)*1000
        d=L19.ask(q,"improved",k)
        rows.append({"id":qid,"equivalent":all(r[x]==d[x] for x in ("answer","sources","abstained","hits")),
                     "answer_correct":not r["abstained"] and all(a in r["answer"] for a in answers) if ids else r["abstained"],
                     "evidence_ids_correct":{x["document_id"] for x in r["sources"]}==set(ids),
                     "abstention_correct":r["abstained"]==(not ids),"graph_latency_ms":elapsed})
    return {"dataset":"fixture-v1","top_k":k,"mode":"FIXTURE","model_api_calls":0,"rows":rows}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["state","reducer","diagram","ask","stream","compare","evaluate"])
    p.add_argument("--question",default="안전대 실제 수량")
    p.add_argument("--k",type=int,choices=[1,2,3],default=3)
    p.add_argument("--fault",choices=["none","retrieve","generate","citation"],default="none")
    a=p.parse_args()
    try:
        if a.action=="diagram":
            print(GRAPH.get_graph().draw_mermaid())
            return
        if a.action=="state": r={"input":initial(a.question,a.k),"output":run(a.question,a.k)}
        elif a.action=="reducer": r=demo_graph().invoke({"events":[]})
        elif a.action=="ask": r=run(a.question,a.k,a.fault)
        elif a.action=="compare": r=compare(a.question,a.k)
        elif a.action=="evaluate": r=evaluate(a.k)
        else:
            r=[{node:{k:v for k,v in update.items() if k in ("status","trace","error_code")}
                for node,update in event.items()}
               for event in GRAPH.stream(initial(a.question,a.k,a.fault),config={"recursion_limit":8},stream_mode="updates")]
    except ValueError as e:
        p.error(str(e))
    print(json.dumps(r,ensure_ascii=False,indent=2))

if __name__=="__main__": main()
