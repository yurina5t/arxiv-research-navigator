"""Методика docs/rag_metrics.md на поиске по arXiv. Нужен OPENROUTER_API_KEY в .env, запуск из корня репозитория.

    python scripts/eval_rag_arxiv.py live|full|demo [сколько вопросов] [имя прогона]

Ответы: data/raw/retrieval_eval/internet_rag_metrics/, в Git эта папка не попадает. Существующие файлы не перезаписываются:
для повторного запуска укажите новое имя прогона.
"""

import json,os,sys,time
from dataclasses import replace
root=os.getcwd(); sys.path[:0]=[root,root+"/scripts"]
from dotenv import load_dotenv; load_dotenv(".env")
what=sys.argv[1]; limit=int(sys.argv[2]) if len(sys.argv)>2 else 99; tag="_"+sys.argv[3] if len(sys.argv)>3 else ""
if what=="demo": os.environ["ARXIV_DATA_DIR"]="data/demo"
else: os.environ["ARXIV_DATA_DIR"]=""
from langchain_openai import ChatOpenAI
import backend.app.utils.llm as llm
llm.get_chat_model=lambda: ChatOpenAI(base_url="https://openrouter.ai/api/v1",api_key=os.environ["OPENROUTER_API_KEY"],model="qwen/qwen3.6-35b-a3b",temperature=0,max_completion_tokens=8192,timeout=60,max_retries=1,extra_body={"reasoning":{"enabled":False},"provider":{"require_parameters":True}})
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.graph.nodes import answer,extract,query_parse,retrieve,translate_table
from eval_rag import lines,ROOT
demo={json.loads(l)["arxiv_id"] for l in open("data/demo/processed/chunks.jsonl")}
en=json.load(open("data/gold/demo_queries_en.json"))
Q=[q for p in lines(ROOT/"data/gold/gold.jsonl") if p["arxiv_id"] in demo for q in p["questions"]][:limit]
base=retrieve.settings
for m in (extract,translate_table): m.llm_is_configured=lambda:False
def setup(model,k):
    for m in (query_parse,answer): m.llm_is_configured=lambda:model
    for m in (retrieve,answer): m.settings=replace(base,top_k_chunks=k)
F=dict(period={"from":"2025-11-01","to":"2026-10-31"},categories=["cs.CL","cs.AI","cs.IR","cs.LG"])
plans={"live":[("arxiv_en",False,8),("arxiv_llm",True,20)],"full":[("full_en",False,8)],"demo":[("demo_en",False,8)]}[what]
D="data/raw/retrieval_eval/internet_rag_metrics/"
paths={n:D+n+("_smoke" if limit<51 else "")+tag+".jsonl" for n,_,_ in plans}
if busy:=[p for p in paths.values() if os.path.exists(p)]: sys.exit("Уже есть: "+", ".join(busy)+". Укажите имя нового прогона третьим аргументом.")
os.makedirs(D,exist_ok=True)
out={n:open(p,"x") for n,p in paths.items()}
with TestClient(app) as c:
    for i,q in enumerate(Q):
        for name,model,k in plans:
            setup(model,k); t=time.time(); rec={"id":q["id"],"question":q["question"]}
            r=c.post("/query",json={"question":q["question"] if model else en[q["id"]],"mode":"production" if what=="live" else "test",**F})
            if r.status_code==200: rec["response"]=r.json()
            else: rec["error"]=f"{r.status_code} {r.text[:200]}"
            rec["sec"]=round(time.time()-t,1); print(json.dumps(rec,ensure_ascii=False),file=out[name],flush=True)
            if i%10==0 or "error" in rec: print(name,i,rec["sec"],rec.get("error","ok"),flush=True)
