"""Lesson 22: deterministic Agentic RAG simulation, no external calls."""
import argparse
import importlib.util
import json
from pathlib import Path
from time import perf_counter
from typing import TypedDict
from pydantic import BaseModel, ConfigDict, Field, field_validator, ValidationError
from langchain_core.tools import StructuredTool
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import StateGraph, START, END

path=Path(__file__).resolve().parent.parent/"chapter06"/"lesson21_lab.py"
spec=importlib.util.spec_from_file_location("lesson21_lab",path)
L21=importlib.util.module_from_spec(spec)
spec.loader.exec_module(L21)
L20=L21.L20
L19=L20.L19

class SearchArgs(BaseModel):
    model_config=ConfigDict(strict=True,extra="forbid")
    query:str=Field(min_length=1,max_length=1000)
    k:int=Field(ge=1,le=3)
    @field_validator("query")
    @classmethod
    def nonblank(cls,v):
        if not v.strip(): raise ValueError("blank query")
        return v

def keyword_search(query:str,k:int):
    """Search synthetic documents using BM25."""
    return L19.search(query,"keyword",k)["hits"]
def hybrid_search(query:str,k:int):
    """Search synthetic documents using improved hybrid ranking."""
    return L19.search(query,"improved",k)["hits"]
TOOLS={t.name:t for t in (
    StructuredTool.from_function(keyword_search,args_schema=SearchArgs),
    StructuredTool.from_function(hybrid_search,args_schema=SearchArgs))}

def dispatch(name,args,call_id,fault="none"):
    if name not in TOOLS:
        return ToolMessage(content='{"error":"UNKNOWN_TOOL"}',tool_call_id=call_id)
    try: validated=SearchArgs.model_validate(args)
    except ValidationError:
        return ToolMessage(content='{"error":"INVALID_ARGS"}',tool_call_id=call_id)
    if fault=="permanent":
        result={"error":"PERMANENT"}
    elif fault=="transient" and name=="keyword_search":
        result={"error":"TRANSIENT"}
    else:
        try: result={"hits":TOOLS[name].invoke(validated.model_dump())}
        except Exception: result={"error":"PERMANENT"}
    return ToolMessage(content=json.dumps(result,ensure_ascii=False),tool_call_id=call_id)

class State(TypedDict,total=False):
    question:str
    search_question:str
    budget:int
    fault:str
    calls:int
    used:list[str]
    hits:list[dict]
    trace:list[dict]
    evidence_trace:list[dict]
    selected:str
    answer:str
    sources:list[dict]
    abstained:bool
    status:str
    reason:str

def plan(s):
    if s["question"] not in L21.SUPPORTED:
        return {"reason":"UNSUPPORTED","selected":""}
    if s["calls"]>=s["budget"]:
        return {"reason":"BUDGET_EXHAUSTED","selected":""}
    for name in TOOLS:
        if name not in s["used"]:
            return {"selected":name}
    return {"reason":"NO_MORE_TOOLS","selected":""}
def next_plan(s):
    return "execute" if s["selected"] else "stop"
def execute(s):
    name=s["selected"]
    n=s["calls"]+1
    k=1 if name=="keyword_search" else 3
    call_id=f"call-{n}"
    request=AIMessage(content="",tool_calls=[{"name":name,"args":{"query":s["search_question"],"k":k},"id":call_id}])
    call=request.tool_calls[0]
    msg=dispatch(call["name"],call["args"],call["id"],s["fault"])
    result=json.loads(msg.content)
    merged={h["chunk_id"]:h for h in s["hits"]}
    for h in result.get("hits",[]): merged.setdefault(h["chunk_id"],h)
    provenance=[{key:h[key] for key in ("document_id","source","page","version","chunk_id")} for h in result.get("hits",[])]
    return {"calls":n,"used":[*s["used"],name],"hits":list(merged.values()),
            "evidence_trace":[*s.get("evidence_trace",[]),{"call_id":call_id,"tool":name,"sources":provenance}],
            "reason":"TOOL_ERROR" if result.get("error") in ("PERMANENT","INVALID_ARGS","UNKNOWN_TOOL") else "",
            "trace":[*s["trace"],{"tool":name,"call_id":call_id,"k":k,
            "error":result.get("error"),"candidate_count":len(merged)}]}
def observe(s):
    if s["reason"]=="TOOL_ERROR": return "stop"
    r=L20.expected(s)
    return "finalize" if not r["abstained"] else "plan"
def finalize(s):
    r=L20.expected(s)
    sources=[dict(x) for x in r["sources"]]
    if s["fault"]=="citation" and sources: sources[0]["page"]=999
    check={**s,"answer":r["answer"],"sources":sources,"abstained":r["abstained"],"status":"GENERATED"}
    delta=L20.validate(check)
    ok=delta.get("status")=="COMPLETED"
    return {"answer":r["answer"] if ok else "근거 검증 실패로 보류",
            "sources":sources if ok else [],"abstained":not ok,
            "status":"COMPLETED" if ok else "ABSTAINED",
            "reason":"EVIDENCE_COMPLETE" if ok else "EVIDENCE_MISMATCH"}
def stop(s):
    return {"status":"ERROR" if s["reason"]=="TOOL_ERROR" else "ABSTAINED",
            "answer":"근거 부족 또는 실행 제한으로 보류","sources":[],"abstained":True}
def build():
    g=StateGraph(State)
    for name,fn in (("plan",plan),("execute",execute),("finalize",finalize),("stop",stop)):
        g.add_node(name,fn)
    g.add_edge(START,"plan")
    g.add_conditional_edges("plan",next_plan,{"execute":"execute","stop":"stop"})
    g.add_conditional_edges("execute",observe,{"stop":"stop","finalize":"finalize","plan":"plan"})
    g.add_edge("finalize",END)
    g.add_edge("stop",END)
    return g.compile()
GRAPH=build()
def run(q,budget=2,fault="none"):
    if not isinstance(q,str) or not q.strip() or len(q)>1000:
        raise ValueError("invalid question")
    if type(budget) is not int or not 1<=budget<=2 or fault not in ("none","transient","permanent","citation"):
        raise ValueError("invalid budget or fault")
    initial={"question":q,"search_question":L19.rewrite(q),"budget":budget,"fault":fault,
             "calls":0,"used":[],"hits":[],"trace":[],"evidence_trace":[],"reason":""}
    return {**GRAPH.invoke(initial,config={"recursion_limit":12}),"mode":"FIXTURE","model_api_calls":0}
def tool_demo(name,q):
    call={"name":name,"args":{"query":q,"k":1},"id":"demo-1"}
    request=AIMessage(content="",tool_calls=[call])
    msg=dispatch(name,call["args"],call["id"])
    return {"request":request.tool_calls,"response":{"tool_call_id":msg.tool_call_id,"content":json.loads(msg.content)}}
def invalid_demo():
    return [json.loads(dispatch(n,a,"invalid").content) for n,a in (
        ("unknown",{"query":"x","k":1}),
        ("keyword_search",{"query":"x","k":"1"}),
        ("keyword_search",{"query":"x","k":1,"extra":True}),
        ("keyword_search",{"query":" ","k":1}))]
def compare(q,budget=2):
    prior=L21.run(q)
    start=perf_counter()
    result=run(q,budget)
    return {"prior":{"answer":prior["answer"],"sources":prior["sources"],"abstained":prior["abstained"],
                     "search_node_visits":sum(x["node"]=="retrieve" for x in prior["trace"])},
            "agent":result,"agent_latency_ms":(perf_counter()-start)*1000}
def evaluate(budget=2):
    rows=[]
    for qid,q,ids,answers in L19.L18.FIXTURE.CASES:
        data=compare(q,budget)
        r=data["agent"]
        expected=set(ids)
        found={h["document_id"] for h in r["hits"]}
        rows.append({"id":qid,"answer_correct":not r["abstained"] and all(a in r["answer"] for a in answers) if ids else r["abstained"],
            "evidence_ids_correct":{x["document_id"] for x in r["sources"]}==expected,
            "coverage":len(expected&found)/len(expected) if expected else None,
            "abstention_correct":r["abstained"]==(not ids),
            "prior_abstention_equal":r["abstained"]==data["prior"]["abstained"],
            "tool_calls":r["calls"],"reason":r["reason"],"latency_ms":data["agent_latency_ms"]})
    return {"mode":"FIXTURE","dataset":"fixture-v1","budget":budget,"model_api_calls":0,"rows":rows}
def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["schema","tool","invalid","ask","compare","evaluate","diagram"])
    p.add_argument("--name",default="keyword_search")
    p.add_argument("--question",default="안전대 실제 수량")
    p.add_argument("--budget",type=int,choices=[1,2],default=2)
    p.add_argument("--fault",choices=["none","transient","permanent","citation"],default="none")
    a=p.parse_args()
    if a.action=="diagram": print(GRAPH.get_graph().draw_mermaid());return
    if a.action=="schema": r={n:{"description":t.description,"schema":t.args_schema.model_json_schema()} for n,t in TOOLS.items()}
    elif a.action=="tool": r=tool_demo(a.name,a.question)
    elif a.action=="invalid": r=invalid_demo()
    elif a.action=="ask": r=run(a.question,a.budget,a.fault)
    elif a.action=="compare": r=compare(a.question,a.budget)
    else: r=evaluate(a.budget)
    print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=="__main__": main()
