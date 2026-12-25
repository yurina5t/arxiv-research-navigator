"""Время и стоимость одного запроса пользователя: полный граф бэкенда, код бэкенда не меняется.

Запускаем граф как в POST /query (перевод вопроса → поиск → ответ → таблица → проверка цитат → перевод таблицы), но модель берём
из OpenRouter. Записываем время каждого узла и каждого вызова модели, токены и стоимость.

    python scripts/bench_query.py --tag q1 --models qwen/qwen3.6-35b-a3b,qwen/qwen4-35b-a3b --questions 2
    python scripts/bench_query.py --tag live1 --source live   # то же, но поиск по всему arXiv
    python scripts/bench_query.py --summary q1     # таблица по сохранённым замерам, без LLM

«+think» после имени модели включает размышления. Нужен OPENROUTER_API_KEY в .env.
Результаты — data/eval_results/bench/query_<tag>.jsonl.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langchain_core.callbacks import BaseCallbackHandler  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402

from backend.app.config import settings  # noqa: E402
from backend.app.graph.builder import build_graph  # noqa: E402
from backend.app.graph.nodes import answer, extract, query_parse, retrieve, translate_table  # noqa: E402

OUT = ROOT / "data/eval_results/bench"
QUESTIONS = [
    "Какие методы сжатия контекста используют в RAG и насколько они ускоряют ответ?",
    "Как оценивают долговременную память LLM-агентов?",
    "Какие подходы снижают галлюцинации при ответах по документам?",
    "Как защищают RAG-системы от утечки данных и атак?",
    "Чем графовый RAG лучше обычного векторного поиска?",
    "Какие бенчмарки используют для вызова инструментов LLM-агентами?",
    "Как применяют RAG в медицине и какие результаты получают?",
    "Как выбирают размер и границы фрагментов при индексации документов?",
]
TERMS = (  # проверяем идею: переводить не дословно, а терминами из статей; включается только с --terms
    "Turn the user's question into a search query for arXiv: 3-8 English keywords. Use the established terms that "
    "researchers write in abstracts instead of a literal translation, and add the research field if the question "
    "implies it (for example retrieval-augmented generation, LLM agents). Keep names and numbers. "
    "Return only the keywords, without explanation."
)
NODES = ("parse_query", "retrieve", "generate_answer", "extract_table", "verify_citations", "translate_table")


class Recorder(BaseCallbackHandler):
    """Собирает вызовы модели: время, токены, стоимость, причину остановки."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.started: dict = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, **kw):  # noqa: ANN001
        self.started[run_id] = time.perf_counter()

    def on_llm_end(self, response, *, run_id, **kw):  # noqa: ANN001
        usage = (response.llm_output or {}).get("token_usage") or {}
        meta = response.generations[0][0].message.response_metadata or {}
        self.calls.append({
            "sec": round(time.perf_counter() - self.started[run_id], 2),
            "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
            "cost_usd": usage.get("cost"), "finish": meta.get("finish_reason", ""),
        })

    def on_llm_error(self, error, *, run_id, **kw):  # noqa: ANN001
        done = getattr(error, "completion", None)  # при обрыве по лимиту длины токены есть в самой ошибке
        usage = done.usage.model_dump() if done is not None and done.usage else {}
        self.calls.append({
            "sec": round(time.perf_counter() - self.started[run_id], 2),
            "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
            "cost_usd": usage.get("cost"),
            "finish": "length" if "LengthFinishReason" in type(error).__name__ else "error",
            "error": repr(error)[:200],
        })


def run_query(graph, question: str, mode: str = "test") -> dict:
    """Один запрос. Время узлов — по моментам, когда граф отдаёт результат очередного узла."""
    rec = Recorder()
    state = {
        "user_query": question, "mode": mode, "period": None, "categories": None, "search_query_en": "",
        "retrieved_papers": [], "retrieved_chunks": [], "sources_searched": 0, "answer": "", "review": "",
        "claims": [], "table": [], "citations": [], "unverified_flags": [],
    }
    nodes: dict[str, dict] = {}
    error = ""
    start = last = time.perf_counter()
    seen = 0
    try:
        for update in graph.stream(state, config={"callbacks": [rec]}, stream_mode="updates"):
            now = time.perf_counter()
            for name, part in update.items():
                nodes[name] = {"sec": round(now - last, 2), "calls": rec.calls[seen:]}
                state.update(part or {})
            seen, last = len(rec.calls), now
    except Exception as e:  # noqa: BLE001
        error = repr(e)[:250]
    return {
        "sec": round(time.perf_counter() - start, 2), "nodes": nodes, "calls": rec.calls, "error": error,
        "search_query_en": state["search_query_en"],
        "papers": [p["arxiv_id"] for p in state["retrieved_papers"]],
        "chunk_ids": [c["chunk_id"] for c in state["retrieved_chunks"]], "table": state["table"],
        "chunks": len(state["retrieved_chunks"]), "rows": len(state["table"]),
        "claims": len(state["claims"]), "claims_verified": sum(bool(c.get("verified")) for c in state["claims"]),
        "answer_chars": len(state["answer"]), "flags": state["unverified_flags"], "answer": state["answer"],
        "max_tokens": settings.neuraldeep_max_completion_tokens, "top_k": settings.top_k_chunks,
    }


def parallel_time(r: dict, slots: int = 3) -> float:
    """Расчёт, не замер: ответ и строки таблицы идут одновременно, не больше slots вызовов сразу (лимит NeuralDeep)."""
    n = r["nodes"]
    jobs = [c["sec"] for name in ("generate_answer", "extract_table") for c in n.get(name, {}).get("calls", [])]
    lanes = [0.0] * slots
    for sec in jobs:
        lanes[lanes.index(min(lanes))] += sec
    return sum(n.get(x, {}).get("sec", 0) for x in ("parse_query", "retrieve", "verify_citations", "translate_table")) + max(lanes)


def summary(rows: list[dict]) -> None:
    med = lambda v: statistics.median(v) if v else float("nan")  # noqa: E731
    print(f"\nОдин запрос пользователя, медианы (с)\n{'модель':30}{'n':>3}{'всего':>7}{'макс':>7}{'перевод':>8}{'поиск':>7}"
          f"{'ответ':>7}{'таблица':>8}{'вызовов':>8}{'паралл.*':>9}{'вход':>7}{'выход':>7}{'$/запрос':>10}{'$/1000':>8}"
          f"{'обрез.':>7}{'сбои':>5}")
    for model in dict.fromkeys(r["model"] for r in rows):
        g = [r for r in rows if r["model"] == model]
        ok = [r for r in g if not r["error"]]
        node = lambda name: med([r["nodes"][name]["sec"] for r in ok if name in r["nodes"]])  # noqa: E731
        tok = lambda key: med([sum(c[key] or 0 for c in r["calls"]) for r in ok])  # noqa: E731
        cost = statistics.mean([sum(c["cost_usd"] or 0 for c in r["calls"]) for r in ok]) if ok else float("nan")
        print(f"{model[:29]:30}{len(g):>3}{med([r['sec'] for r in ok]):>7.1f}{max(r['sec'] for r in g):>7.1f}"
              f"{node('parse_query'):>8.1f}{node('retrieve'):>7.1f}{node('generate_answer'):>7.1f}"
              f"{node('extract_table'):>8.1f}{med([len(r['calls']) for r in ok]):>8.0f}"
              f"{med([parallel_time(r) for r in ok]):>9.1f}{tok('prompt_tokens'):>7.0f}{tok('completion_tokens'):>7.0f}"
              f"{cost:>10.5f}{cost * 1000:>8.2f}{sum(c['finish'] == 'length' for r in g for c in r['calls']):>7}"
              f"{len(g) - len(ok) + sum(c['finish'] == 'error' for r in ok for c in r['calls']):>5}")
        v, t = sum(r["claims_verified"] for r in ok), sum(r["claims"] for r in ok)
        missing = sum(c["cost_usd"] is None for r in g for c in r["calls"])
        print(f"{'':30}цитат подтверждено {v}/{t}; строк таблицы {sum(r['rows'] for r in ok)}; вызовов без цены: {missing}")
        for r in g:
            if r["error"]:
                print(f"{'':30}сбой: {r['error'][:150]}")
    print("* расчёт: ответ и строки таблицы одновременно, до 3 вызовов сразу. Стоимость — средняя, остальное — медианы.")
    print(f"Потрачено: ${sum(c['cost_usd'] or 0 for r in rows for c in r['calls']):.4f}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="qwen/qwen3.6-35b-a3b")
    ap.add_argument("--questions", type=int, default=len(QUESTIONS))
    ap.add_argument("--source", choices=["corpus", "live"], default="corpus", help="live — поиск по всему arXiv")
    ap.add_argument("--terms", action="store_true", help="переводить вопрос терминами, а не дословно")
    ap.add_argument("--tag", default="")
    ap.add_argument("--summary", default="", metavar="TAG")
    args = ap.parse_args()
    if args.summary:
        summary([json.loads(line) for line in (OUT / f"query_{args.summary}.jsonl").open(encoding="utf-8")])
        return
    key = os.getenv("OPENROUTER_API_KEY", "")
    if not key or not args.tag:
        sys.exit("Нужны OPENROUTER_API_KEY в .env и --tag")
    path = OUT / f"query_{args.tag}.jsonl"
    if path.exists():
        sys.exit(f"{path.relative_to(ROOT)} уже есть. Укажите новую --tag.")
    OUT.mkdir(parents=True, exist_ok=True)

    graph = build_graph()
    from backend.app.services.sources.factory import get_source

    t = time.perf_counter()
    if args.terms:
        from langchain_core.prompts import ChatPromptTemplate

        query_parse._PROMPT = ChatPromptTemplate.from_messages([("system", TERMS), ("human", "{question}")])
    live = None
    if args.source == "live":  # подменяем источник только на время замера
        sys.path.insert(0, str(ROOT / "src"))
        from navigator.live import LiveArxivSource

        live = LiveArxivSource()
        live._similarity("warm up", ["warm up"])  # модель эмбеддингов грузится один раз
        retrieve.get_source = lambda mode: live
    else:
        get_source("test").search_with_chunks("warm up", None, None, 20, 8)  # индекс грузится один раз при старте сервиса
    print(f"Загрузка индекса (один раз при старте): {time.perf_counter() - t:.1f} с")
    rows = []
    with path.open("x", encoding="utf-8") as f:
        for spec in [m.strip() for m in args.models.split(",") if m.strip()]:
            model = ChatOpenAI(  # те же параметры, что в backend/app/utils/llm.py, другой провайдер
                base_url="https://openrouter.ai/api/v1", api_key=key, model=spec.removesuffix("+think"),
                temperature=0, max_completion_tokens=settings.neuraldeep_max_completion_tokens,
                extra_body={"reasoning": {"enabled": spec.endswith("+think")}, "provider": {"require_parameters": True}},
            )
            for node in (query_parse, answer, extract, translate_table):
                node.get_chat_model = lambda model=model: model
                node.llm_is_configured = lambda: True
            for q in QUESTIONS[: args.questions]:
                r = {"model": spec, "question": q, "source": args.source, "terms": args.terms,
                     "created": time.strftime("%Y-%m-%d %H:%M:%S"), **run_query(graph, q)}
                r["notes"] = live.notes if live else []
                rows.append(r)
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                f.flush()
                print(f"  {spec} {r['sec']}s вызовов {len(r['calls'])} {r['error'][:100]}", flush=True)
    summary(rows)
    print(f"-> {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
