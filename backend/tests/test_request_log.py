"""Итоговая строка лога: время шагов и результат есть, текста вопроса нет."""
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

import app.main as main
from app.graph.nodes import answer, extract, query_parse
from app.services.sources import factory
from app.services.sources.production import ProductionSource

STEPS = ("parse_query", "retrieve", "generate_answer", "extract_table", "verify_citations", "translate_table")
SECRET = "секретный вопрос"


class RequestLogTests(unittest.TestCase):
    def ask(self, path, source):
        with (
            patch.object(factory, "_live_source", return_value=source),
            patch.object(query_parse, "llm_is_configured", return_value=False),
            patch.object(answer, "llm_is_configured", return_value=False),
            patch.object(extract, "llm_is_configured", return_value=False),
            self.assertLogs("app.utils.request_log", "INFO") as logs,
        ):
            TestClient(main.app).post(path, json={"question": SECRET, "mode": "production"})
        lines = [line for line in logs.output if "query id=" in line]
        self.assertEqual(len(lines), 1)
        self.assertNotIn(SECRET, "\n".join(logs.output))
        return lines[0]

    def test_every_step_is_timed_and_one_line_per_request(self):
        for path in ("/query", "/query/stream"):
            line = self.ask(path, ProductionSource(stub_count=2))
            for step in STEPS:
                self.assertRegex(line, rf" {step}=[\d.]+s")
            self.assertIn("mode=production status=degraded code=LLM_UNAVAILABLE", line)
            self.assertIn("papers=2", line)

    def test_failure_is_logged_with_the_step_that_failed(self):
        class Broken:
            def search_with_chunks(self, *args, **_):
                raise requests.ConnectionError("down")

        for path in ("/query", "/query/stream"):
            line = self.ask(path, Broken())
            self.assertIn("status=error:ConnectionError", line)
            self.assertRegex(line, r" retrieve=[\d.]+s papers=0")

    def test_log_failure_does_not_break_the_answer(self):
        with patch.object(main.QueryLog, "_write", side_effect=RuntimeError("log")):
            for path in ("/query", "/query/stream"):
                with patch.object(main, "graph", SimpleNamespace(stream=lambda state, stream_mode: iter([{**state, "answer": "готово"}]))):
                    response = TestClient(main.app).post(path, json={"question": SECRET})
                self.assertEqual(response.status_code, 200)
                self.assertIn("готово", response.text)

    def test_deadline_is_logged_as_timeout_and_only_once(self):
        def slow(state, stream_mode):
            yield state
            time.sleep(0.5)

        for path in ("/query", "/query/stream"):
            with (
                patch.object(main, "graph", SimpleNamespace(stream=slow)),
                patch.object(main, "settings", SimpleNamespace(query_deadline_seconds=0.1)),
                patch.object(main, "OUTER_DEADLINE_GRACE_SECONDS", 0.0),
                self.assertLogs("app.utils.request_log", "INFO") as logs,
            ):
                TestClient(main.app).post(path, json={"question": SECRET})
                time.sleep(0.7)  # граф доработал уже после ответа пользователю
            self.assertEqual(len(logs.output), 1, logs.output)
            self.assertIn("status=degraded code=QUERY_TIMEOUT", logs.output[0])

    def test_arxiv_url_with_question_words_is_not_logged(self):
        class Broken:
            def search_with_chunks(self, *args, **_):
                raise requests.HTTPError("503 for url: https://export.arxiv.org/api/query?search_query=abs:SECRETWORD")

        with (
            patch.object(factory, "_live_source", return_value=Broken()),
            patch.object(query_parse, "llm_is_configured", return_value=False),
            self.assertLogs("app", "INFO") as logs,
        ):
            for path in ("/query", "/query/stream"):
                TestClient(main.app).post(path, json={"question": SECRET, "mode": "production"})
        self.assertNotIn("SECRETWORD", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
