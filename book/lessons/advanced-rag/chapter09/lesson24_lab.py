"""Lesson 24: deterministic specialist collaboration, synthetic read-only tools."""
import argparse
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter
from typing import TypedDict
from pydantic import BaseModel, ConfigDict, ValidationError
from langgraph.graph import StateGraph, START, END

path=Path(__file__).resolve().parent.parent/"chapter08"/"lesson23_lab.py"
spec=importlib.util.spec_from_file_location("lesson23_lab",path)
L23=importlib.util.module_from_spec(spec)
spec.loader.exec_module(L23)
L20=L23.L20
L19=L23.L22.L19
PERMISSIONS={"fall":"search_fall","management":"search_management"}
QUERIES={"fall":{"안전대 실제 수량","안전대 필요 수량"},"management":{"관리 절차"}}
IDS={"fall":{"FALL-01","FALL-02"},"management":{"MGMT-01"}}

class ToolArgs(BaseModel):
    model_config=ConfigDict(strict=True,extra="forbid")
    query:str

def dispatch(role,name,args):
    if role not in PERMISSIONS or PERMISSIONS[role]!=name:
        return {"error":"FORBIDDEN_TOOL","hits":[],"calls":0}
    try: q=ToolArgs.model_validate(args).query
    except ValidationError: return {"error":"INVALID_ARGS","hits":[],"calls":0}
    if q not in QUERIES[role]:
        return {"error":"UNSUPPORTED_QUERY","hits":[],"calls":0}
    # Restrict the corpus before ranking, not just filter the global results.
    docs=[d for d in L19.corpus() if d["document_id"] in IDS[role]]
    return {"hits":L19.bm25(q,docs)[:2],"calls":1}

def plan(q):
    if L23.input_guard(q) or q not in L23.L21.SUPPORTED: return []
    rewritten=L19.rewrite(q)
    tasks=[]
    for phrase in ("실제 수량","필요 수량"):
        if phrase in rewritten:
            tasks.append({"task_id":"fall-1","role":"fall","query":"안전대 "+phrase})
    if "관리 절차" in rewritten:
        tasks.append({"task_id":"management-1","role":"management","query":"관리 절차"})
    return tasks

class WorkerState(TypedDict,total=False):
    task:dict
    fault:str
    result:dict

def worker_graph(role):
    def search(s):
        t=s["task"]
        if t["role"]!=role:
            r={"error":"ROLE_MISMATCH","hits":[],"calls":0}
        elif s.get("fault")==role:
            r={"error":"INJECTED_FAILURE","hits":[],"calls":1}
        else:
            r=dispatch(role,PERMISSIONS[role],{"query":t["query"]})
        return {"result":{"task_id":t["task_id"],"role":role,
                 "status":"ERROR" if r.get("error") else "OK",**r}}
    g=StateGraph(WorkerState)
    g.add_node("search",search)
    g.add_edge(START,"search")
    g.add_edge("search",END)
    return g.compile()
WORKERS={r:worker_graph(r) for r in PERMISSIONS}

def worker(task,fault):
    try: return WORKERS[task["role"]].invoke({"task":task,"fault":fault})["result"]
    except Exception: return {"task_id":task["task_id"],"role":task["role"],
                              "status":"ERROR","error":"WORKER_FAILED","hits":[],"calls":1}

class State(TypedDict,total=False):
    question:str
    strategy:str
    budget:int
    fault:str
    tasks:list[dict]
    results:list[dict]
    hits:list[dict]
    calls:int
    answer:str
    sources:list[dict]
    abstained:bool
    status:str
    reason:str

def stopped(reason):
    return {"status":"ABSTAINED","reason":reason,"answer":"근거 부족 또는 실행 제한으로 보류",
            "sources":[],"abstained":True}
def supervisor(s):
    tasks=plan(s["question"])
    if not tasks: return {"tasks":[],**stopped("UNSUPPORTED")}
    if len(tasks)>s["budget"]: return {"tasks":tasks,**stopped("BUDGET_EXHAUSTED")}
    return {"tasks":tasks,"status":"PLANNED"}
def route(s): return "execute" if s["status"]=="PLANNED" else END
def execute(s):
    tasks=s["tasks"]
    if s["strategy"]=="parallel":
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(worker,t,s["fault"]) for t in tasks]
            rows=[f.result() for f in futures]
    else: rows=[worker(t,s["fault"]) for t in tasks]
    return {"results":rows,"calls":sum(r["calls"] for r in rows)}
def merge(s):
    planned={t["task_id"]:t["role"] for t in s["tasks"]}
    rows=s["results"]
    if len(rows)!=len(planned) or {r["task_id"]:r["role"] for r in rows}!=planned:
        return stopped("TASK_MISMATCH")
    if any(r["status"]!="OK" for r in rows): return stopped("PARTIAL_FAILURE")
    hits={}
    for r in rows:
        for h in r["hits"]:
            if h["document_id"] not in IDS[r["role"]]: return stopped("FORBIDDEN_EVIDENCE")
            key=h["chunk_id"]
            if key in hits and any(h[k]!=hits[key][k] for k in ("text","page","version","document_id","source")):
                return stopped("EVIDENCE_CONFLICT")
            hits.setdefault(key,h)
    state={"question":s["question"],"search_question":L19.rewrite(s["question"]),"hits":list(hits.values())}
    if s["fault"]=="conflict" and L23.conflict([{"fact_id":"count","value":8},{"fact_id":"count","value":9}]):
        return {**state,"reason":"EVIDENCE_CONFLICT",**stopped("EVIDENCE_CONFLICT")}
    expected=L20.expected(state)
    if expected["abstained"]: return {"hits":state["hits"],**stopped("INSUFFICIENT_EVIDENCE")}
    sources=[dict(x) for x in expected["sources"]]
    if s["fault"]=="citation" and sources: sources[0]["page"]=999
    checked=L20.validate({**state,"answer":expected["answer"],"sources":sources,"abstained":False,"status":"GENERATED"})
    if checked.get("status")!="COMPLETED": return {"hits":state["hits"],**stopped("EVIDENCE_MISMATCH")}
    return {"hits":state["hits"],"answer":expected["answer"],"sources":sources,
            "status":"COMPLETED","reason":"EVIDENCE_COMPLETE","abstained":False}

def build():
    g=StateGraph(State)
    for name,fn in (("supervisor",supervisor),("execute",execute),("merge",merge)): g.add_node(name,fn)
    g.add_edge(START,"supervisor")
    g.add_conditional_edges("supervisor",route,{"execute":"execute",END:END})
    g.add_edge("execute","merge")
    g.add_edge("merge",END)
    return g.compile()
GRAPH=build()

def run(q="안전대 실제 수량",strategy="sequential",budget=2,fault="none"):
    if strategy not in ("sequential","parallel") or type(budget) is not int or not 1<=budget<=2:
        raise ValueError("invalid strategy or budget")
    if fault not in ("none","fall","management","citation","conflict"): raise ValueError("invalid fault")
    start=perf_counter()
    s=GRAPH.invoke({"question":q,"strategy":strategy,"budget":budget,"fault":fault,
                    "calls":0,"hits":[],"results":[],"sources":[]})
    return {**s,"mode":"FIXTURE","model_api_calls":0,"elapsed_ms":(perf_counter()-start)*1000}

def evaluate():
    rows=[]
    for qid,q,ids,answers in L19.L18.FIXTURE.CASES:
        for profile in ("single","sequential","parallel"):
            r=L23.run(q,budget=2) if profile=="single" else run(q,profile)
            rows.append({"id":qid,"profile":profile,
                "answer_correct":not r["abstained"] and all(a in r["answer"] for a in answers) if ids else r["abstained"],
                "evidence_ids_correct":{x["document_id"] for x in r["sources"]}==set(ids),
                "abstention_correct":r["abstained"]==(not ids),
                "calls":r["calls"],"elapsed_ms":r["elapsed_ms"],"reason":r["reason"]})
    return {"dataset":"fixture-v1","mode":"FIXTURE","model_api_calls":0,"rows":rows}

def optimize():
    return [{"id":qid,"planned_dynamic":len(plan(q)),"planned_always_two":2}
            for qid,q,_,_ in L19.L18.FIXTURE.CASES]
def invalid_demo():
    return [dispatch("fall","search_management",{"query":"관리 절차"}),
            dispatch("fall","search_fall",{"query":"관리 절차"}),
            dispatch("fall","search_fall",{"query":"안전대 실제 수량","extra":True})]
def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["schema","tool","invalid","plan","diagram","ask","evaluate","optimize"])
    p.add_argument("--question",default="안전대 실제 수량")
    p.add_argument("--strategy",choices=["sequential","parallel"],default="sequential")
    p.add_argument("--budget",type=int,choices=[1,2],default=2)
    p.add_argument("--fault",choices=["none","fall","management","citation","conflict"],default="none")
    a=p.parse_args()
    if a.action=="schema": r={"permissions":PERMISSIONS,"schema":ToolArgs.model_json_schema()}
    elif a.action=="tool": r=dispatch("fall","search_fall",{"query":"안전대 실제 수량"})
    elif a.action=="invalid": r=invalid_demo()
    elif a.action=="plan": r=plan(a.question)
    elif a.action=="diagram":
        print(GRAPH.get_graph().draw_mermaid())
        for role,g in WORKERS.items(): print(role,g.get_graph().draw_mermaid())
        return
    elif a.action=="ask": r=run(a.question,a.strategy,a.budget,a.fault)
    elif a.action=="evaluate": r=evaluate()
    else: r=optimize()
    print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=="__main__": main()
