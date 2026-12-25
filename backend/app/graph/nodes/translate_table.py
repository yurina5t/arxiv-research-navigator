from __future__ import annotations

import json
import logging
import time

from langchain_core.prompts import ChatPromptTemplate
from openai import (
    APIConnectionError,
    APITimeoutError,
    LengthFinishReasonError,
    RateLimitError,
)
from pydantic import BaseModel, Field, ValidationError

from ...utils.facts import translation_problem
from ...utils.llm import get_chat_model, llm_error_code, llm_is_configured
from ..state import GraphState, mark_degraded

logger = logging.getLogger(__name__)

TABLE_FIELDS = ("task", "method", "datasets", "metrics", "result")
LIST_FIELDS = ("datasets", "metrics")
# названия датасетов и метрик не переводим: показываем те, что прошли проверку
TRANSLATED_FIELDS = tuple(field for field in TABLE_FIELDS if field not in LIST_FIELDS)


class _RowTranslation(BaseModel):
    row_index: int = Field(description="Индекс строки таблицы, начиная с 0")
    task: str = ""
    method: str = ""
    result: str = ""


class _TableTranslation(BaseModel):
    rows: list[_RowTranslation] = Field(default_factory=list)


_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You are a translator for a scientific paper comparison table. "
            "Translate each cell value from English into Russian."
            "Rules:"
            "1. Keep dataset names, metric names, method names, model names, "
            "numbers, equations and abbreviations exactly as-is (e.g. F1, EM, QASPER, BERT)."
            "2. Translate natural language text (task, method descriptions, result) faithfully. "
            "Do not add, remove or improve any information."
            "3. Return a translation for every row index given; do not skip rows.",
        ),
        ("human", "Строки таблицы в JSON:\n{rows_json}"),
    ]
)


def _original_display(row: dict) -> dict[str, object]:
    return {field: row.get(field, [] if field in LIST_FIELDS else "") for field in TABLE_FIELDS}


def run(state: GraphState) -> GraphState:
    rows = state.get("table", [])
    for row in rows:
        row.setdefault("display", _original_display(row))
    filled = [index for index, row in enumerate(rows) if any(str(row.get(field) or "") for field in TRANSLATED_FIELDS)]
    if not filled:
        return state

    deadline = state.get("deadline_monotonic")
    if deadline is not None and time.monotonic() >= deadline:
        mark_degraded(
            state,
            "TRANSLATION_UNAVAILABLE",
            "Перевод таблицы пропущен по общему дедлайну; показаны оригинальные формулировки.",
        )
        return state

    if not llm_is_configured():
        mark_degraded(
            state,
            "LLM_UNAVAILABLE",
            "Перевод таблицы недоступен: LLM не настроен; показаны оригинальные формулировки.",
        )
        return state

    payload = [
        {"row_index": index, **{field: rows[index].get(field, "") for field in TRANSLATED_FIELDS}}
        for index in filled
    ]
    try:
        structured_llm = get_chat_model().with_structured_output(_TableTranslation)
        response: _TableTranslation = (_PROMPT | structured_llm).invoke(
            {"rows_json": json.dumps(payload, ensure_ascii=False, indent=2)}
        )
    except (
        LengthFinishReasonError,
        APITimeoutError,
        APIConnectionError,
        RateLimitError,
        ValidationError,
        TimeoutError,
    ) as error:
        logger.exception("LLM table translation failed")
        mark_degraded(
            state,
            llm_error_code(error),
            "Перевод таблицы не выполнен; показаны оригинальные формулировки.",
        )
        return state
    except Exception:
        logger.exception("Unexpected table translation failure")
        mark_degraded(
            state,
            "LLM_UNAVAILABLE",
            "Перевод таблицы не выполнен; показаны оригинальные формулировки.",
        )
        return state

    by_index = {item.row_index: item for item in response.rows}
    for index, row in enumerate(rows):
        translation = by_index.get(index)
        if translation is None:
            continue  
        # проверку цитат прошёл оригинал, поэтому перевод с другими фактами показывать нельзя
        display = _original_display(row)
        rejected = []
        for field in TRANSLATED_FIELDS:
            original = str(row.get(field, ""))
            translated = getattr(translation, field).strip()
            if not translated or not original:  # пустую ячейку перевод не заполняет
                continue
            problem = translation_problem(original, translated)
            if problem:
                rejected.append(f"{field} ({problem})")
            else:
                display[field] = translated
        row["display"] = display
        if rejected:
            state.setdefault("unverified_flags", []).append(
                f"Перевод строки для {row.get('arxiv_id', 'статьи')} показан не полностью, "
                f"оставлен оригинал: {', '.join(rejected)}"
            )
    return state
