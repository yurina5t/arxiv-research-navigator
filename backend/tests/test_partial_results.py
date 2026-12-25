"""Частичный результат: пустое, неудачное и неподтверждённое не смешиваются, виноватым не назван тот, кто ни при чём."""
import unittest
from unittest.mock import patch

from langchain_core.runnables import RunnableLambda

import app.services.sources.test as corpus
from app.graph.nodes import extract, retrieve, translate_table, verify_citations
from app.schemas import QueryTableRow, TableRow
from app.utils.request_log import QueryLog

PAPERS = [{"arxiv_id": "1", "title": "A"}, {"arxiv_id": "2", "title": "B"}]
CHUNKS = [{"arxiv_id": p, "chunk_id": f"{p}#1", "text": "We evaluate on SQuAD.", "url": "u"} for p in ("1", "2")]


def state(**extra):
    return {"user_query": "q", "retrieved_papers": PAPERS, "retrieved_chunks": CHUNKS, "unverified_flags": [],
            "claims": [], "citations": [], **extra}


class Model:
    """Отвечает по очереди: строкой или ошибкой."""

    def __init__(self, *answers):
        self.answers = iter(answers)

    def with_structured_output(self, _schema):
        def reply(_):
            answer = next(self.answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return RunnableLambda(reply)


def run_table(current, *answers):
    with patch.object(extract, "llm_is_configured", return_value=True), \
            patch.object(extract, "get_chat_model", return_value=Model(*answers)):
        return verify_citations.run(extract.run(current))


ROW = TableRow(task="N/A", method="n/a", datasets=["SQuAD", "N/A"], metrics=["N/A"], result="N/A.", citation_indices=[1])


class TableTests(unittest.TestCase):
    def test_row_is_not_confirmed_by_another_paper(self):
        # фрагменты 1 и 2 содержат SQuAD, но принадлежат разным статьям; номера 0 и 99 не существуют
        def row(indices):
            return TableRow(method="N/A", datasets=["SQuAD"], citation_indices=indices)

        first, second = run_table(state(), row([2]), row([1, 0, 99, 2]))["table"]
        self.assertFalse(first["field_verification"]["datasets"])
        self.assertEqual((first["citation_indices"], first["citations"]), ([], []))
        self.assertTrue(second["field_verification"]["datasets"])
        self.assertEqual((second["citation_indices"], second["field_citation_indices"]["datasets"]), ([2], [2]))

    def test_na_string_does_not_lose_the_row(self):
        row = TableRow.model_validate({"method": "M", "datasets": "N/A", "metrics": None})
        self.assertEqual((row.datasets, row.metrics), (["N/A"], []))
        self.assertEqual(TableRow.model_json_schema()["properties"]["datasets"]["type"], "array")

    def test_not_available_is_not_an_unverified_fact(self):
        row = run_table(state(retrieved_papers=PAPERS[:1]), ROW)["table"][0]
        self.assertEqual((row["task"], row["datasets"], row["metrics"]), ("N/A", ["SQuAD", "N/A"], ["N/A"]))  # текст модели не меняем
        self.assertEqual(row["unverified_fields"], [])
        with self.assertLogs("app.utils.request_log", "INFO") as logs:
            QueryLog("test").finish({"table": [row]})
        self.assertIn("cells=1/1", logs.output[0])  # только SQuAD, N/A подтверждённым не считается
        self.assertTrue(row["verified"])

    def test_failed_paper_stays_in_the_table(self):
        result = run_table(state(), ValueError("bad json"), ROW)
        self.assertEqual([(r["arxiv_id"], r["title"], r["status"]) for r in result["table"]], [("1", "A", "failed"), ("2", "B", "ok")])
        self.assertIsNone(result["table"][0]["verified"])
        self.assertTrue(result["degraded"])
        for row in result["table"]:
            QueryTableRow(**row)

    def test_deadline_and_missing_text_have_their_own_status(self):
        late = run_table(state(deadline_monotonic=0.0))
        self.assertEqual([r["status"] for r in late["table"]], ["timeout", "timeout"])
        partial = run_table(state(retrieved_chunks=CHUNKS[:1]), ROW)
        self.assertEqual([r["status"] for r in partial["table"]], ["ok", "no_text"])

    def test_nothing_found_does_not_blame_the_model(self):
        empty = run_table(state(retrieved_papers=[], retrieved_chunks=[]))
        self.assertEqual((empty["table"], empty.get("error_code"), empty["unverified_flags"]), ([], None, []))
        no_text = run_table(state(retrieved_chunks=[]))
        self.assertEqual(no_text["error_code"], "SOURCE_PARTIAL")
        self.assertEqual([r["status"] for r in no_text["table"]], ["no_text", "no_text"])

    def test_translation_does_not_fill_empty_cells(self):
        reply = type("Rows", (), {"rows": [type("R", (), {"row_index": 1, "task": "Ответы", "method": "Метод", "result": "Н/Д"})()]})()
        table = [{"arxiv_id": "1", "task": "", "method": "", "result": ""}, {"arxiv_id": "2", "task": "Answers", "method": "Method", "result": ""}]
        with patch.object(translate_table, "llm_is_configured", return_value=True), \
                patch.object(translate_table, "get_chat_model", return_value=Model(reply)):
            shown = translate_table.run(state(table=table))["table"]
        self.assertEqual(shown[1]["display"]["task"], "Ответы")
        self.assertEqual((shown[0]["display"]["task"], shown[1]["display"]["result"]), ("", ""))


class SearchTests(unittest.TestCase):
    def flags(self, index_error=None, model_error=None):
        corpus._load_search.cache_clear()
        self.addCleanup(corpus._load_search.cache_clear)
        with (
            patch.object(corpus, "load_chunks", return_value=CHUNKS), patch.object(corpus, "load_papers", return_value=PAPERS),
            patch.object(corpus, "load_faiss_index", side_effect=index_error, return_value=object()),
            patch.object(corpus, "TextEmbedding", side_effect=model_error),
            patch.object(retrieve, "get_source", lambda mode: corpus.TestSource("p", "c")),
        ):
            result = retrieve.run({"user_query": "SQuAD", "unverified_flags": []})
        self.assertEqual(len(result["retrieved_papers"]), 2)
        self.assertEqual(result["error_code"], "DENSE_UNAVAILABLE")
        return " ".join(result["unverified_flags"])

    def test_search_works_without_embeddings_and_names_the_real_reason(self):
        for error in (ValueError("Could not load model"), OSError("no network")):
            self.assertIn("модель эмбеддингов", self.flags(model_error=error))
        self.assertIn("не найден", self.flags(index_error=FileNotFoundError("faiss")))
        self.assertIn("не соответствует корпусу", self.flags(index_error=ValueError("mismatch")))


if __name__ == "__main__":
    unittest.main()
