import unittest
from unittest.mock import patch

from langchain_core.runnables import RunnableLambda

from app.graph.builder import build_graph
from app.graph.nodes import extract
from app.services.paper_chunks import (
    TABLE_CHUNKS,
    add_table_chunks,
    select_within_paper,
    table_chunks,
)
from app.services.search import BM25Search
from app.services.sources.test import TestSource


def paper_corpus(paper_id, topic, size=15):
    chunks = [{"arxiv_id": paper_id, "chunk_id": f"{paper_id}#abstract", "type": "abstract",
               "text": f"Abstract about {topic}.", "url": "u"}]
    for index in range(size):
        text = (f"Experiments: we evaluate on the Bench{paper_id} dataset and report accuracy metric."
                if index == size - 1 else f"Plain paragraph {index} about {topic} and nothing else.")
        chunks.append({"arxiv_id": paper_id, "chunk_id": f"{paper_id}#p{index}", "type": "paragraph",
                       "text": text, "url": "u"})
    return chunks


class PaperChunksTests(unittest.TestCase):
    def setUp(self):
        self.papers = [{"arxiv_id": str(n), "title": f"Paper {n}", "published": "2026-01-01",
                        "categories": ["cs.CL"]} for n in range(1, 8)]
        self.corpus = [c for p in self.papers for c in paper_corpus(p["arxiv_id"], "memory")]

    def by_paper(self, chunks, paper_id):
        return [c for c in chunks if c["arxiv_id"] == paper_id]

    def test_one_found_fragment_grows_to_full_set_with_evaluation_text(self):
        found = [self.corpus[1], self.corpus[17]]  # по одному фрагменту у статей 1 и 2
        result = add_table_chunks(self.papers[:2], found, self.corpus)

        self.assertEqual([c["chunk_id"] for c in result[:2]], [c["chunk_id"] for c in found])
        for paper_id in ("1", "2"):
            marked = [c for c in self.by_paper(result, paper_id) if c.get("for_table")]
            self.assertEqual(len(marked), TABLE_CHUNKS)
            self.assertTrue(any("Bench" in c["text"] for c in marked))
        ids = [c["chunk_id"] for c in result]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertFalse(any("for_table" in c for c in self.corpus))  # общий корпус не изменён

    def test_table_prefers_evaluation_text_when_search_fills_one_paper(self):
        found = self.corpus[1:13]  # 12 найденных фрагментов одной статьи, без раздела с экспериментами
        result = add_table_chunks(self.papers[:1], found, self.corpus)
        chosen = table_chunks(list(enumerate(result, start=1)))

        self.assertEqual(len(chosen), TABLE_CHUNKS)
        self.assertTrue(any("Bench1" in chunk["text"] for _, chunk in chosen))

    def test_only_table_papers_are_extended(self):
        result = add_table_chunks(self.papers, [], self.corpus)
        self.assertEqual({c["arxiv_id"] for c in result}, {"1", "2", "3", "4", "5"})

    def test_short_or_empty_paper_is_safe(self):
        self.assertEqual(select_within_paper([]), [])
        abstract = [{"type": "abstract", "text": "Only abstract", "chunk_id": "a"}]
        self.assertEqual(select_within_paper(abstract), abstract)
        self.assertEqual(table_chunks([(1, {"text": "x"})]), [(1, {"text": "x"})])  # источник без пометок

    def test_graph_gives_every_row_its_own_fragments_and_links(self):
        source = TestSource(None, None, search_index=BM25Search(self.papers, self.corpus))
        contexts = []

        class FakeModel:
            def with_structured_output(self, schema):
                def reply(payload):
                    text = payload.to_string()
                    if schema.__name__ == "AnswerOutput":
                        return schema(answer="Ответ", claims=[])
                    contexts.append(text)
                    name = text.split("the Bench")[1][0]
                    index = int(text.split("Experiments:")[0].rsplit("[", 1)[1].split("]")[0])
                    return schema(method="Plain paragraph", datasets=[f"Bench{name}"], metrics=["accuracy"],
                                  citation_indices=[index])

                return RunnableLambda(reply)

        state = {"user_query": "memory", "mode": "test", "period": None, "categories": None,
                 "search_query_en": "", "unverified_flags": []}
        with (
            patch("app.graph.nodes.retrieve.get_source", return_value=source),
            patch("app.graph.nodes.query_parse.llm_is_configured", return_value=False),
            patch("app.graph.nodes.answer.llm_is_configured", return_value=True),
            patch("app.graph.nodes.answer.get_chat_model", return_value=FakeModel()),
            patch("app.graph.nodes.extract.llm_is_configured", return_value=True),
            patch("app.graph.nodes.extract.get_chat_model", return_value=FakeModel()),
        ):
            result = build_graph().invoke(state)

        self.assertTrue(result["table"])
        citations = {c["index"]: c for c in result["citations"]}
        for row, context in zip(result["table"], contexts):
            self.assertEqual(context.count("URL:"), TABLE_CHUNKS)
            self.assertTrue(row["field_verification"]["datasets"])
            index = row["field_citation_indices"]["datasets"][0]  # ссылка из ячейки ведёт на эту же статью
            self.assertEqual(citations[index]["arxiv_id"], row["arxiv_id"])


if __name__ == "__main__":
    unittest.main()
