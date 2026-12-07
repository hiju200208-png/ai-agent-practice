"""Lesson 25 local integration and lifecycle simulations. No external API calls."""
import argparse
import copy
import importlib.util
import json
from pathlib import Path

path=Path(__file__).resolve().parent.parent/"chapter09"/"lesson24_lab.py"
spec=importlib.util.spec_from_file_location("lesson24_lab",path)
L24=importlib.util.module_from_spec(spec)
spec.loader.exec_module(L24)
STRATEGIES=("single","sequential","parallel")

def execute(question,strategy="single"):
    if strategy not in STRATEGIES: raise ValueError("invalid strategy")
    r=L24.L23.run(question,budget=2) if strategy=="single" else L24.run(question,strategy,budget=2)
    return {k:r[k] for k in ("mode","answer","sources","abstained","status","reason","calls","elapsed_ms","model_api_calls")}

def evaluate():
    return L24.evaluate()

class ManifestStore:
    """Sequential in-memory manifest simulation, not an index or database."""
    def __init__(self,initial):
        self.active=copy.deepcopy(initial)
        self.previous=None
        self.candidate=None
    def stage(self,docs,approved=False):
        self.candidate=None
        if approved is not True: raise ValueError("approval required")
        if any(d.get("dimension")!=1536 or not d.get("hash") for d in docs.values()):
            raise ValueError("invalid manifest metadata")
        self.candidate=copy.deepcopy(docs)
        return {"new":sorted(set(docs)-set(self.active)),
                "removed":sorted(set(self.active)-set(docs)),
                "changed":sorted(k for k in docs.keys() & self.active.keys() if docs[k]!=self.active[k]),
                "unchanged":sorted(k for k in docs.keys() & self.active.keys() if docs[k]==self.active[k])}
    def activate(self,verified=False):
        if verified is not True or self.candidate is None: raise ValueError("verified candidate required")
        self.previous,self.active=self.active,self.candidate
        self.candidate=None
    def rollback(self):
        if self.previous is None: raise ValueError("no previous version")
        self.active,self.previous=self.previous,None
def document_demo():
    def d(h): return {"hash":h,"dimension":1536}
    store=ManifestStore({"A":d("fixture-a1"),"B":d("fixture-b1"),"D":d("fixture-d1")})
    before=copy.deepcopy(store.active)
    diff=store.stage({"A":d("fixture-a1"),"B":d("fixture-b2"),"C":d("fixture-c1")},approved=True)
    store.activate(verified=True)
    after=copy.deepcopy(store.active)
    store.rollback()
    return {"before":before,"diff":diff,"after":after,"rollback":store.active,"scope":"manifest_only"}

GATES=("local","data","deployment","operations","student")
class ReleaseGate:
    def __init__(self):
        self.active="fixture-v1"
        self.previous=None
    def promote(self,version,evidence,approved=False):
        if approved is not True or any(evidence.get(g)!="PASS" for g in GATES):
            return "HOLD"
        self.previous,self.active=self.active,version
        return "SIMULATED_PROMOTION"
    def rollback(self):
        if self.previous is None: raise ValueError("no previous release")
        self.active,self.previous=self.previous,None
        return self.active
def release_demo():
    gate=ReleaseGate()
    rejected=gate.promote("fixture-v2",{"local":"PASS"},True)
    unchanged=gate.active
    accepted=gate.promote("fixture-v2",{g:"PASS" for g in GATES},True)
    return {"missing_evidence":rejected,"unchanged":unchanged,"simulation":accepted,
            "promoted":gate.active,"rollback":gate.rollback(),"scope":"simulation_only"}
def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["adapters","evaluate","documents","release"])
    a=p.parse_args()
    if a.action=="adapters": r={s:execute("안전대 실제 수량",s) for s in STRATEGIES}
    elif a.action=="evaluate": r=evaluate()
    elif a.action=="documents": r=document_demo()
    else: r=release_demo()
    print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=="__main__": main()
