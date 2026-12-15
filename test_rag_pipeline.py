import json
import sys
import types
import unittest
from unittest.mock import patch

from rag_pipeline import (
    expand_references,
    explicit_rule_id,
    fuse_rankings,
    rerank_with_ollama,
    retrieve_rules,
    sync_vector_index,
    validate_answer,
)


def rule(rule_id, text, referenced_rules=None):
    return {
        "rule": rule_id,
        "text": text,
        "pdf_page": 1,
        "version": "manual.pdf",
        "referenced_rules": referenced_rules or [],
    }


class FakeBM25:
    doc_freqs = [{"servo", "limit"}, {"servo", "port"}]

    def get_scores(self, _tokens):
        return [1.0, 2.0]


class FakeCollection:
    def count(self):
        return 2

    def query(self, **_kwargs):
        return {
            "metadatas": [[{"rule": "R503"}, {"rule": "R505"}]],
        }


class FakeEmbeddingClient:
    def embed(self, **_kwargs):
        return {"embeddings": [[0.1, 0.2]]}


class FakeRerankerClient:
    def __init__(self, ranked_ids):
        self.ranked_ids = ranked_ids

    def chat(self, **_kwargs):
        return {
            "message": {
                "content": json.dumps({"ranked_rule_ids": self.ranked_ids}),
            },
        }


class FakeVectorCollection:
    def __init__(self):
        self.metadata = {"hnsw:space": "cosine"}
        self.ids = []
        self.upsert_calls = 0

    def count(self):
        return len(self.ids)

    def upsert(self, ids, **_kwargs):
        self.ids = list(dict.fromkeys(self.ids + ids))
        self.upsert_calls += 1

    def get(self):
        return {"ids": self.ids}

    def delete(self, ids):
        self.ids = [rule_id for rule_id in self.ids if rule_id not in ids]

    def modify(self, metadata):
        self.metadata = metadata


class FakeVectorDatabase:
    def __init__(self, collection):
        self.collection = collection

    def get_or_create_collection(self, **_kwargs):
        return self.collection


class FakeBatchEmbeddingClient:
    def __init__(self):
        self.calls = 0

    def embed(self, model, input, keep_alive):
        self.calls += 1
        return {"embeddings": [[0.1, 0.2] for _ in input]}


class RagPipelineTests(unittest.TestCase):
    def test_explicit_rule_id_is_case_insensitive(self):
        self.assertEqual(explicit_rule_id("What does g101 mean?"), "G101")
        self.assertIsNone(explicit_rule_id("How many servos are allowed?"))

    def test_exact_lookup_bypasses_semantic_search_and_expands_references(self):
        records = [
            rule("G101", "See G102 for the related requirement.", ["G102"]),
            rule("G102", "Related requirement."),
        ]
        evidence, used_exact = retrieve_rules(
            "Explain G101",
            records,
            bm25_index=None,
            collection=None,
            embedding_client=None,
            embed_model="unused",
        )
        self.assertTrue(used_exact)
        self.assertEqual([record["rule"] for record in evidence], ["G101", "G102"])
        self.assertEqual(evidence[1]["referenced_by"], "G101")

    def test_hybrid_fusion_deduplicates_and_preserves_sources(self):
        fused = fuse_rankings(
            [
                ("bm25", [rule("R503", "servo limit"), rule("R505", "port limit")]),
                ("semantic", [rule("R505", "port limit"), rule("R503", "servo limit")]),
            ]
        )
        self.assertEqual(len(fused), 2)
        self.assertEqual(fused[0]["rule"], "R503")
        self.assertCountEqual(fused[0]["retrieval_sources"], ["bm25", "semantic"])

    def test_hybrid_route_retrieves_from_bm25_and_vectors(self):
        records = [rule("R503", "servo limit"), rule("R505", "servo port")]
        evidence, used_exact = retrieve_rules(
            "servo limit",
            records,
            FakeBM25(),
            FakeCollection(),
            FakeEmbeddingClient(),
            "test-embed-model",
            top_k=2,
        )
        self.assertFalse(used_exact)
        self.assertEqual({record["rule"] for record in evidence}, {"R503", "R505"})

    def test_local_reranker_orders_only_the_supplied_candidates(self):
        candidates = [rule("R503", "servo limit"), rule("R505", "servo port")]
        reranked = rerank_with_ollama(
            "servo port",
            candidates,
            FakeRerankerClient(["R505", "R503"]),
            "local-model",
        )
        self.assertEqual([record["rule"] for record in reranked], ["R505", "R503"])

    def test_local_reranker_rejects_unknown_rule_ids(self):
        candidates = [rule("R503", "servo limit")]
        with self.assertRaisesRegex(ValueError, "unknown rule IDs"):
            rerank_with_ollama(
                "servo limit",
                candidates,
                FakeRerankerClient(["R999"]),
                "local-model",
            )

    def test_vector_index_refreshes_only_when_records_change(self):
        collection = FakeVectorCollection()
        database = FakeVectorDatabase(collection)
        fake_chromadb = types.SimpleNamespace(
            PersistentClient=lambda **_kwargs: database
        )
        client = FakeBatchEmbeddingClient()
        records = [rule("R503", "servo limit"), rule("R505", "servo port")]

        with patch.dict(sys.modules, {"chromadb": fake_chromadb}):
            _, first_update = sync_vector_index(
                records, "unused", "rules", client, "embed-model"
            )
            _, unchanged = sync_vector_index(
                records, "unused", "rules", client, "embed-model"
            )
            changed_records = [dict(record) for record in records]
            changed_records[0]["text"] = "Updated servo limit."
            _, second_update = sync_vector_index(
                changed_records, "unused", "rules", client, "embed-model"
            )

        self.assertTrue(first_update)
        self.assertFalse(unchanged)
        self.assertTrue(second_update)
        self.assertEqual(client.calls, 2)

    def test_answer_validation_flags_unknown_citations_and_nonverbatim_quotes(self):
        evidence = [rule("R503", "The robot may use a maximum of 6 servos.")]
        problems = validate_answer(
            'The limit is 6 servos (R503). "A maximum of 8 servos" (R999).',
            evidence,
        )
        self.assertTrue(any("R999" in problem for problem in problems))
        self.assertTrue(any("quoted phrase" in problem for problem in problems))


if __name__ == "__main__":
    unittest.main()
