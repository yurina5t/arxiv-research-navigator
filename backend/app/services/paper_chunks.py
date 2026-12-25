"""Второй этап поиска: фрагменты внутри каждой найденной статьи.

Общий поиск отдаёт top_k фрагментов на все статьи сразу, поэтому одной статье достаётся 1–2, и таблица
сравнения остаётся пустой. Здесь для каждой статьи добираем фрагменты про датасеты и метрики —
тем же отбором, что в scripts/eval_extraction.py: аннотация и лучшие по BM25.
"""

from __future__ import annotations

from typing import Any

from rank_bm25 import BM25Okapi

from .search import tokenize

TABLE_PAPERS = 5  # столько статей попадает в таблицу сравнения
TABLE_CHUNKS = 8  # столько фрагментов одной статьи получает модель
TABLE_QUERY = (
    "dataset datasets benchmark benchmarks evaluate evaluation metric metrics "
    "experiments results accuracy F1 table"
)


def select_within_paper(
    chunks: list[dict[str, Any]], limit: int = TABLE_CHUNKS
) -> list[dict[str, Any]]:
    """Аннотация и лучшие фрагменты одной статьи в порядке убывания BM25."""
    chunks = [chunk for chunk in chunks if chunk.get("text")]
    abstract = [chunk for chunk in chunks if chunk.get("type") == "abstract"][:1]
    rest = [chunk for chunk in chunks if chunk.get("type") != "abstract"]
    tokenized = [tokenize(str(chunk["text"])) for chunk in rest]
    if not any(tokenized):
        return abstract[:limit]
    scores = BM25Okapi(tokenized).get_scores(tokenize(TABLE_QUERY))
    order = sorted(range(len(rest)), key=lambda index: scores[index], reverse=True)
    return (abstract + [rest[index] for index in order])[:limit]


def add_table_chunks(
    papers: list[dict[str, Any]],
    found: list[dict[str, Any]],
    corpus: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Найденные фрагменты в том же порядке, затем недостающие фрагменты для таблицы.

    Ответ строится по первым top_k фрагментам, поэтому добор идёт в конец. Отобранное для таблицы помечаем
    for_table: найденных фрагментов статьи может быть много, но про датасеты и метрики среди них — не все.
    """
    by_paper: dict[str, list[dict[str, Any]]] = {
        str(paper["arxiv_id"]): [] for paper in papers[:TABLE_PAPERS]
    }
    for chunk in corpus:
        paper_id = str(chunk.get("arxiv_id", ""))
        if paper_id in by_paper:
            by_paper[paper_id].append(chunk)

    selected = [
        chunk for chunks in by_paper.values() for chunk in select_within_paper(chunks)
    ]
    selected_ids = {chunk.get("chunk_id") for chunk in selected}
    found_ids = {chunk.get("chunk_id") for chunk in found}
    result = [
        {**chunk, "for_table": True} if chunk.get("chunk_id") in selected_ids else chunk
        for chunk in found
    ]
    result.extend(
        {**chunk, "for_table": True}
        for chunk in selected
        if chunk.get("chunk_id") not in found_ids
    )
    return result


def table_chunks(
    indexed: list[tuple[int, dict[str, Any]]],
) -> list[tuple[int, dict[str, Any]]]:
    """Фрагменты статьи для таблицы; если источник их не помечает — первые найденные."""
    marked = [item for item in indexed if item[1].get("for_table")]
    return (marked or indexed)[:TABLE_CHUNKS]
