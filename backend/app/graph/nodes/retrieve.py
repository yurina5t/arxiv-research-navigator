from __future__ import annotations

from ...config import settings
from ...services.sources.factory import get_source
from ..state import GraphState, mark_degraded, set_progress


def run(state: GraphState) -> GraphState:
    set_progress(state, "Ищем статьи")
    source = get_source(state.get("mode", "test"))
    # перевод вопроса часто сокращает название статьи, поэтому поиску по arXiv нужен и исходный текст
    extra = {"question": state["user_query"]} if state.get("mode") == "production" else {}
    papers, chunks = source.search_with_chunks(
        state.get("search_query_en") or state["user_query"],
        state.get("period"),
        state.get("categories"),
        settings.max_papers,
        settings.top_k_chunks,
        **extra,
    )
    state["retrieved_papers"] = papers
    state["retrieved_chunks"] = chunks
    state["sources_searched"] = len(papers)
    notes = getattr(source, "notes", [])
    if notes:
        mark_degraded(state, "SOURCE_PARTIAL", "При получении источников возникли ограничения; проверьте предупреждения.")
        state["unverified_flags"] = list(dict.fromkeys(state["unverified_flags"] + notes))
    search_index = getattr(source, "search_index", None)
    problem = getattr(source, "dense_problem", "")  # поиск по arXiv: индекса нет, но модель эмбеддингов нужна
    if search_index is not None and not search_index.dense_available:
        problem = getattr(search_index, "dense_problem", "") or "Dense-индекс недоступен."
    if problem:
        mark_degraded(state, "DENSE_UNAVAILABLE", f"{problem} Поиск выполнен по BM25.")
    return state
