from __future__ import annotations

import logging
import time

from langchain_core.prompts import ChatPromptTemplate
from openai import (
    APIConnectionError,
    APITimeoutError,
    LengthFinishReasonError,
    RateLimitError,
)
from pydantic import ValidationError

from ...schemas import TableRow
from ...services.paper_chunks import TABLE_PAPERS, table_chunks
from ...utils.llm import get_chat_model, llm_error_code, llm_is_configured
from ..state import GraphState, mark_degraded, set_progress

MAX_EXTRACTION_CALLS = TABLE_PAPERS
logger = logging.getLogger(__name__)

_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You extract a comparison-table row for one scientific paper from its fragments. "
            "Copy values verbatim from the fragments where possible; for task and method, "
            "minimally rephrase in English rather than paraphrasing loosely. "
            "Fill the five fields:\n"
            "- task: the research task or problem the paper addresses "
            "(e.g., QA, RAG, token classification).\n"
            "- method: the unique method or approach the authors use for this task — "
            "what exactly do they build or experiment with?\n"
            "- datasets: datasets and benchmarks the experiments are run on. \n"
            "For datasets INCLUDE:\n"
            "- Public benchmarks and datasets used by the authors for their own experiments.\n"
            "- Datasets introduced by the paper itself, IF the paper gives them a name "
            "(e.g. XL-DocBench, LEMMA-Bench, EvoEmo, ES-MemEval).\n"
            "- The authors' own data ONLY if it has a name in the paper. "
            "Unnamed proprietary data (our proprietary dataset, 100 anonymized reviews) is NOT a dataset -> treat as N/A.\n"
            "- Datasets used for a qualitative/manual side-evaluation of a component, if the paper names them (e.g. GDELT).\n"
            "DO NOT INCLUDE:\n"
            "- Datasets mentioned only in related work or used by baselines from other papers;\n"
            "- Training-only corpora that are not used for evaluation.\n"
            "- metrics: metrics used to evaluate the results.\n"
            "For metrics INCLUDE:"
            "- Named metrics the authors report for their method (Accuracy, F1, ROUGE-L, Recall@k, EM, ...)."
            "- Metrics with a unique name introduced in the paper (RPR, Information Efficiency, Grounding score, Coverage)."
            "- Latency / throughput / memory / energy / token consumption ONLY when"
            "efficiency is a main goal of the work. Otherwise EXCLUDE them as efficiency details."
            "- result: the main numeric or qualitative outcome — did the method succeed?\n\n"
            "LANGUAGE RULE (critical): all values MUST be in the language of the fragments (English). "
            "Do NOT translate anything into Russian or any other language.\n\n"
            "EVIDENCE RULE: use only data explicitly supported by the fragments. "
            "In citation_indices list the 1-based indices of every fragment that supports the values. "
            "Never invent values or indices. If a field is unknown output the literal string 'N/A', not an empty list."
        ),
        ("human", "Research question: {question}\n\nFragments:\n{context}"),
    ]
)


def _empty_row(paper: dict, status: str) -> dict:
    """Статья остаётся в таблице, даже если данные по ней получить не удалось."""
    return {
        "task": "", "method": "", "datasets": [], "metrics": [], "result": "", "citation_indices": [],
        "arxiv_id": str(paper.get("arxiv_id", "")), "title": paper.get("title", ""), "status": status,
    }


def run(state: GraphState) -> GraphState:
    set_progress(state, "Извлекаем таблицу")
    chunks = state.get("retrieved_chunks", [])
    if not chunks:  # модель здесь ни при чём: статей нет или у них нет текста
        papers = state.get("retrieved_papers", [])[:MAX_EXTRACTION_CALLS]
        state["table"] = [_empty_row(paper, "no_text") for paper in papers]
        if papers:
            mark_degraded(state, "SOURCE_PARTIAL", "Таблица не извлечена: у найденных статей нет доступного текста.")
        return state
    if not llm_is_configured():
        state["table"] = []
        mark_degraded(
            state,
            "LLM_UNAVAILABLE",
            "Таблица не извлечена: LLM не настроен.",
        )
        return state

    try:
        structured_llm = get_chat_model().with_structured_output(TableRow)
        chain = _PROMPT | structured_llm
    except Exception:
        logger.exception("LLM table extraction client initialization failed")
        state["table"] = []
        mark_degraded(
            state,
            "LLM_UNAVAILABLE",
            "Не удалось инициализировать извлечение таблицы; статьи сохранены.",
        )
        return state
    chunks_by_paper: dict[str, list[tuple[int, dict]]] = {}
    for index, chunk in enumerate(chunks, start=1):
        chunks_by_paper.setdefault(str(chunk.get("arxiv_id", "")), []).append(
            (index, chunk)
        )

    rows = []
    papers = state.get("retrieved_papers", [])[:MAX_EXTRACTION_CALLS]
    total = len(papers)
    for paper_index, paper in enumerate(papers, start=1):
        set_progress(
            state,
            f"Извлекаем таблицу (статья {paper_index} из {total})",
            {"article": paper_index, "total": total},
        )
        deadline = state.get("deadline_monotonic")
        if deadline is not None and time.monotonic() >= deadline:
            mark_degraded(
                state,
                "QUERY_TIMEOUT",
                "Извлечение таблицы остановлено по общему дедлайну; сохранён частичный результат.",
            )
            rows.extend(_empty_row(rest, "timeout") for rest in papers[paper_index - 1 :])
            break
        arxiv_id = str(paper.get("arxiv_id", ""))
        paper_chunks = table_chunks(chunks_by_paper.get(arxiv_id, []))
        if not paper_chunks:
            rows.append(_empty_row(paper, "no_text"))
            continue
        context = "\n\n".join(
            f"[{index}] {str(chunk.get('text', ''))[:3000]}\nURL: {chunk.get('url', '')}"
            for index, chunk in paper_chunks
        )
        try:
            logger.info("LLM attempt: table extraction for %s", arxiv_id)
            row: TableRow = chain.invoke(
                {"question": state["user_query"], "context": context}
            )
        except (
            LengthFinishReasonError,
            APITimeoutError,
            APIConnectionError,
            RateLimitError,
            ValidationError,
            TimeoutError,
        ) as error:
            code = llm_error_code(error)
            logger.exception("LLM table extraction failed for %s", arxiv_id)
            mark_degraded(
                state,
                code,
                f"Не удалось извлечь строку таблицы для {arxiv_id}; частичный результат сохранён.",
            )
            rows.append(_empty_row(paper, "failed"))
            continue
        except Exception as error:
            logger.exception("Unexpected table extraction failure for %s", arxiv_id)
            mark_degraded(
                state,
                llm_error_code(error),
                f"Не удалось обработать строку таблицы для {arxiv_id}; частичный результат сохранён.",
            )
            rows.append(_empty_row(paper, "failed"))
            continue
        rows.append(
            {
                **row.model_dump(),
                "arxiv_id": arxiv_id,
                "title": paper.get("title", ""),
                "status": "ok",
            }
        )
    state["table"] = rows
    return state
