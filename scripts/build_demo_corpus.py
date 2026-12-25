"""Собирает демо-корпус data/demo/ из полного корпуса: только статьи с лицензией CC BY 4.0 или CC0.

Полный корпус (data/processed/chunks.jsonl) в Git не кладём: у части статей лицензия arXiv
не разрешает распространять текст. Демо-корпус можно выкладывать, поэтому с ним проект
запускается сразу после клонирования:

    ARXIV_DATA_DIR=data/demo uvicorn backend.app.main:app

Список статей — data/demo/papers.txt (по одному arxiv_id в строке). Скрипт:
  1. проверяет лицензию каждой статьи по data/processed/fulltext_log.jsonl;
  2. копирует метаданные и фрагменты этих статей без изменений;
  3. пишет data/demo/LICENSES.md — авторы, ссылка и лицензия каждой статьи (CC BY требует указать авторство).

Индекс FAISS для демо строится отдельно:

    ARXIV_DATA_DIR=data/demo python scripts/build_chunk_index.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data/processed"
DEMO = ROOT / "data/demo"
OPEN_LICENSES = {
    "http://creativecommons.org/licenses/by/4.0/": "CC BY 4.0",
    "http://creativecommons.org/publicdomain/zero/1.0/": "CC0 1.0",
}


def main() -> None:
    ids = [line.strip() for line in (DEMO / "papers.txt").read_text(encoding="utf-8").splitlines()
           if line.strip() and not line.startswith("#")]
    log = {}
    for line in (SOURCE / "fulltext_log.jsonl").open(encoding="utf-8"):
        record = json.loads(line)
        log[record["arxiv_id"]] = record
    closed = [i for i in ids if log.get(i, {}).get("license") not in OPEN_LICENSES]
    if closed:
        sys.exit(f"Лицензия не CC BY / CC0 или неизвестна: {', '.join(closed)}")

    papers = pd.read_parquet(SOURCE / "papers.parquet")
    papers = papers[papers["arxiv_id"].isin(ids)].copy()
    missing = sorted(set(ids) - set(papers["arxiv_id"]))
    if missing:
        sys.exit(f"Нет метаданных: {', '.join(missing)}")
    papers["open_license"] = True  # бэкенд показывает такие статьи как открытые
    papers["license"] = papers["arxiv_id"].map(lambda i: log[i]["license"])
    order = {paper_id: index for index, paper_id in enumerate(ids)}
    papers = papers.sort_values("arxiv_id", key=lambda column: column.map(order))

    out = DEMO / "processed"
    out.mkdir(parents=True, exist_ok=True)
    papers.to_parquet(out / "papers.parquet", index=False)

    wanted = set(ids)
    count = {paper_id: 0 for paper_id in ids}
    with (SOURCE / "chunks.jsonl").open(encoding="utf-8") as source, \
            (out / "chunks.jsonl").open("w", encoding="utf-8") as target:
        for line in source:
            chunk = json.loads(line)
            if chunk.get("arxiv_id") in wanted:
                target.write(line if line.endswith("\n") else line + "\n")
                count[chunk["arxiv_id"]] += 1
    empty = [i for i, n in count.items() if n == 0]
    if empty:
        sys.exit(f"Нет фрагментов полного текста: {', '.join(empty)}")

    rows = []
    for paper in papers.to_dict(orient="records"):
        authors = list(paper["authors"]) if paper["authors"] is not None else []
        names = ", ".join(authors[:3]) + (" и др." if len(authors) > 3 else "")
        rows.append(
            f"| [{paper['arxiv_id']}]({paper['abs_url']}) | {paper['title'].replace('|', '/')} | {names} "
            f"| [{OPEN_LICENSES[paper['license']]}]({paper['license']}) |"
        )
    (DEMO / "LICENSES.md").write_text(
        "# Статьи демо-корпуса и их лицензии\n\n"
        "Демо-корпус содержит фрагменты текста статей arXiv без изменений, только статьи под лицензией "
        "CC BY 4.0 или CC0 1.0. Авторские права принадлежат авторам статей. Список собран скриптом "
        "`scripts/build_demo_corpus.py`.\n\n"
        "| arXiv | Название | Авторы | Лицензия |\n|---|---|---|---|\n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )
    print(f"Статей: {len(papers)}, фрагментов: {sum(count.values())} -> {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
