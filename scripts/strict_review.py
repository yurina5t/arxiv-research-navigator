"""Строгая оценка сохранённых ответов: одно правило для всех прогонов, без LLM.

Правило: ответ верен, если в нём есть всё, о чём спрашивали: полное название модели, числа для вопроса о результатах,
ключевой признак из эталона. Верный по смыслу, но неполный ответ — partial. Лишние детали эталона не требуются.
Требования ниже составлены после чтения ответов, засчитанных как correct (25.12.2026, Claude, человек не проверял).

    python scripts/strict_review.py            # пересчёт таблиц README и отчётов, хватает файлов репозитория
    python scripts/strict_review.py --export   # заново собрать runs_scores.json из полных ответов (bench/, в Git их нет)

В data/eval_results/runs_scores.json для каждого вопроса лежат оценка и счётчики. Сам ответ сохранён только для вопросов
из RULES: по нему применяется строгое правило.
"""
import json
import random
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "data/eval_results"
RULES = {  # вопрос: (что обязано быть в ответе, чего быть не должно, причина)
    "2608.25531-q1": (r"Qwen3-4B-Instruct", None, "модель названа не полностью: Qwen3-4B вместо Qwen3-4B-Instruct"),
    "2601.19060-q3": (r"78[.,]9|7[.,]3", None, "вопрос о результатах, а чисел нет"),
    "2511.07378-q1": (r"LEGO", None, "не названа задача LEGO"),
    "2511.09980-q1": (r"разност", None, "не сказано про первую и вторую разности энтропии"),
    "2604.07960-q2": (r"(?i)curricul|учебн|куррик", r"SCoT", "подмешан метод другой статьи (SFT со SCoT)"),
}
APP = ("app1", "app_k20", "final1", "final2", "net1", "net2", "g1", "g2", "gnet", "gds1", "gds2", "ggem1", "ggem2")


SCORES = OUT / "runs_scores.json"
FIELDS = ("task", "method", "datasets", "metrics", "result")


def strict(qid: str, verdict: str, answer: str) -> tuple[str, str]:
    need, avoid, why = RULES.get(qid, (None, None, ""))
    if verdict == "correct" and need and (not re.search(need, answer) or (avoid and re.search(avoid, answer))):
        return "partial", why
    return verdict, ""


def filled(value) -> bool:  # noqa: ANN001
    """N/A — пустая ячейка."""
    values = value if isinstance(value, list) else [value]
    return any(str(v).strip().rstrip(".").casefold() not in ("", "n/a", "n.a", "na") for v in values)


def export() -> None:
    review = json.loads((OUT / "bench/app_review.json").read_text(encoding="utf-8"))
    runs: dict[str, dict[str, dict]] = {}
    for tag in APP:
        runs[tag] = {}
        for r in map(json.loads, (OUT / f"bench/app_{tag}.jsonl").open(encoding="utf-8")):
            cells = [bool(row["field_verification"][f]) for row in r["table"] for f in FIELDS if filled(row[f])]
            runs[tag][r["id"]] = {
                "type": r["type"], "verdict": review.get(tag, {}).get(r["id"], [r["verdict"]])[0],
                "paper": r["paper_found"], "evidence": r["evidence_found"], "sec": r["sec"], "rows": len(r["table"]),
                "filled": [sum(filled(row[f]) for row in r["table"]) for f in FIELDS],
                "cells": [sum(cells), len(cells)], "claims": [r["claims_verified"], r["claims"]],
                "usd": round(sum(c["cost_usd"] or 0 for n in r["nodes"].values() for c in n["calls"]), 5),
                **({"answer": r["answer"]} if r["id"] in RULES else {}),
            }
    for r in map(json.loads, (OUT / "bench/cap_test.jsonl").open(encoding="utf-8")):
        runs.setdefault(f"cap{r['cap']}_{r['rep']}", {})[r["id"]] = {
            "type": r["type"], "verdict": r["verdict"], **({"answer": r["answer"]} if r["id"] in RULES else {})}
    lines = [f'"{tag}": {{\n' + ",\n".join(f'"{q}": {json.dumps(v, ensure_ascii=False)}' for q, v in rows.items()) + "\n}"
             for tag, rows in runs.items()]
    SCORES.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")


def interval(values: dict[str, float]) -> tuple[int, int, int]:
    papers = defaultdict(list)
    for qid, value in values.items():
        papers[qid.rsplit("-", 1)[0]].append(value)
    keys, rng = list(papers), random.Random(1)
    boot = sorted(st.mean(x for k in rng.choices(keys, k=len(keys)) for x in papers[k]) for _ in range(5000))
    return tuple(round(100 * x) for x in (st.mean(values.values()), boot[125], boot[4874]))


def share(runs: list[dict[str, dict]], part) -> tuple[int, int, int]:  # noqa: ANN001
    """Доля по всем строкам, ячейкам или утверждениям прогонов; интервал — бутстрап по статьям."""
    papers: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for rows in runs:
        for qid, row in rows.items():
            good, total = part(row)
            papers[qid.rsplit("-", 1)[0]][0] += good
            papers[qid.rsplit("-", 1)[0]][1] += total
    ratio = lambda keys: sum(papers[k][0] for k in keys) / max(1, sum(papers[k][1] for k in keys))  # noqa: E731
    keys, rng = list(papers), random.Random(1)
    boot = sorted(ratio(rng.choices(keys, k=len(keys))) for _ in range(3000))
    return tuple(round(100 * x) for x in (ratio(keys), boot[75], boot[2924]))


def main() -> None:
    if "--export" in sys.argv:
        export()
    runs = json.loads(SCORES.read_text(encoding="utf-8"))
    ok, saved = {}, {}
    for tag, rows in sorted(runs.items()):
        new = {qid: strict(qid, r["verdict"], r.get("answer", "")) for qid, r in rows.items()}
        keep = [q for q in rows if not (tag.startswith("cap") and rows[q]["type"] == "unanswerable")]
        ok[tag] = {q: float(new[q][0] == "correct") for q in keep}
        saved[tag] = {"questions": len(keep), "correct_before": sum(rows[q]["verdict"] == "correct" for q in keep),
                      "correct_strict": int(sum(ok[tag].values())), "changed": {q: why for q, (_, why) in new.items() if why}}
        print(f"{tag:8} {saved[tag]['correct_before']:>3} -> {saved[tag]['correct_strict']:>3} из {len(keep)}  {list(saved[tag]['changed'])}")
    (OUT / "strict_review.json").write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    mean = lambda *tags: {q: st.mean(ok[t][q] for t in tags) for q in ok[tags[0]]}  # noqa: E731
    pairs = {"корпус": (mean("app1"), mean("g1", "g2")), "arXiv": (mean("net1"), mean("gnet")),
             "предел 4 -> 12": (mean("cap4_1", "cap4_2"), mean("cap12_1", "cap12_2")),
             "предел 8 -> 12": (mean("cap8_1", "cap8_2"), mean("cap12_1", "cap12_2")),
             "Qwen -> DeepSeek": (mean("g1", "g2"), mean("gds1", "gds2")),
             "Qwen -> Gemini": (mean("g1", "g2"), mean("ggem1", "ggem2"))}
    print("\nВерных ответов, %: среднее и 95% интервал")
    for name, (a, b) in pairs.items():
        print(f"{name}: было", interval(a), "стало", interval(b), "разница", interval({q: b[q] - a[q] for q in a}))
    print("\nПрочие показатели, %")
    parts = {"нужный абзац": lambda r: (int(bool(r["evidence"])), int(r["evidence"] is not None)),
             **{f"указано поле {f}": (lambda k: lambda r: (r["filled"][k], r["rows"]))(k) for k, f in enumerate(FIELDS)},
             "ячеек найдено в источнике": lambda r: r["cells"], "утверждений с дословной цитатой": lambda r: r["claims"]}
    groups = {"было": ["app1"], "Qwen": ["g1", "g2"], "DeepSeek": ["gds1", "gds2"], "Gemini": ["ggem1", "ggem2"], "arXiv": ["gnet"]}
    for name, part in parts.items():
        print(f"{name}:", "; ".join(f"{g} {share([runs[t] for t in tags], part)}" for g, tags in groups.items()))
    print("медиана, с:", "; ".join(f"{g} {st.median(r['sec'] for t in tags for r in runs[t].values()):.1f}" for g, tags in groups.items()))


if __name__ == "__main__":
    main()
