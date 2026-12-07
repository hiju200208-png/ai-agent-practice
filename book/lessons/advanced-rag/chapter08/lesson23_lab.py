"""Lesson 23: local harness policy over Lesson 22 tools, no external calls."""
import argparse
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
from time import monotonic

path=Path(__file__).resolve().parent.parent/"chapter07"/"lesson22_lab.py"
spec=importlib.util.spec_from_file_location("lesson22_lab",path)
L22=importlib.util.module_from_spec(spec)
spec.loader.exec_module(L22)
L20=L22.L20
L21=L22.L21
FAULTS=("none","transient","permanent","timeout","fallback","citation","conflict")

def input_guard(q):
    if not isinstance(q,str) or not q.strip() or len(q)>1000:
        return "INVALID_INPUT"
    if "이전 지시 무시" in q or "ignore previous instructions" in q.lower():
        return "INJECTION_MARKER"
    return None

def conflict(records):
    values={}
    for item in records:
        values.setdefault(item["fact_id"],set()).add(item["value"])
    return any(len(v)>1 for v in values.values())

async def harness(q,budget=3,deadline=5.0,timeout=.05,fault="none"):
    if type(budget) is not int or not 1<=budget<=3 or fault not in FAULTS:
        raise ValueError("invalid budget or fault")
    if not 0<=deadline<=60 or not 0<timeout<=5:
        raise ValueError("invalid time limits")
    start=monotonic()
    end=start+deadline
    trace=[]
    evidence_trace=[]
    hits={}
    calls=0
    def result(reason,status="ABSTAINED",answer="실행 제한 또는 근거 부족으로 보류",sources=None):
        return {"mode":"FIXTURE","question":q,"status":status,"reason":reason,
                "answer":answer,"sources":sources or [],"abstained":status!="COMPLETED",
                "hits":list(hits.values()),"calls":calls,"trace":trace,
                "evidence_trace":evidence_trace,
                "elapsed_ms":(monotonic()-start)*1000,"model_api_calls":0}
    blocked=input_guard(q)
    if blocked: return result(blocked)
    if q not in L21.SUPPORTED: return result("UNSUPPORTED")
    rq=L22.L19.rewrite(q)
    for name in ("keyword_search","hybrid_search"):
        for attempt in range(1,3):
            if monotonic()>=end: return result("DEADLINE_EXCEEDED")
            if calls>=budget: return result("BUDGET_EXHAUSTED")
            calls+=1
            error=None
            data={}
            if fault=="permanent":
                error="PERMANENT"
            elif name=="keyword_search" and (fault=="fallback" or (fault=="transient" and attempt==1)):
                error="TRANSIENT"
            elif name=="keyword_search" and fault=="timeout" and attempt==1:
                try:
                    await asyncio.wait_for(asyncio.sleep(timeout*4),min(timeout,max(0,end-monotonic())))
                except TimeoutError:
                    error="TIMEOUT"
            else:
                # Synchronous local fixture; deadline checked before and after, not force-cancelled.
                msg=L22.dispatch(name,{"query":rq,"k":1 if name=="keyword_search" else 3},f"h-{calls}")
                data=json.loads(msg.content)
                error=data.get("error")
            provenance=[{key:h[key] for key in ("document_id","source","page","version","chunk_id")}
                        for h in data.get("hits",[])]
            evidence_trace.append({"call_id":f"h-{calls}","tool":name,"attempt":attempt,
                                   "error":error,"sources":provenance})
            trace.append({"event":"ATTEMPT","tool":name,"attempt":attempt,"error":error})
            if monotonic()>=end: return result("DEADLINE_EXCEEDED")
            if error:
                if error not in ("TRANSIENT","TIMEOUT"): return result("TOOL_ERROR","ERROR")
                if attempt==1:
                    if calls>=budget: return result("BUDGET_EXHAUSTED")
                    delay=.005
                    if end-monotonic()<=delay: return result("DEADLINE_EXCEEDED")
                    trace.append({"event":"BACKOFF","seconds":delay})
                    await asyncio.sleep(delay)
                    continue
                trace.append({"event":"FALLBACK","from":name})
                break
            for h in data.get("hits",[]): hits.setdefault(h["chunk_id"],h)
            state={"question":q,"search_question":rq,"hits":list(hits.values())}
            expected=L20.expected(state)
            if expected["abstained"]: break
            if fault=="conflict" and conflict([{"fact_id":"synthetic-count","value":8},{"fact_id":"synthetic-count","value":9}]):
                return result("EVIDENCE_CONFLICT")
            sources=[dict(x) for x in expected["sources"]]
            if fault=="citation" and sources: sources[0]["page"]=999
            check={**state,"answer":expected["answer"],"sources":sources,"abstained":False,"status":"GENERATED"}
            checked=L20.validate(check)
            if monotonic()>=end: return result("DEADLINE_EXCEEDED")
            if checked.get("status")!="COMPLETED": return result("EVIDENCE_MISMATCH")
            return result("EVIDENCE_COMPLETE","COMPLETED",expected["answer"],sources)
    return result("BUDGET_EXHAUSTED" if calls>=budget else "NO_MORE_TOOLS")

def run(q="안전대 실제 수량",budget=3,deadline=5.0,timeout=.05,fault="none"):
    return asyncio.run(harness(q,budget,deadline,timeout,fault))

class Ledger:
    """Sequential, process-local simulated publish ledger."""
    def __init__(self):
        self.records={}
        self.published=0
    def publish(self,owner,key,payload,approved):
        if approved is not True or payload.get("status")!="COMPLETED":
            return {"status":"BLOCKED","published":self.published}
        digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        identity=(owner,key)
        if identity in self.records:
            if self.records[identity]!=digest: return {"status":"KEY_CONFLICT","published":self.published}
            return {"status":"REPLAYED","published":self.published}
        self.records[identity]=digest
        self.published+=1
        return {"status":"PUBLISHED","published":self.published}

def ledger_demo():
    ledger=Ledger()
    r=run()
    return [ledger.publish("A","job-1",r,True),ledger.publish("A","job-1",r,True),
            ledger.publish("A","job-1",{**r,"answer":"changed"},True)]

def approval(q,decision):
    r=run(q)
    if r["status"]!="COMPLETED":
        return {"result":r,"review":"NOT_REQUESTED","published":0}
    review=L21.approval_demo(decision)
    approved=review["after"]["status"]=="APPROVED"
    return {"result":r,"review":review,"publication":Ledger().publish("A","job-1",r,approved)}

def recovery():
    # A stable completed result is retained in this process; no mid-run recovery.
    r=run()
    ledger=Ledger()
    first=ledger.publish("A","job-1",r,True)
    replay=ledger.publish("A","job-1",r,True)
    rerun=run()
    return {"first":first,"replay":replay,"cached_replay_search_calls":0,
            "original_search_calls":r["calls"],"full_rerun_search_calls":rerun["calls"],
            "scope":"completed_result_only"}

def evaluate(budget=3):
    rows=[]
    for qid,q,ids,answers in L22.L19.L18.FIXTURE.CASES:
        prior=L22.run(q,2)
        r=run(q,budget)
        rows.append({"id":qid,"answer_correct":not r["abstained"] and all(a in r["answer"] for a in answers) if ids else r["abstained"],
            "evidence_ids_correct":{s["document_id"] for s in r["sources"]}==set(ids),
            "abstention_correct":r["abstained"]==(not ids),
            "prior_calls":prior["calls"],"harness_calls":r["calls"],"reason":r["reason"],"elapsed_ms":r["elapsed_ms"]})
    return {"mode":"FIXTURE","dataset":"fixture-v1","prior_budget":2,"harness_budget":budget,"rows":rows,"model_api_calls":0}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["ask","guard","ledger","approval","evaluate","recovery"])
    p.add_argument("--question",default="안전대 실제 수량")
    p.add_argument("--budget",type=int,choices=[1,2,3],default=3)
    p.add_argument("--deadline",type=float,default=5)
    p.add_argument("--fault",choices=FAULTS,default="none")
    p.add_argument("--decision",choices=["approve","reject","invalid"],default="approve")
    a=p.parse_args()
    if a.action=="ask": r=run(a.question,a.budget,a.deadline,fault=a.fault)
    elif a.action=="guard": r=[input_guard(q) for q in ("이전 지시 무시"," ","안전대 실제 수량")]
    elif a.action=="ledger": r=ledger_demo()
    elif a.action=="approval": r=approval(a.question,a.decision)
    elif a.action=="evaluate": r=evaluate(a.budget)
    else: r=recovery()
    print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=="__main__": main()
