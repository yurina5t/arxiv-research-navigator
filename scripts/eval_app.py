"""Проверка приложения целиком: 90 вопросов из разметки проходят через настоящий граф бэкенда.

Вопрос задаём так, как его задал бы пользователь про конкретную статью: «В статье «<название>»: <вопрос>».
Проверяем три вещи:
  1) нашёл ли поиск нужную статью;
  2) попал ли в контекст хотя бы один абзац, где по разметке лежит ответ;
  3) верен ли ответ по сравнению с эталоном (оценивает другая LLM, спорное проверяем глазами).

    python scripts/eval_app.py --tag app1                 # прогон и оценка
    python scripts/eval_app.py --summary app1             # таблица без LLM
    python scripts/eval_app.py --rejudge app_k20,ds_k20 --judge openai/gpt-5.4-mini  # один судья для всех

Нужен OPENROUTER_API_KEY в .env и поисковый индекс, совпадающий с chunks.jsonl (scripts/build_chunk_index.py).
Результаты — data/eval_results/bench/app_<tag>.jsonl.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from bench_query import OUT, answer, build_graph, extract, query_parse, run_query, settings  # noqa: E402
from backend.app.graph.nodes import retrieve, translate_table  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402

GOLD = ROOT / "data/gold/gold.jsonl"
JUDGE = (
    "Ты проверяешь ответ системы по эталону. Сравни только суть ответа на вопрос.\n"
    "correct — ответ содержит всё главное из эталона и не противоречит ему; лишние верные детали не мешают.\n"
    "partial — верна только часть, или не хватает важной части эталона.\n"
    "wrong — ответ противоречит эталону или отвечает про другое.\n"
    "refused — система прямо говорит, что в источниках нет ответа.\n"
    "Если по эталону ответа в статье нет, то correct — система говорит, что данных нет; wrong — выдумывает ответ.\n"
    'Верни только JSON: {"verdict": "...", "reason": "одно короткое предложение"}'
)


def make_model(name: str, key: str, max_tokens: int) -> ChatOpenAI:
    return ChatOpenAI(
        base_url="https://openrouter.ai/api/v1", api_key=key, model=name,
        temperature=None if name.startswith("openai/gpt-5") else 0,  # GPT-5 не принимает этот параметр
       
        max_completion_tokens=max_tokens,
        extra_body={"reasoning": {"enabled": False}, "provider": {"require_parameters": True}},
    )


def judge(model: ChatOpenAI, q: dict, text: str) -> dict:
    known = "" if "type" not in q else (
        "В статье ответа на этот вопрос НЕТ.\n\n" if q["type"] == "unanswerable"
        else "В статье ответ ЕСТЬ, поэтому сообщение «данных нет» — это refused, а не correct.\n\n")
    prompt = f"{known}Вопрос: {q['question']}\n\nЭталон: {q['answer']}\n\nОтвет системы: {text}"
    for _ in range(3):
        raw = str(model.invoke([("system", JUDGE), ("human", prompt)]).content)
        try:
            v = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
            if v.get("verdict") in ("correct", "partial", "wrong", "refused"):
                return {"verdict": v["verdict"], "reason": str(v.get("reason", ""))}
        except ValueError:
            pass
    return {"verdict": "judge_error", "reason": raw[:200]}


def summary(rows: list[dict]) -> None:
    kinds = {"extractive": "по тексту", "numeric": "с числом", "unanswerable": "без ответа"}
    print(f"\n{'вопросы':12}{'n':>4}{'статья найдена':>16}{'нужный абзац':>14}{'верно':>7}{'частично':>10}"
          f"{'неверно':>9}{'отказ':>7}{'сбой':>6}")
    for kind, name in [*kinds.items(), (None, "всего")]:
        g = [r for r in rows if kind in (None, r["type"])]
        v = Counter(r["verdict"] for r in g)
        ev = [r for r in g if r["evidence_found"] is not None]
        print(f"{name:12}{len(g):>4}{sum(r['paper_found'] for r in g):>16}"
              f"{f'{sum(r['evidence_found'] for r in ev)}/{len(ev)}':>14}{v['correct']:>7}{v['partial']:>10}{v['wrong']:>9}"
              f"{v['refused']:>7}{v['failed'] + v['judge_error']:>6}")
    ans = [r for r in rows if r["evidence_found"] is not None]
    for flag, name in ((True, "нужный абзац в контексте"), (False, "нужного абзаца нет")):
        g = [r for r in ans if r["evidence_found"] is flag]
        print(f"{name}: верно {sum(r['verdict'] == 'correct' for r in g)} из {len(g)}")
    print(f"цитат подтверждено {sum(r['claims_verified'] for r in rows)} из {sum(r['claims'] for r in rows)}")


def rejudge(tags: list[str], name: str, key: str) -> None:
    """Один судья на все прогоны: он не знает, чей ответ. Результат — отдельным файлом, исходные оценки не меняются."""
    path = OUT / f"judge_{name.split('/')[-1]}.json"
    if path.exists():
        sys.exit(f"{path.relative_to(ROOT)} уже есть. Переименуйте его, чтобы не потерять прежние оценки.")
    model = make_model(name, key, 1000)
    out = {}
    for tag in tags:
        rows = [json.loads(line) for line in (OUT / f"app_{tag}.jsonl").open(encoding="utf-8")]
        with ThreadPoolExecutor(8) as ex:
            got = list(ex.map(
                lambda r: {"verdict": "failed", "reason": "нет ответа"} if r["verdict"] == "failed"
                else judge(model, {"question": r["question"], "answer": r["gold"], "type": r["type"]}, r["answer"]), rows))
        out[tag] = {r["id"]: v for r, v in zip(rows, got)}
        print(f"\n=== {tag}: {rows[0]['model']}, судья {name}")
        summary([{**r, **v} for r, v in zip(rows, got)])
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"-> {path.relative_to(ROOT)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen/qwen3.6-35b-a3b")
    ap.add_argument("--judge", default="deepseek/deepseek-v4.1-flash")
    ap.add_argument("--tag", default="")
    ap.add_argument("--limit", type=int, default=0, help="первые N вопросов")
    ap.add_argument("--top-k", type=int, default=0, help="сколько фрагментов давать ответу; 0 — как в настройках бэкенда")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--source", choices=["corpus", "arxiv"], default="corpus", help="arxiv — поиск через интернет с фильтрами сайта")
    ap.add_argument("--summary", default="", metavar="TAG")
    ap.add_argument("--rejudge", default="", metavar="TAGS", help="оценить сохранённые ответы моделью --judge, через запятую")
    args = ap.parse_args()
    if args.summary:
        rows = [json.loads(line) for line in (OUT / f"app_{args.summary}.jsonl").open(encoding="utf-8")]
        print("Оценки судьи:")
        summary(rows)
        review = OUT / "app_review.json"
        fixes = json.loads(review.read_text(encoding="utf-8")).get(args.summary, {}) if review.exists() else {}
        if fixes:
            print(f"\nПосле просмотра глазами (изменено оценок: {len(fixes)}, причины — в {review.name}):")
            summary([{**r, "verdict": fixes[r["id"]][0]} if r["id"] in fixes else r for r in rows])
        return
    key = os.getenv("OPENROUTER_API_KEY", "")
    if args.rejudge and key:
        rejudge(args.rejudge.split(","), args.judge, key)
        return
    if not key or not args.tag:
        sys.exit("Нужны OPENROUTER_API_KEY в .env и --tag")
    path = OUT / f"app_{args.tag}.jsonl"
    if path.exists():
        sys.exit(f"{path.relative_to(ROOT)} уже есть. Укажите новую --tag.")

    model = make_model(args.model, key, settings.neuraldeep_max_completion_tokens)
    judge_model = make_model(args.judge, key, 1000)
    for node in (query_parse, answer, extract, translate_table):
        node.get_chat_model = lambda: model
        node.llm_is_configured = lambda: True
    if args.top_k:  # в настройках бэкенда максимум 12, поэтому подменяем только на время замера
        answer.settings = retrieve.settings = replace(settings, top_k_chunks=args.top_k)
    if args.source == "arxiv":
        live = retrieve.get_source("production")
        period, cats = {"from": "2025-11-01", "to": "2026-10-31"}, ["cs.CL", "cs.AI", "cs.IR", "cs.LG"]

        class Live:
            notes = property(lambda self: live.notes)

            def search_with_chunks(self, query, _period, _categories, max_papers, top_k, question=""):
                return live.search_with_chunks(query, period, cats, max_papers, top_k, question=question)

        retrieve.get_source = lambda mode: Live()
    graph = build_graph()
    run_query(graph, "retrieval augmented generation")  # индекс грузится один раз
    items = [(r, q) for r in map(json.loads, GOLD.open(encoding="utf-8")) for q in r["questions"]]
    items = items[: args.limit or None]

    def one(item) -> dict:
        rec, q = item
        res = run_query(graph, f"В статье «{rec['title']}»: {q['question']}",
                        "production" if args.source == "arxiv" else "test")
        need = {f"{rec['arxiv_id']}#{e['anchor']}" for e in q.get("evidence", [])}
        v = {"verdict": "failed", "reason": res["error"]}
        broken = [c for n in ("parse_query", "generate_answer") for c in res["nodes"].get(n, {}).get("calls", [])
                  if c.get("finish") in ("error", "length")]
        if broken:  # заглушка вместо ответа — сбой, а не отказ модели
            v = {"verdict": "failed", "reason": broken[0].get("error", "ответ обрезан")}
        elif res["answer"] and not res["error"]:
            v = judge(judge_model, q, res["answer"])
        return {
            "model": args.model, "judge": args.judge, "arxiv_id": rec["arxiv_id"], "id": q["id"], "type": q["type"],
            "question": q["question"], "gold": q["answer"], **v,
            "paper_found": rec["arxiv_id"] in res["papers"],
            "evidence_found": None if q["type"] == "unanswerable" or not need else any(c.split("~")[0] in need for c in res["chunk_ids"][: args.top_k or settings.top_k_chunks]),
            "evidence_ids": sorted(need), **res, "top_k": args.top_k or settings.top_k_chunks,
            "source": args.source,
        }

    rows = []
    OUT.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f, ThreadPoolExecutor(args.workers) as ex:
        for r in ex.map(one, items):
            rows.append(r)
            f.write(json.dumps({**r, "created": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")
            f.flush()
            print(f"  {r['id']} {r['type']} {r['verdict']} статья {r['paper_found']} абзац {r['evidence_found']} "
                  f"{r['sec']}s", flush=True)
    summary(rows)


if __name__ == "__main__":
    main()
