"""Lesson 19: offline ranking comparison, no external APIs."""
import argparse
import importlib.util
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter

path=Path(__file__).resolve().parent.parent/"chapter03"/"lesson18_lab.py"
spec=importlib.util.spec_from_file_location("lesson18_lab",path)
L18=importlib.util.module_from_spec(spec)
spec.loader.exec_module(L18)
PROFILES=("baseline","keyword","hybrid","rewrite","improved")
def tokens(s):
    return re.findall(r"[\w]+",s.lower())

def corpus():
    return [L18.asdict(d) for d in L18.split(L18.documents())]

def bm25(question, docs, k1=1.5, b=.75):
    if not docs: return []
    words=[tokens(d["text"]) for d in docs]
    avg=sum(map(len,words))/len(words) or 1
    query=set(tokens(question))
    df={t:sum(t in w for w in words) for t in query}
    out=[]
    for d,w in zip(docs,words):
        counts=Counter(w)
        score=sum(math.log(1+(len(docs)-df[t]+.5)/(df[t]+.5))*
                  counts[t]*(k1+1)/(counts[t]+k1*(1-b+b*len(w)/avg))
                  for t in query if counts[t])
        if score>0: out.append({**d,"score":score})
    return sorted(out,key=lambda x:(-x["score"],x["chunk_id"]))

def vector(question):
    return [{**L18.asdict(d),"score":s} for d,s in L18.search(question,3)]

def rrf(rankings,c=60):
    scores=defaultdict(float)
    items={}
    for ranking in rankings:
        seen=set()
        for rank,d in enumerate(ranking,1):
            key=d["chunk_id"]
            if key in seen: continue
            seen.add(key)
            items[key]=d
            scores[key]+=1/(c+rank)
    return sorted([{**items[key],"score":score} for key,score in scores.items()],
                  key=lambda x:(-x["score"],x["chunk_id"]))

def rewrite(q):
    # Only one explicitly supported paraphrase; preserve all other text.
    return "안전대 실제 수량" if q=="안전대 보유 수량" else q

def rerank(q,hits):
    terms=("실제 수량","필요 수량","관리 절차")
    return sorted(hits,key=lambda h:-sum(t in q and t in h["text"] for t in terms))

def search(q,profile="improved",k=3):
    if profile not in PROFILES or not 1<=k<=3: raise ValueError("invalid profile or k")
    rq=rewrite(q) if profile in ("rewrite","improved") else q
    if profile=="baseline": hits=vector(q)
    elif profile=="keyword": hits=bm25(q,corpus())
    else: hits=rrf([vector(rq),bm25(rq,corpus())])
    before=[h["document_id"] for h in hits]
    if profile=="improved": hits=rerank(rq,hits)
    return {"original_question":q,"search_question":rq,"profile":profile,
            "score_type":"cosine" if profile=="baseline" else "BM25" if profile=="keyword" else "RRF",
            "candidate_order_before_rerank":before,"hits":hits[:k]}

def ask(q,profile="improved",k=3):
    if profile=="baseline":
        return L18.CHAIN.invoke({"question":q,"k":k})
    data=search(q,profile,k)
    supported={case[1] for case in L18.FIXTURE.CASES}|{"안전대 보유 수량"}
    if q not in supported:
        result={"mode":"FIXTURE","question":q,"hits":data["hits"],"answer":"지원 범위 밖으로 보류",
                "sources":[],"abstained":True,"model_api_calls":0}
    else:
        result=L18.answer_from_evidence({"question":data["search_question"],"hits":data["hits"]})
        result["question"]=q
    return {**result,"search_question":data["search_question"],"profile":profile}

def filter_demo():
    docs=[{"id":"FALL-01","version":"v1","active":False,"domain":"fall"},
          {"id":"FALL-01","version":"v2","active":True,"domain":"fall"},
          {"id":"MGMT-01","version":"v1","active":True,"domain":"management"}]
    return {"before":docs,"eligible":[d for d in docs if d["active"] and d["domain"]=="fall"]}

def evaluate(k=3):
    results={}
    for profile in PROFILES:
        rows=[]
        for qid,q,ids,answers in L18.FIXTURE.CASES:
            start=perf_counter()
            result=ask(q,profile,k)
            elapsed=(perf_counter()-start)*1000
            expected=set(ids)
            ranked=[h["document_id"] for h in result["hits"]]
            cited={h["document_id"] for h in result["sources"]}
            rank=next((i for i,d in enumerate(ranked,1) if d in expected),None)
            rows.append({"id":qid,"hit_at_k":bool(rank) if expected else None,
                "reciprocal_rank":(1/rank if rank else 0) if expected else None,
                "coverage":len(expected&set(ranked))/len(expected) if expected else None,
                "answer_correct":not result["abstained"] and all(a in result["answer"] for a in answers) if expected else None,
                "evidence_ids_correct":cited==expected,
                "abstention_correct":result["abstained"]==(not expected),
                "latency_ms":elapsed,"ranked_ids":ranked})
        metrics={}
        for key in ("hit_at_k","reciprocal_rank","coverage","answer_correct","evidence_ids_correct","abstention_correct","latency_ms"):
            values=[r[key] for r in rows if r[key] is not None]
            metrics[key]={"mean":sum(values)/len(values) if values else None,"n":len(values)}
        results[profile]={"rows":rows,"metrics":metrics}
    return {"mode":"FIXTURE","dataset":"fixture-v1","top_k":k,"model_api_calls":0,"external_api_cost":0,"profiles":results}

def tune(q):
    queries=list(dict.fromkeys([q,rewrite(q)]))
    rankings=[vector(x) for x in queries]
    hits=rrf(rankings)
    return {"queries":queries,"local_searches":len(queries),
            "top_k":{k:[d["document_id"] for d in hits[:k]] for k in (1,2,3)}}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["search","ask","rewrite","filter","evaluate","tune"])
    p.add_argument("--profile",choices=PROFILES,default="improved")
    p.add_argument("--question",default="안전대 실제 수량")
    p.add_argument("--k",type=int,choices=[1,2,3],default=3)
    a=p.parse_args()
    if a.action=="search": r=search(a.question,a.profile,a.k)
    elif a.action=="ask": r=ask(a.question,a.profile,a.k)
    elif a.action=="rewrite": r={"original":a.question,"rewritten":rewrite(a.question)}
    elif a.action=="filter": r=filter_demo()
    elif a.action=="evaluate": r=evaluate(a.k)
    else: r=tune(a.question)
    print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=="__main__": main()
