"""Pure rank fusion, branch heuristics and offline validation."""
from contextlib import redirect_stderr
from io import StringIO
import os
import unittest
from unittest.mock import patch

from reviewiq.embeddings import EmbeddingError
from reviewiq.hybrid import Ranking, dependency_candidates, fuse, lexical_candidates, main, search
from reviewiq.knowledge import KnowledgeError
from test_embeddings import Fake


def chunk(key, path, text="same", start=1):
    return dict(chunk_id=key, path=path, start_line=start, end_line=start, text=text)


def order(*keys):
    return [dict(chunk_id=key, score=1.0) for key in keys]


class FusionTests(unittest.TestCase):
    def setUp(self):
        self.corpus = {1: chunk(1, "z.py"), 2: chunk(2, "a.py"), 3: chunk(3, "a.py", start=2)}
        self.ranks = dict(lexical=order(1, 2), semantic=order(2, 3), dependency=order(3))

    def test_exact_contributions_and_absent_branches(self):
        branches, hits = fuse(self.corpus, self.ranks)
        self.assertEqual([hit["chunk_id"] for hit in hits], [2, 3, 1])
        self.assertEqual([hit["rank"] for hit in hits], [1, 2, 3])
        self.assertEqual(hits[0]["fused_score"], 1/62 + 1/61)
        self.assertEqual(hits[2]["fused_score"], 1/61)
        self.assertEqual(set(hits[2]["branches"]), {"lexical"})
        self.assertEqual(branches["semantic"][1]["contribution"], 1/62)

    def test_weights_duplicates_and_depth(self):
        self.ranks["lexical"] = order(1, 1, 2, 3)
        options = Ranking(depth=2, top_k=1, constant=10, lexical=3, semantic=0, dependency=2)
        branches, hits = fuse(self.corpus, self.ranks, options)
        self.assertEqual([row["chunk_id"] for row in branches["lexical"]], [1, 2])
        self.assertEqual(branches["lexical"][1]["contribution"], 3/12)
        self.assertNotIn("semantic", branches)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["fused_score"], 3/11)
        self.assertEqual(hits[0]["chunk_id"], 1)
        self.assertEqual(fuse(self.corpus, self.ranks, Ranking(depth=1))[1][0]["chunk_id"], 2)

    def test_stable_ties_and_distinct_source_identities(self):
        first = fuse(self.corpus, self.ranks)[1]
        other = fuse(dict(reversed(self.corpus.items())), dict(reversed(self.ranks.items())))[1]
        self.assertEqual(first, other)
        for row in first:
            expected = self.corpus[row["chunk_id"]]
            self.assertEqual({k: row[k] for k in expected}, expected)
        with self.assertRaisesRegex(KnowledgeError, "outside"):
            fuse(self.corpus, self.ranks | dict(lexical=order(99)))

    def test_empty_and_failed_branches(self):
        empty = dict(lexical=[], semantic=[], dependency=[])
        self.assertEqual(fuse({}, empty), (empty, []))
        with self.assertRaisesRegex(KnowledgeError, "Missing enabled"):
            fuse(self.corpus, {"lexical": []})
        with self.assertRaisesRegex(KnowledgeError, "Invalid semantic"):
            fuse(self.corpus, empty | dict(semantic=[dict(chunk_id=1, score=float("nan"))]))

    def test_ranking_validation(self):
        for name, invalid in (("depth", 201), ("constant", 1001), ("top_k", 51)):
            for value in (0, -1, True, "5", 1.5, invalid):
                with self.subTest(name=name, value=value), self.assertRaises(KnowledgeError):
                    Ranking(**{name: value})
        for name in Ranking().weights:
            for weight in (-1, True, None, "5", float("inf"), float("nan"), 1001, 1e-20):
                with self.subTest(name=name, weight=weight), self.assertRaises(KnowledgeError):
                    Ranking(**{name: weight})
        with self.assertRaises(KnowledgeError):
            Ranking(semantic=0, lexical=0, dependency=0)


class BranchTests(unittest.TestCase):
    def test_bm25_compounds_and_short_names(self):
        chunks = [chunk(1, "a.py", "def can_retry(x):"), chunk(2, "b.py", "can retry"),
                  chunk(3, "c.cs", "class RetryPolicy"), chunk(4, "d.ts", "const id = 2")]
        with patch.dict(os.environ, EMBEDDING_MODEL_DIR="unused"):
            scores = {row["chunk_id"]: row["score"] for row in lexical_candidates(chunks, "can_retry")}
            self.assertEqual(set(scores), {1, 2, 3})
            self.assertGreater(scores[1], scores[2])
            self.assertGreater(scores[2], scores[3])
            self.assertEqual(lexical_candidates(chunks, "id")[0]["chunk_id"], 4)
            matches = lexical_candidates(chunks, "RetryPolicy")
            self.assertEqual(max(matches, key=lambda row: row["score"])["chunk_id"], 3)
            self.assertEqual(lexical_candidates(chunks, "missing"), [])
            self.assertEqual(lexical_candidates([], "retry"), [])

    def test_observed_names_only(self):
        chunks = [chunk(1, "a.py", "def enqueue(x): return guard(x)"),
                  chunk(2, "b.py", "def guard(x): return True"),
                  chunk(3, "c.py", "enqueue(x)"), chunk(4, "d.py", "callback = enqueue")]
        matches = dependency_candidates(chunks, "something unrelated", "a.py")
        self.assertEqual([c["score"] for c in matches], [9, 7, 1])
        self.assertEqual(matches[0]["matches"]["seed_call_definition"], ["guard"])
        self.assertEqual(matches[2]["matches"]["identifier_reference"], ["enqueue"])
        self.assertEqual(dependency_candidates(chunks, "Enqueue", None), [])
        self.assertEqual(dependency_candidates(chunks, "callback", None), [])
        named = dependency_candidates(chunks, "enqueue", None)
        self.assertEqual([c["score"] for c in named], [2, 7, 1])

    def test_invalid_inputs_and_failed_inference(self):
        fake = Fake()
        for kwargs in (dict(query=" "), dict(query="q", seed_path="../x"), dict(query="q", path="/x"),
                       dict(query="q", seed_path="a.py", ranking=Ranking(dependency=0))):
            with self.assertRaises(KnowledgeError):
                search(None, fake, 1, "a"*40, **kwargs)
        self.assertEqual(fake.calls, 0)
        fake.fail_on = 1
        with self.assertRaises(EmbeddingError):
            search(object(), fake, 1, "a"*40, "q")

    def test_cli_reports_invalid_settings(self):
        errors = StringIO()
        with patch.dict(os.environ, {"REVIEWIQ_KB_MODEL_DIR": "."}, clear=True), \
                patch("reviewiq.semantic.load_dotenv"), redirect_stderr(errors):
            status = main(["--repo-id", "1", "--sha", "a"*40, "--query", "private question",
                           "--semantic-weight", "nan"])
        self.assertEqual(status, 1)
        self.assertIn("weight", errors.getvalue())
        self.assertNotIn("private", errors.getvalue())
