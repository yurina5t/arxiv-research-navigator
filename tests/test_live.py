"""Тесты живого поиска без интернета: ответы arXiv подменены.

    python -m unittest discover -s tests
"""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from navigator import live  # noqa: E402

FEED = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">{}</feed>"""
ENTRY = """<entry><id>http://arxiv.org/abs/{id}v2</id><title>{title}</title><summary>{text}</summary>
<author><name>A. Author</name></author><published>2026-01-02T00:00:00Z</published><updated>2026-01-03T00:00:00Z</updated>
<category term="cs.CL"/></entry>"""
HTML = """<html><body class="ltx_document"><div class="ltx_abstract">Abstract About {0} compression methods.</div>
<section><h2 class="ltx_title">Experiments</h2>{1}</section></body></html>"""


class Response:
    def __init__(self, text="", status=200, content=b""):
        self.text, self.status_code, self.content = text, status, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeEmbed:
    """Вектор = есть ли в тексте слово compression: достаточно, чтобы проверить порядок."""

    def embed(self, texts):
        return [np.array([1.0, float("compression" in t.lower())]) for t in texts]

    query_embed = lambda self, q: self.embed([q])  # noqa: E731


def html(pid):
    paras = "".join(f'<div class="ltx_para" id="S1.p{i}">Paragraph {i} of {pid}: we evaluate on benchmark dataset '
                    f'number {i} and report accuracy of the proposed method in the main table.</div>' for i in range(1, 9))
    return HTML.format(pid, paras)


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = live.LiveArxivSource(embed_model=FakeEmbed(), cache_dir=Path(self.tmp.name))
        self.calls = []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if "/api/query" in url:
            return Response(FEED.format(
                ENTRY.format(id="2601.00001", title="Cooking", text="Recipes and food.")
                + ENTRY.format(id="2601.00002", title="Context compression", text="RAG compression methods.")
                + ENTRY.format(id="2601.00003", title="More compression", text="Another compression approach.")))
        return Response(html(url.rsplit("/", 1)[1]))

    def run_query(self, top_k=8, max_papers=20):
        with patch.object(live.http, "get", self.get):
            return self.source.search_with_chunks("RAG context compression methods", None, None, max_papers, top_k)

    def test_query_has_filters_and_survives_special_characters(self):
        q = live.build_query('What is "long-term" memory (LLM): AND?', {"from": "2025-01-01", "to": "2025-12-31"},
                             ["cs.CL", "bad) OR all:x"])
        self.assertIn('abs:"long-term"', q)
        self.assertIn("(cat:cs.CL)", q)
        self.assertIn("submittedDate:[202501010000 TO 202512312359]", q)
        self.assertNotIn("bad", q)
        self.assertNotIn("abs:AND", q)
        self.assertEqual(live.build_query("what is the", None, None), "")

    def test_relevant_papers_first_and_record_format(self):
        papers, _ = self.run_query(max_papers=2)
        self.assertEqual([p["arxiv_id"] for p in papers], ["2601.00002", "2601.00003"])
        self.assertEqual(papers[0]["published"], "2026-01-02")
        self.assertEqual(papers[0]["source"], "arxiv")

    def test_every_paper_gets_enough_chunks_for_table(self):
        papers, chunks = self.run_query(top_k=8)
        per_paper = {p["arxiv_id"]: sum(c["arxiv_id"] == p["arxiv_id"] and c.get("for_table", False)
                                      for c in chunks) for p in papers}
        self.assertEqual(set(per_paper.values()), {live.TABLE_CHUNKS})
        self.assertEqual(len({c["chunk_id"] for c in chunks}), len(chunks))
        first = [c["arxiv_id"] for c in chunks[:8]]
        self.assertLessEqual(max(first.count(i) for i in set(first)), live.MAX_PER_PAPER)

    def test_second_query_uses_cache(self):
        self.run_query()
        before = len(self.calls)
        self.run_query()
        self.assertEqual(len(self.calls) - before, 1)  # только поиск, тексты из кэша

    def test_useless_chunks_are_dropped(self):
        long = "We compare chunk sizes on several datasets and report how accuracy changes with each setting. " * 2
        make = lambda text, **kw: {"type": "paragraph", "source": "html", "url": "u", "text": text, **kw}  # noqa: E731
        chunks = [make("A Study of Chunk Size"), make("Keywords: " + long), make(long), make("12 | 0.5", type="table")]
        self.assertEqual([c["text"] for c in live.useful(chunks)], [long, "12 | 0.5"])
        self.assertEqual(live.useful([]), [])

    def test_pdf_lines_are_joined_and_bibliography_dropped(self):
        line = "This line of the body text describes how the method splits long documents."
        ref = "Smith J. et al. A paper. arXiv preprint, 2021. Lee K. et al. Proceedings of ACL, 2022. "
        make = lambda text, page: {"type": "paragraph", "source": "pdf", "url": f"pdf#page={page}", "text": text}  # noqa: E731
        source = [make(line, 1) for _ in range(5)] + [make(line, 2) for _ in range(2)] + [make(ref * 3, 3)]
        result = live.useful(source)
        self.assertEqual([c["url"][-1] for c in result], ["1", "2"])
        self.assertEqual(result[0]["text"].count(line), 5)  # ни одна строка не потеряна
        self.assertEqual(source[0]["text"], line)  # исходные фрагменты не изменились

    def test_texts_come_from_export_host(self):
        self.run_query()
        self.assertTrue(all(u.startswith("https://export.arxiv.org/") for u, _ in self.calls))

    def test_failed_download_falls_back_to_abstract(self):
        def broken(url, **kw):
            if "2601.00002" in url:
                raise ConnectionError("нет сети")
            return self.get(url, **kw)

        with patch.object(live.http, "get", broken):
            _, chunks = self.source.search_with_chunks("compression methods", None, None, 5, 8)
        mine = [c for c in chunks if c["arxiv_id"] == "2601.00002"]
        self.assertEqual([c["type"] for c in mine], ["abstract"])
        self.assertTrue(self.source.notes)
        self.assertFalse(list(Path(self.tmp.name).glob("2601.00002*")))  # неудачу не кэшируем

    def test_time_budget_stops_downloads(self):
        paper = {"arxiv_id": "2601.00009", "abstract": "Only abstract."}
        with patch.object(live.http, "get", self.get):
            chunks = self.source.load_chunks(paper, deadline=time.monotonic() - 1)
        self.assertEqual((len(chunks), self.calls), (1, []))

    def test_api_error_entry_and_empty_result(self):
        error = FEED.format("<entry><id>http://arxiv.org/api/errors#x</id><title>Error</title>"
                            "<summary>bad query</summary></entry>")
        with patch.object(live.http, "get", lambda url, **kw: Response(error)):
            with self.assertRaises(live.requests.HTTPError):
                self.source.search_with_chunks("compression", None, None, 5, 8)
        with patch.object(live.http, "get", lambda url, **kw: Response(FEED.format(""))):
            self.assertEqual(self.source.search_with_chunks("compression", None, None, 5, 8), ([], []))

    def test_running_download_does_not_block_past_deadline_or_publish_late_cache(self):
        started, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            started.set()
            release.wait(2)
            return [{"type": "paragraph", "arxiv_id": "slow", "chunk_id": "slow#one", "text": "late text"}]
        try:
            begin = time.monotonic()
            with patch.object(self.source, "_download", slow):
                chunks = self.source.load_chunks({"arxiv_id": "slow", "abstract": "Fallback abstract."}, begin + 0.05)
            self.assertTrue(started.is_set())
            self.assertLess(time.monotonic() - begin, 0.5)
            self.assertEqual([c["type"] for c in chunks], ["abstract"])
            self.assertFalse(list(Path(self.tmp.name).glob("slow*")))
        finally:
            release.set()

    def test_waiting_for_arxiv_lock_respects_deadline(self):
        live._lock.acquire()
        try:
            with patch.object(live.http, "get", self.get):
                with self.assertRaises(live.LiveSearchTimeout):
                    live.request("https://export.arxiv.org/html/test", deadline=time.monotonic() + 0.02, host_delay=1)
            self.assertEqual(self.calls, [])
        finally:
            live._lock.release()

    def test_html_network_failure_still_tries_pdf(self):
        def get(url, **kwargs):
            self.calls.append(url)
            if "/html/" in url:
                raise live.requests.ConnectionError("HTML unavailable")
            return Response(content=b"%PDF-test")
        parsed = [{"arxiv_id": "pdf", "chunk_id": "pdf#p1", "type": "paragraph", "text": "PDF evidence"}]
        with patch.object(live.http, "get", get), patch.object(live.fulltext, "parse_pdf", return_value=parsed):
            result = self.source.load_chunks({"arxiv_id": "pdf", "abstract": "Abstract"})
        self.assertEqual(result[-1]["text"], "PDF evidence")
        self.assertTrue(any("/pdf/" in url for url in self.calls))

    def test_corrupt_cache_is_recovered(self):
        path = Path(self.tmp.name) / "2601.00002.json.gz"
        path.write_bytes(b"not gzip")
        papers, chunks = self.run_query()
        self.assertTrue(chunks)
        self.assertTrue(any("повреждён кэш" in note for note in self.source.notes))
        self.assertTrue(path.read_bytes().startswith(b"\x1f\x8b"))

    def test_separate_get_chunks_preserves_abstract_fallback(self):
        with patch.object(live.http, "get", self.get):
            papers = self.source.search("compression", None, None, 1, 8)
        with patch.object(live.http, "get", side_effect=live.requests.ConnectionError("offline")):
            chunks = self.source.get_chunks([papers[0]["arxiv_id"]], "compression", None, None, 1, 8)
        self.assertEqual(chunks[0]["type"], "abstract")
        self.assertEqual(chunks[0]["text"], papers[0]["abstract"])

    def test_notes_are_isolated_between_requests(self):
        self.source.notes = ["main request"]
        seen = []
        def other():
            seen.extend(self.source.notes)
            self.source.notes.append("other request")
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        self.assertEqual(seen, [])
        self.assertEqual(self.source.notes, ["main request"])

    def test_zero_limits_do_not_fetch_or_add_table_chunks(self):
        with patch.object(live.http, "get", self.get):
            self.assertEqual(self.source.search_with_chunks("compression", None, None, 0, 8), ([], []))
            self.assertEqual(self.source.search_with_chunks("compression", None, None, 5, 0), ([], []))
        self.assertEqual(self.calls, [])

    def test_api_transient_network_failure_retries_inside_budget(self):
        failed = []
        def once(url, **kwargs):
            if not failed:
                failed.append(True)
                raise live.requests.ConnectionError("transient")
            return self.get(url, **kwargs)
        with patch.object(live.http, "get", once):
            papers, chunks = self.source.search_with_chunks("compression", None, None, 1, 8)
        self.assertTrue(papers)
        self.assertTrue(chunks)

    def test_filter_does_not_restore_rejected_only_chunk(self):
        title = {"type": "paragraph", "source": "html", "text": "Only a title", "url": "u"}
        self.assertEqual(live.useful([title]), [])

    def test_proxy_html_is_not_reported_as_empty_search(self):
        with patch.object(live.http, "get", return_value=Response("<html>Proxy error</html>")):
            with self.assertRaises(live.requests.HTTPError):
                self.source.search_with_chunks("compression", None, None, 5, 8)

    def test_table_selection_is_independent_from_answer_prefix(self):
        chunks = [
            {"arxiv_id": "p", "chunk_id": f"p#{i}", "type": "paragraph", "source": "html", "url": "u",
             "text": "Context compression and memory discussion. " * 5}
            for i in range(12)
        ]
        chunks.append({"arxiv_id": "p", "chunk_id": "p#experiments", "type": "paragraph", "url": "u",
                       "text": "We evaluate benchmark datasets and report accuracy metrics in the experiments results table. " * 2})
        result = self.source.select("context compression memory", [chunks], 8)
        self.assertNotIn("p#experiments", [c["chunk_id"] for c in result[:8]])
        marked = [c for c in result if c.get("for_table")]
        self.assertEqual(len(marked), live.TABLE_CHUNKS)
        self.assertIn("p#experiments", [c["chunk_id"] for c in marked])


if __name__ == "__main__":
    unittest.main()
