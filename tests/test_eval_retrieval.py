"""Checks P@5 denominators and alignment without network, embeddings or LLM."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("eval_retrieval", ROOT / "scripts/eval_retrieval.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)


class RetrievalScoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.protocol = {"questions": [{"id": "q"}], "k": 5}
        self.protocol_path = self.folder / "protocol.json"
        self.protocol_path.write_text(json.dumps(self.protocol))
        (self.folder / "manifest.json").write_text(json.dumps({"protocol_sha256": ev.sha(self.protocol_path)}))
        self.rows = [{"question_id": "q", "source": s, "status": "ok", "seconds": 1,
                      "papers": [{"arxiv_id": "p"}]} for s in ("corpus", "arxiv")]
        self.labels = [{"question_id": "q", "source": s, "rank": 1, "arxiv_id": "p",
                        "relevant": 1, "reason": "Direct topic"} for s in ("corpus", "arxiv")]

    def score(self):
        (self.folder / "results.json").write_text(json.dumps(self.rows))
        label_path = self.folder / "labels.json"
        label_path.write_text(json.dumps(self.labels))
        output = io.StringIO()
        with patch.object(ev, "PROTOCOL", self.protocol_path), contextlib.redirect_stdout(output):
            ev.score(self.folder, self.protocol, label_path)
        return json.loads(output.getvalue())

    def test_one_relevant_out_of_one_returned_is_point_two_not_one(self):
        report = self.score()
        self.assertEqual(report["by_source"]["corpus"]["mean_precision_at_5_paired"], 0.2)

    def test_empty_success_is_zero(self):
        self.rows[0]["papers"] = []
        self.labels = [self.labels[1]]
        self.assertEqual(self.score()["by_source"]["corpus"]["mean_precision_at_5_successful"], 0)

    def test_failed_search_is_separate_from_empty_success(self):
        self.rows[0].update(status="error", papers=[])
        self.labels = [self.labels[1]]
        report = self.score()
        self.assertEqual(report["paired_questions"], [])
        self.assertEqual(report["by_source"]["corpus"]["errors"], 1)
        self.assertIsNone(report["by_source"]["corpus"]["mean_precision_at_5_successful"])

    def test_wrong_article_label_rejected(self):
        self.labels[0]["arxiv_id"] = "different"
        with self.assertRaises(SystemExit):
            self.score()

    def test_missing_query_rejected(self):
        self.rows.pop()
        with self.assertRaises(SystemExit):
            self.score()

    def test_duplicate_label_rejected(self):
        self.labels.append(self.labels[0])
        with self.assertRaises(SystemExit):
            self.score()

    def recount(self):
        path = self.folder / "labels.json"
        path.write_text(json.dumps(self.labels))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            ev.recount(self.protocol, path)
        return json.loads(output.getvalue())

    def test_recount_from_labels_matches_full_score(self):
        self.assertEqual(self.recount()["corpus"]["precision_at_5"],
                         self.score()["by_source"]["corpus"]["mean_precision_at_5_paired"])

    def test_recount_rejects_duplicates(self):
        self.labels.append(self.labels[0])
        with self.assertRaises(SystemExit):
            self.recount()

    def test_protocol_change_rejected(self):
        self.protocol_path.write_text("changed")
        with self.assertRaises(SystemExit):
            self.score()
