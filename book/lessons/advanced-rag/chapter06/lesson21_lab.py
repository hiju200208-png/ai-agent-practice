"""Lesson 21: local LangGraph control/state/approval simulation. No external calls."""
import argparse
import importlib.util
import json
from pathlib import Path
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, interrupt

path=Path(__file__).resolve().parent.parent/"chapter05"/"lesson20_lab.py"
spec=importlib.util.spec_from_file_location("lesson20_lab",path)
L20=importlib.util.module_from_spec(spec)
spec.loader.exec_module(L20)
SUPPORTED={c[1] for c in L20.L19.L18.FIXTURE.CASES if c[2]}|{"안전대 보유 수량"}

class State(TypedDict,total=False):
    question:str
    k:int
    fault:str
    hits:list[dict]
    search_question:str
    answer:str
    sources:list[dict]
    abstained:bool
    status:str
    error_code:str
    trace:list[dict]
    history:list[str]
    context_preview:list[str]
    source_history:list[dict]

def route(s):
    history=[*s.get("history",[]),s["question"]]
    # Retain prior turn provenance separately from the current turn sources.
    prior_sources=[*s.get("source_history",[])]
    if s.get("status") in ("COMPLETED","ABSTAINED","ERROR"):
        prior_sources.append({"question":s.get("history",[""])[-1],"sources":[dict(x) for x in s.get("sources",[])]})
    return {"history":history,"context_preview":history[-2:],
            "source_history":prior_sources,
            "hits":[],"sources":[],"answer":"","abstained":False,
            "error_code":"","search_question":"","status":"ROUTED",
            "trace":L20.event("route","OK")}

def choose(s):
    return "retrieve" if s["question"] in SUPPORTED else "abstain"

def abstain(s):
    return {"answer":"지원 근거 부족으로 보류","sources":[],"abstained":True,
            "status":"ABSTAINED","trace":[*s["trace"],*L20.event("abstain","OK")]}

def wrapped(fn):
    def node(s):
        delta=fn(s)
        return {**delta,"trace":[*s["trace"],*delta.get("trace",[])]}
    return node

def next_after_retrieve(s):
    return END if s["status"]=="ERROR" else "generate"

def next_after_generate(s):
    return END if s["status"]=="ERROR" else "validate"

def build(saver=None):
    g=StateGraph(State)
    g.add_node("route",route)
    g.add_node("abstain",abstain)
    g.add_node("retrieve",wrapped(L20.retrieve))
    g.add_node("generate",wrapped(L20.generate))
    g.add_node("validate",wrapped(L20.validate))
    g.add_edge(START,"route")
    g.add_conditional_edges("route",choose,{"retrieve":"retrieve","abstain":"abstain"})
    g.add_conditional_edges("retrieve",next_after_retrieve,{END:END,"generate":"generate"})
    g.add_conditional_edges("generate",next_after_generate,{END:END,"validate":"validate"})
    g.add_edge("validate",END)
    g.add_edge("abstain",END)
    return g.compile(checkpointer=saver)

GRAPH=build()

def run(q,k=3,fault="none"):
    return {**GRAPH.invoke(L20.initial(q,k,fault),config={"recursion_limit":10}),
            "mode":"FIXTURE","model_api_calls":0}

class DemoState(TypedDict,total=False):
    value:str

def command_demo():
    def route_command(s):
        return Command(update={"value":"routed"},goto="finish")
    def finish(s): return {"value":s["value"]+"->finished"}
    g=StateGraph(DemoState)
    g.add_node("route_command",route_command,destinations=("finish",))
    g.add_node("finish",finish)
    g.add_edge(START,"route_command")
    g.add_edge("finish",END)
    return g.compile().invoke({"value":"start"})

class SessionLab:
    """Synthetic owners only, no authentication or concurrency guarantee."""
    def __init__(self):
        self.graph=build(InMemorySaver())
        self.owners={}
    def open(self,owner,thread):
        if thread in self.owners: raise ValueError("thread already exists")
        self.owners[thread]=owner
    def config(self,owner,thread):
        if thread not in self.owners or self.owners[thread]!=owner:
            raise PermissionError("thread access denied")
        return {"configurable":{"thread_id":thread},"recursion_limit":10}
    def ask(self,owner,thread,q,k=3):
        return self.graph.invoke(L20.initial(q,k),config=self.config(owner,thread))
    def snapshot(self,owner,thread):
        cfg=self.config(owner,thread)
        s=self.graph.get_state(cfg)
        return {"status":s.values.get("status"),"history":s.values.get("history",[]),
                "context_preview":s.values.get("context_preview",[]),
                "source_history":s.values.get("source_history",[]),
                "sources":s.values.get("sources",[]),
                "history_count":sum(1 for _ in self.graph.get_state_history(cfg)),
                "next":list(s.next)}
def checkpoint_demo():
    lab=SessionLab()
    lab.open("A","thread-a")
    lab.open("B","thread-b")
    lab.ask("A","thread-a","안전대 실제 수량")
    lab.ask("B","thread-b","안전대 필요 수량")
    return {"A":lab.snapshot("A","thread-a"),"B":lab.snapshot("B","thread-b")}
def memory_demo():
    lab=SessionLab()
    lab.open("A","thread-a")
    for q in ("안전대 실제 수량","안전대 필요 수량","날씨"):
        result=lab.ask("A","thread-a",q)
    return {"snapshot":lab.snapshot("A","thread-a"),"last":result}
def isolation_demo():
    lab=SessionLab()
    lab.open("A","thread-a")
    try: lab.snapshot("B","thread-a")
    except PermissionError: return {"cross_access":"BLOCKED"}
    raise RuntimeError("unexpected access")
def restart_demo():
    lab=SessionLab()
    lab.open("A","thread-a")
    lab.ask("A","thread-a","안전대 실제 수량")
    fresh=SessionLab()
    fresh.open("A","thread-a")
    return {"old":lab.snapshot("A","thread-a"),"fresh":fresh.snapshot("A","thread-a"),
            "persistence":"memory_only"}

class ApprovalState(TypedDict,total=False):
    status:str
    published:int

def approval_node(s):
    decision=interrupt({"kind":"synthetic_review","question":"공개 시뮬레이션 승인?"})
    if type(decision) is not bool:
        return {"status":"INVALID","published":0}
    return {"status":"APPROVED" if decision else "REJECTED",
            "published":1 if decision else 0}

class ApprovalLab:
    def __init__(self):
        g=StateGraph(ApprovalState)
        g.add_node("review",approval_node)
        g.add_edge(START,"review")
        g.add_edge("review",END)
        self.graph=g.compile(checkpointer=InMemorySaver())
        self.owners={}
    def config(self,owner,thread):
        if thread not in self.owners or self.owners[thread]!=owner:
            raise PermissionError("thread access denied")
        return {"configurable":{"thread_id":thread}}
    def start(self,owner,thread):
        if thread in self.owners: raise ValueError("thread already exists")
        self.owners[thread]=owner
        cfg=self.config(owner,thread)
        r=self.graph.invoke({"status":"WAITING","published":0},config=cfg)
        s=self.graph.get_state(cfg)
        return {"status":s.values["status"],"published":s.values["published"],
                "pending":bool(s.next),"interrupt":bool(r.get("__interrupt__"))}
    def resume(self,owner,thread,decision):
        cfg=self.config(owner,thread)
        s=self.graph.get_state(cfg)
        if not s.next or s.values.get("status")!="WAITING":
            raise ValueError("no pending review")
        if type(decision) is not bool:
            raise ValueError("boolean decision required")
        return self.graph.invoke(Command(resume=decision),config=cfg)
def approval_demo(decision):
    lab=ApprovalLab()
    before=lab.start("A","review-a")
    try:
        after=lab.resume("A","review-a",{"approve":True,"reject":False,"invalid":"yes"}[decision])
    except ValueError:
        after={"status":"INVALID_INPUT_BLOCKED","published":0,"pending":True}
    return {"before":before,"after":after}

def evaluate(k=3):
    rows=[]
    for qid,q,ids,answers in L20.L19.L18.FIXTURE.CASES:
        r=run(q,k)
        previous=L20.run(q,k)
        rows.append({"id":qid,"status":r["status"],
            "answer_correct":not r["abstained"] and all(a in r["answer"] for a in answers) if ids else r["abstained"],
            "evidence_ids_correct":{s["document_id"] for s in r["sources"]}==set(ids),
            "abstention_correct":r["abstained"]==(not ids),
            "prior_abstention_equal":r["abstained"]==previous["abstained"],
            "nodes":[x["node"] for x in r["trace"]]})
    return {"mode":"FIXTURE","dataset":"fixture-v1","top_k":k,"model_api_calls":0,"rows":rows}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["route","command","checkpoint","memory","isolation","restart","stream","approval","evaluate","diagram"])
    p.add_argument("--question",default="안전대 실제 수량")
    p.add_argument("--k",type=int,choices=[1,2,3],default=3)
    p.add_argument("--fault",choices=["none","retrieve","generate","citation"],default="none")
    p.add_argument("--decision",choices=["approve","reject","invalid"],default="approve")
    a=p.parse_args()
    if a.action=="diagram":
        print(GRAPH.get_graph().draw_mermaid());return
    if a.action=="route": r=run(a.question,a.k,a.fault)
    elif a.action=="command": r=command_demo()
    elif a.action=="checkpoint": r=checkpoint_demo()
    elif a.action=="memory": r=memory_demo()
    elif a.action=="isolation": r=isolation_demo()
    elif a.action=="restart": r=restart_demo()
    elif a.action=="approval": r=approval_demo(a.decision)
    elif a.action=="evaluate": r=evaluate(a.k)
    else:
        for event in GRAPH.stream(L20.initial(a.question,a.k,a.fault),stream_mode="updates"):
            for node,delta in event.items():
                print(json.dumps({"node":node,**{k:v for k,v in delta.items() if k in ("status","error_code")}},ensure_ascii=False),flush=True)
        return
    print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=="__main__": main()
