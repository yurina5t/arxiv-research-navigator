"""Числа, отрицания и названия: проверка цитат и перевод таблицы не должны их подменять."""
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from app.graph.nodes import translate_table
from app.graph.nodes.verify_citations import run as verify

SOURCE = (
    "We evaluate the proposed method on three public benchmarks. "
    "The proposed method reduces average query latency by 10% on the SQuAD benchmark. "
    "Baseline accuracy reaches 90% in this setting. It is not slower on long inputs."
)


def verified(result: str, source: str = SOURCE) -> bool:
    state = {
        "retrieved_chunks": [{"arxiv_id": "1", "text": source}],
        "claims": [],
        "citations": [],
        "table": [{"arxiv_id": "1", "result": result, "citation_indices": [1]}],
    }
    return verify(state)["table"][0]["field_verification"]["result"]


def near_verified(quote: str, source: str = SOURCE) -> bool:
    state = {
        "retrieved_chunks": [{"text": source}],
        "claims": [{"claim_text": "c", "evidence_quote": quote, "citation_indices": [1]}],
        "citations": [{"index": 1}],
        "table": [],
    }
    result = verify(state)
    self_verified = result["citations"][0]["verified"]
    assert self_verified == result["claims"][0]["near_verified"]
    return self_verified


class VerificationTests(unittest.TestCase):
    def test_paraphrase_with_same_facts_is_accepted(self):
        for text in (
            "The proposed method reduces query latency by 10% on SQuAD",
            "proposed method reduces average query latency by 10 percent on the SQuAD benchmark",
        ):
            self.assertTrue(verified(text), text)

    def test_wrong_number_is_rejected_even_if_present_elsewhere(self):
        for number in ("90%", "20%", "1%", "100%", "10 ms"):
            text = f"The proposed method reduces query latency by {number} on the SQuAD benchmark"
            self.assertFalse(verified(text), text)
            self.assertFalse(near_verified(text), text)

    def test_part_of_a_longer_number_is_not_an_exact_match(self):
        source = "The method reduces latency by 100 ms and reaches 0.915 accuracy."
        self.assertFalse(verified("The method reduces latency by 10", source))
        self.assertFalse(verified("reaches 0.91", source))
        self.assertTrue(verified("The method reduces latency by 100", source))

    def test_added_or_removed_negation_is_rejected(self):
        self.assertFalse(verified("The proposed method does not reduces average query latency by 10% on SQuAD"))
        source = "The proposed method does not improve recall on the SQuAD benchmark."
        self.assertFalse(verified("The proposed method does improve recall on the SQuAD benchmark", source))
        self.assertTrue(verified("The proposed method doesn't improve recall on the SQuAD benchmark", source))

    def test_changed_model_version_is_rejected(self):
        source = "We fine-tune the Qwen3 model with LoRA adapters on medical dialogues."
        self.assertFalse(verified("We fine-tune the Qwen2 model with LoRA on medical dialogues", source))
        self.assertTrue(verified("We fine-tune the Qwen3 model with LoRA on medical dialogues", source))

    def test_replaced_dataset_name_is_rejected(self):
        source = "The proposed method reduces average query latency by 10% on the NQ and SQuAD benchmarks."
        text = "The proposed method reduces average query latency by 10% on {} benchmark"
        for name in ("HotpotQA", "MIRACL", "TriviaQA"):
            self.assertFalse(verified(text.format(name), source), name)
        for name in ("NQ", "SQuAD", "squad"):
            self.assertTrue(verified(text.format(name), source), name)

    def test_number_sign_is_part_of_the_number(self):
        source = "The proposed method changes query latency by 10% on the SQuAD benchmark."
        negative = source.replace("10%", "\u221210%")
        text = "The proposed method changes latency by {} on SQuAD"
        for minus in ("-10%", "\u221210%", "minus 10%"):
            self.assertFalse(verified(text.format(minus), source), minus)
            self.assertTrue(verified(text.format(minus), negative), minus)
        self.assertFalse(verified(text.format("10%"), negative))
        self.assertFalse(verified("10% on the SQuAD benchmark", negative))
        self.assertTrue(verified(text.format("+10%"), source))

    def test_sign_of_a_bare_number(self):
        for source in ("latency $-10%$ now", "change [-10%]", "a |-10%| b", "x,-10%", "-10%", "(-10%)", "is -10%"):
            self.assertFalse(verified("10%", source), source)
            self.assertTrue(verified("-10%", source), source)
        for source in ("by 5-10% overall", "by 5--10%", "by 5%-10%", "by $5$-10%", "top-10%"):
            self.assertTrue(verified("10%", source), source)
            self.assertFalse(verified("-10%", source), source)
        self.assertTrue(verified("10%", "from -10% to 10%"))

    def test_range_and_hyphen_are_not_a_minus(self):
        source = "The method improves recall by 10-20% with a top-5 retriever and Llama-3.1 on NQ."
        for text in ("improves recall by 10\u201320% with top-5 retriever and Llama-3.1 on NQ",
                     "improves recall by 10% - 20% with top-5 retriever and Llama-3.1 on NQ"):
            self.assertTrue(verified(text, source), text)

    def test_number_formats_are_equivalent(self):
        source = "The new corpus contains 1,200 questions and accuracy grows by 33.8%~84.6% overall."
        self.assertTrue(verified("The corpus contains 1200 questions and accuracy grows by 33.8-84.6% overall", source))


class TranslationTests(unittest.TestCase):
    ROW = {
        "arxiv_id": "1",
        "task": "Question answering",
        "method": "SproutRAG builds a chunk tree",
        "datasets": ["SQuAD"],
        "metrics": ["F1", "latency"],
        "result": "SproutRAG reduces latency by 10.5 percent on SQuAD",
    }

    def translate(self, **fields):
        class Model:
            def with_structured_output(self, schema):
                return RunnableLambda(lambda _: schema(rows=[{"row_index": 0, **fields}]))

        state = {"table": [dict(self.ROW)], "unverified_flags": []}
        with (
            patch.object(translate_table, "llm_is_configured", return_value=True),
            patch.object(translate_table, "get_chat_model", return_value=Model()),
        ):
            state = translate_table.run(state)
        return state["table"][0]["display"], state["unverified_flags"]

    def test_faithful_translation_is_shown(self):
        good = {
            "task": "Ответы на вопросы",
            "method": "SproutRAG строит дерево фрагментов",
            "result": "SproutRAG снижает задержку на 10,5% на SQuAD",
        }
        display, flags = self.translate(**good)
        self.assertEqual({key: display[key] for key in good}, good)
        self.assertEqual(flags, [])

    def test_dataset_and_metric_names_never_change(self):
        display, _ = self.translate(datasets=["InventedBenchmark"], metrics=["точность", "задержка"])
        self.assertEqual(display["datasets"], ["SQuAD"])
        self.assertEqual(display["metrics"], ["F1", "latency"])

    def test_changed_facts_keep_original_and_leave_a_warning(self):
        for result in (
            "SproutRAG снижает задержку на 90% на SQuAD",
            "SproutRAG снижает задержку на SQuAD",
            "SproutRAG снижает задержку на 10,5% на InventedBenchmark",
            "SproutRAG снижает задержку на 10,5%",
            "SproutRAG не снижает задержку на 10,5% на SQuAD",
            "SproutRAG снижает задержку на -10,5% на SQuAD",
        ):
            display, flags = self.translate(task="Ответы на вопросы", result=result)
            self.assertEqual(display["result"], self.ROW["result"], result)
            self.assertEqual(display["task"], "Ответы на вопросы")
            self.assertEqual(len(flags), 1)
            self.assertIn("result", flags[0])


class HeartbeatTests(unittest.TestCase):
    def test_stream_is_not_silent_while_a_step_is_running(self):
        import app.main as main

        class SlowGraph:
            def stream(self, state, stream_mode):
                time.sleep(0.35)
                yield {**state, "answer": "готово"}

        with patch.object(main, "graph", SlowGraph()), patch.object(main, "STREAM_HEARTBEAT_SECONDS", 0.05, create=True):
            text = TestClient(main.app).post("/query/stream", json={"question": "RAG"}).text
        self.assertGreaterEqual(text.count(": keep-alive\n\n"), 2)
        self.assertLess(text.index(": keep-alive"), text.index("event: done"))


if __name__ == "__main__":
    unittest.main()
