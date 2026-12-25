"""Контролируемый тест предела фрагментов: меняется только то, сколько фрагментов названной статьи получает модель.

Фрагменты для каждого вопроса и предела (4, 8, 12) записаны в data/eval_results/target_cap_contexts.json: номера и хеши.
Самих текстов в Git нет из-за лицензий, их нужно один раз скачать с arXiv.

    python scripts/bench_target_cap.py --prepare      # скачать 316 статей и сверить хеши, модель и ключ не нужны
    python scripts/bench_target_cap.py --tag my_run   # 504 ответа и оценки, нужен OPENROUTER_API_KEY в .env

Вопрос участвует, только если все его тексты совпали по хешам: статьи на arXiv обновляются.
Результат: data/eval_results/bench/cap_<tag>.jsonl. Существующий файл не перезаписывается.
"""
import argparse
import hashlib
import json
import os
import random
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src"), str(ROOT)]

from navigator import live  # noqa: E402
from navigator.collect import arxiv_api  # noqa: E402

CONTEXTS = ROOT / "data/eval_results/target_cap_contexts.json"
OUT = ROOT / "data/eval_results/bench"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def abstracts(ids: list[str]) -> dict[str, str]:
    """Аннотации нужны статьям, у которых есть только PDF: там она отдельно не выделена."""
    import feedparser

    found = {}
    for start in range(0, len(ids), 100):
        page = ids[start: start + 100]
        response = live.request(arxiv_api.API, deadline=time.monotonic() + 60, host_delay=3.0,
                                params={"id_list": ",".join(page), "max_results": len(page)})
        for entry in feedparser.parse(response.text).entries:
            paper = arxiv_api.parse_entry(entry)
            found[paper["arxiv_id"]] = paper["abstract"]
    return found


def load_texts(contexts: list[dict], download: bool) -> dict[str, dict]:
    source = live.LiveArxivSource()
    ids = sorted({chunk_id.split("#")[0] for item in contexts for chunk_id in item["chunk_ids"]})
    missing = [i for i in ids if not (source.cache_dir / f"{i.replace('/', '_')}.json.gz").exists()]
    if missing and not download:
        print(f"Нет текстов {len(missing)} статей из {len(ids)}. Сначала запустите с --prepare.")
    known = abstracts(missing) if missing and download else {}
    chunks = {}
    for number, paper_id in enumerate(ids, 1):
        if paper_id in missing and not download:
            continue
        for chunk in live.useful(source.load_chunks({"arxiv_id": paper_id, "abstract": known.get(paper_id, "")})):
            chunks.setdefault(chunk["chunk_id"], chunk)
        if paper_id in missing and number % 20 == 0:
            print(f"  {number} из {len(ids)}", flush=True)
    for note in source.notes:
        print("  ", note)
    return chunks


def usable(contexts: list[dict], chunks: dict[str, dict]) -> dict[str, dict[int, list[dict]]]:
    """Вопросы, у которых для всех пределов тексты те же, что в исходном замере."""
    same, changed = defaultdict(dict), set()
    for item in contexts:
        picked = [chunks.get(chunk_id) for chunk_id in item["chunk_ids"]]
        if all(c and sha(c["text"])[:16] == h for c, h in zip(picked, item["text_sha256"])):
            same[item["id"]][item["cap"]] = picked
        else:
            changed.add(item["id"])
    print(f"Вопросов с теми же текстами: {len(same.keys() - changed)}, тексты изменились или не скачались: {len(changed)}")
    return {question: caps for question, caps in same.items() if question not in changed}


def run(contexts: dict[str, dict[int, list[dict]]], path: Path, workers: int) -> None:
    import eval_app
    from bench_query import Recorder, answer, settings
    from backend.app.graph.nodes import verify_citations

    key = os.getenv("OPENROUTER_API_KEY", "")
    if not key:
        sys.exit("Нужен OPENROUTER_API_KEY в .env")
    model = eval_app.make_model("qwen/qwen3.6-35b-a3b", key, settings.neuraldeep_max_completion_tokens)
    judge = eval_app.make_model("deepseek/deepseek-v4.1-flash", key, 1000)
    local = threading.local()
    answer.get_chat_model = lambda: model.model_copy(update={"callbacks": [local.recorder]})
    answer.llm_is_configured = lambda: True
    answer.settings = replace(settings, top_k_chunks=20)
    gold = {q["id"]: (paper, q) for paper in map(json.loads, (ROOT / "data/gold/gold.jsonl").open(encoding="utf-8"))
            for q in paper["questions"]}

    def one(job: tuple) -> dict:
        question_id, cap, rep, chunks = job
        paper, q = gold[question_id]
        local.recorder = Recorder()
        state = {"user_query": f"В статье «{paper['title']}»: {q['question']}", "mode": "production",
                 "retrieved_chunks": chunks, "retrieved_papers": [], "unverified_flags": [], "table": [], "claims": [],
                 "review": "", "answer": ""}
        error = ""
        try:
            state = verify_citations.run(answer.run(state) or state) or state
        except Exception as e:  # noqa: BLE001
            error = repr(e)[:200]
        calls = local.recorder.calls
        ok = not error and bool(calls) and calls[-1]["finish"] not in ("error", "length")
        verdict = eval_app.judge(judge, q, state["answer"]) if ok else {"verdict": "failed", "reason": error}
        need = {f"{paper['arxiv_id']}#{e['anchor']}" for e in q.get("evidence", [])}
        return {
            "id": question_id, "type": q["type"], "cap": cap, "rep": rep, **verdict,
            "own": sum(c["arxiv_id"] == paper["arxiv_id"] for c in chunks),
            "evidence": None if q["type"] == "unanswerable" else any(c["chunk_id"].split("~")[0] in need for c in chunks),
            "sec": sum(c["sec"] for c in calls), "in": sum(c["prompt_tokens"] or 0 for c in calls),
            "out": sum(c["completion_tokens"] or 0 for c in calls), "cost": sum(c["cost_usd"] or 0 for c in calls),
            "claims": len(state["claims"]), "ver": sum(bool(c.get("verified")) for c in state["claims"]),
            "answer": state["answer"], "gold": q["answer"], "question": q["question"],
        }

    jobs = [(q, cap, rep, chunks) for q, caps in contexts.items() for cap, chunks in caps.items() for rep in (1, 2)]
    random.Random(0).shuffle(jobs)
    score = defaultdict(list)
    with path.open("x", encoding="utf-8") as f, ThreadPoolExecutor(workers) as pool:
        for row in pool.map(one, jobs):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            if row["type"] != "unanswerable":
                score[row["cap"], row["rep"]].append(row["verdict"] == "correct")
    for (cap, rep), values in sorted(score.items()):
        print(f"предел {cap}, прогон {rep}: верно {sum(values)} из {len(values)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prepare", action="store_true", help="скачать тексты и сверить хеши")
    ap.add_argument("--tag", default="", help="имя нового прогона")
    ap.add_argument("--limit", type=int, default=0, help="первые N вопросов")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    if not args.prepare and not args.tag:
        ap.error("укажите --prepare или --tag")
    path = OUT / f"cap_{args.tag}.jsonl"
    if args.tag and path.exists():
        sys.exit(f"{path.relative_to(ROOT)} уже есть. Укажите новую --tag.")
    contexts = json.loads(CONTEXTS.read_text(encoding="utf-8"))
    if args.limit:
        first = list(dict.fromkeys(item["id"] for item in contexts))[: args.limit]
        contexts = [item for item in contexts if item["id"] in first]
    ready = usable(contexts, load_texts(contexts, args.prepare))
    if args.tag and ready:
        OUT.mkdir(parents=True, exist_ok=True)
        run(ready, path, args.workers)


if __name__ == "__main__":
    main()
