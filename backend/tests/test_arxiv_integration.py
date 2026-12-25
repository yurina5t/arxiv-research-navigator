"""arXiv через настоящий /query и граф: сеть и LLM заменены, корпус не нужен."""
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import numpy as np
import requests
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from navigator import live
from app.main import app
from app.services.sources import factory


FEED = '<feed xmlns="http://www.w3.org/2005/Atom">{}</feed>'
ENTRY = '''<entry><id>https://arxiv.org/abs/{pid}v1</id><title>Context compression {pid}</title>
<summary>Retrieval augmented generation context compression methods.</summary>
<published>2026-01-02T00:00:00Z</published><updated>2026-01-03T00:00:00Z</updated>
<author><name>Test Author</name></author><category term="cs.CL"/></entry>'''


class Embed:
    def embed(self, texts):
        return [np.array([1.0, float("compression" in t.lower())]) for t in texts]

    def query_embed(self, text):
        return self.embed([text])


class ArxivIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        cache = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.source = live.LiveArxivSource(embed_model=Embed(), cache_dir=Path(cache))
        self.stack.enter_context(patch.object(factory, "_live_source", return_value=self.source))
        self.stack.enter_context(patch.object(factory, "TestSource", side_effect=AssertionError("Corpus must not load")))
        for node in ("query_parse", "answer", "extract"):
            self.stack.enter_context(patch(f"app.graph.nodes.{node}.llm_is_configured", return_value=False))
        self.client = TestClient(app)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = requests.Response()
        response.status_code = 200
        response.encoding = "utf-8"
        if "/api/query" in url:
            content = FEED.format("".join(ENTRY.format(pid=pid) for pid in ("2601.00001", "2601.00002")))
        else:
            paras = "".join(
                f'<div class="ltx_para" id="S1.p{i}">Paragraph {i}: context compression methods '
                'are evaluated on benchmark datasets and report accuracy metrics in experiments.</div>'
                for i in range(12)
            )
            content = '<body class="ltx_document"><section><h2 class="ltx_title">Experiments</h2>' + paras + '</section></body>'
        response._content = content.encode()
        return response

    def ask(self):
        return self.client.post("/query", json={
            "question": "context compression", "mode": "production",
            "period": {"from": "2026-01-01", "to": "2026-02-01"}, "categories": ["cs.CL"],
        })

    def test_live_api_returns_real_source_shape_filters_and_all_citations_without_corpus(self):
        with patch.object(live.http, "get", self.get):
            response = self.ask()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["mode"], "production")
        self.assertEqual(data["sources_searched"], 2)
        self.assertTrue(all(p["source"] == "arxiv" for p in data["papers"]))
        self.assertTrue(all(c["text"] and c["url"] for c in data["citations"]))
        self.assertEqual([c["index"] for c in data["citations"]], list(range(1, len(data["citations"]) + 1)))
        query = self.calls[0][1]["params"]["search_query"]
        self.assertIn("cat:cs.CL", query)
        self.assertIn("submittedDate:[202601010000 TO 202602012359]", query)
        self.assertTrue(data["degraded"])  # LLM намеренно отключена, статьи сохранены

    def test_source_failure_has_own_error_code_and_no_internal_details(self):
        with patch.object(live.http, "get", side_effect=requests.ConnectionError("private internal detail")):
            response = self.ask()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "SOURCE_UNAVAILABLE")
        self.assertTrue(response.json()["error"]["retryable"])
        self.assertNotIn("private internal detail", response.text)

    def test_stream_reports_source_failure_with_same_code(self):
        # поток уже ответил 200, поэтому код ошибки приходит в событии error
        with patch.object(live.http, "get", side_effect=requests.ConnectionError("private internal detail")):
            response = self.client.post("/query/stream", json={
                "question": "context compression", "mode": "production",
                "period": {"from": "2026-01-01", "to": "2026-02-01"}, "categories": ["cs.CL"],
            })
        self.assertEqual(response.status_code, 200)
        self.assertIn("event: error", response.text)
        self.assertIn('"code": "SOURCE_UNAVAILABLE"', response.text.replace('":"', '": "'))
        self.assertNotIn("private internal detail", response.text)

    def test_metadata_timeout_is_not_reported_as_llm_timeout(self):
        with patch.object(self.source, "search_with_chunks", side_effect=live.LiveSearchTimeout("timeout")):
            response = self.ask()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "SOURCE_UNAVAILABLE")

    def test_empty_feed_is_a_successful_empty_result(self):
        empty = requests.Response()
        empty.status_code = 200
        empty._content = FEED.format("").encode()
        with patch.object(live.http, "get", return_value=empty):
            response = self.ask()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["papers"], [])
        self.assertEqual(response.json()["sources_searched"], 0)
        self.assertIn("В arXiv", response.json()["answer"])
        self.assertNotIn("загрузите полный текст корпуса", response.json()["answer"])

    def test_search_works_without_embedding_model(self):
        self.source._embed_model = None
        with patch.object(live.http, "get", self.get), patch("fastembed.TextEmbedding", side_effect=ValueError("no model")) as model:
            first, second = self.ask(), self.ask()
        for response in (first, second):
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(response.json()["papers"]), 2)
            self.assertTrue(any("модель эмбеддингов" in flag for flag in response.json()["unverified_flags"]))
        self.assertEqual(model.call_count, 1)  # не пробуем загрузить модель на каждый запрос

    def test_text_failure_preserves_articles_abstracts_and_warning(self):
        def metadata_only(url, **kwargs):
            if "/api/query" in url:
                return self.get(url, **kwargs)
            raise requests.ConnectionError("Text unavailable")
        with patch.object(live.http, "get", metadata_only):
            response = self.ask()
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["papers"]), 2)
        self.assertTrue(data["citations"])
        self.assertTrue(any("SOURCE_PARTIAL" in f for f in data["unverified_flags"]))
        self.assertTrue(all(c["section"] == "Abstract" for c in data["citations"]))


class SourceFactoryTests(unittest.TestCase):
    def tearDown(self):
        factory._live_source.cache_clear()

    def test_live_source_is_reused_and_corpus_is_not_loaded(self):
        factory._live_source.cache_clear()
        with patch.object(live, "LiveArxivSource") as constructor, patch.object(factory, "TestSource") as corpus:
            first = factory.get_source("production")
            second = factory.get_source("production")
        self.assertIs(first, second)
        constructor.assert_called_once_with(model_name=factory.settings.embedding_model)
        corpus.assert_not_called()

    def test_default_corpus_source_is_unchanged(self):
        with patch.object(factory, "TestSource") as corpus, patch.object(factory, "_live_source") as arxiv:
            factory.get_source("test")
        corpus.assert_called_once_with(factory.settings.papers_path, factory.settings.chunks_path)
        arxiv.assert_not_called()
