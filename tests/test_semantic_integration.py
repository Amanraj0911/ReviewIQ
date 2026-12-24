"""Exact vector search against an isolated PostgreSQL project with synthetic data."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import math
import os
import unittest
from unittest.mock import patch

from postgres_fixture import isolated_postgres
from reviewiq.chunking import Budget
from reviewiq.embed_snapshot import process
from reviewiq.embeddings import EmbeddingError, LocalProvider
from reviewiq.knowledge import KnowledgeError, KnowledgeStore, transaction
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig, DatabaseUnavailable
from reviewiq.semantic import main, search
from test_embeddings import Fake


SHA = "a" * 40
QUERY = "which code allows another attempt?"
VECTORS = {
    QUERY: [1, 0, 0],
    "first\n  match": [1, 0, 0],
    "tie": [1, 0, 0],
    "close": [3, 4, 0],
    "orthogonal": [0, 1, 0],
    "negative": [-3, 4, 0],
    "opposite": [-1, 0, 0],
}


class Directions(Fake):
    def encode(self, texts):
        return [VECTORS[text] for text in texts]


def snapshot(repo_id, files, sha=SHA):
    return dict(external_id=repo_id, owner="fictional", name="sample", sha=sha,
                files=[dict(path=path, content=text) for path, text in files.items()])


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == "1", "isolated Docker tests disabled")
class SemanticIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = isolated_postgres()
        fixture.__enter__()
        cls.addClassCleanup(fixture.__exit__, None, None, None)
        cls.config = DatabaseConfig.from_env()
        migrate(cls.config)
        data = snapshot(1, {"a.py": "first\r\n  match\r\n", "B.py": "tie", "c.py": "close",
                            "d.py": "orthogonal", "e.py": "negative", "f.py": "opposite"})
        cls.ready = process(cls.config, data, Directions())
        process(cls.config, snapshot(2, {"other.py": "tie"}), Directions())
        process(cls.config, snapshot(1, {"later.py": "tie"}, "b"*64), Directions())

    def lookup(self, repo=1, sha=SHA, **kwargs):
        return search(self.config, Directions(), repo, sha, QUERY, **kwargs)

    def test_ranking_and_source_identity(self):
        report = self.lookup(sha=SHA.upper(), top_k=50)
        self.assertEqual(report["repository"], dict(provider="github", external_id=1,
                                                     owner="fictional", name="sample"))
        self.assertEqual(report["sha"], SHA)
        self.assertEqual(report["model"]["id"], self.ready["model_id"])
        self.assertEqual(report["strategy"], self.ready["strategy"])
        rows = report["results"]
        self.assertEqual([r["path"] for r in rows], ["B.py", "a.py", "c.py", "d.py", "e.py", "f.py"])
        self.assertEqual([r["rank"] for r in rows], list(range(1, 7)))
        self.assertEqual(len({r["chunk_id"] for r in rows}), 6)
        for row, expected in zip(rows, [1, 1, .6, 0, -.6, -1]):
            self.assertAlmostEqual(row["similarity"], expected, places=6)
        self.assertEqual((rows[1]["start_line"], rows[1]["end_line"], rows[1]["text"]),
                         (1, 2, "first\n  match"))
        self.assertEqual(self.lookup()["results"], rows[:5])
        self.assertEqual(self.lookup(top_k=1)["results"], rows[:1])

    def test_exact_paths_and_revision_isolation(self):
        self.assertEqual(self.lookup(2)["results"][0]["path"], "other.py")
        self.assertEqual(self.lookup(1, "b"*64)["results"][0]["path"], "later.py")
        last, = self.lookup(path="f.py", top_k=1)["results"]
        self.assertEqual((last["path"], last["rank"], last["similarity"]), ("f.py", 1, -1))
        for path in ("A.py", "%.py", "other.py", "later.py", "x' OR '1'='1"):
            self.assertEqual(self.lookup(path=path)["results"], [])
        with self.assertRaisesRegex(KnowledgeError, "Unknown GitHub"):
            self.lookup(999)
        with self.assertRaisesRegex(KnowledgeError, "Unknown repository revision"):
            self.lookup(2, "b"*64)

    def test_read_only_and_exact_model(self):
        def counts():
            with transaction(self.config) as kb:
                return kb.conn.execute("""SELECT
                    (SELECT count(*) FROM embedding_models) AS models,
                    (SELECT count(*) FROM repositories) AS repos,
                    (SELECT count(*) FROM revisions) AS revisions,
                    (SELECT count(*) FROM source_files) AS files,
                    (SELECT count(*) FROM indexing_runs) AS runs,
                    (SELECT count(*) FROM chunks) AS chunks,
                    (SELECT count(*) FROM chunk_embeddings) AS vectors,
                    (SELECT count(*) FROM embedding_coverage) AS markers""").fetchone()

        before = counts()
        with patch.object(KnowledgeStore, "register_model", side_effect=AssertionError):
            self.lookup()
            provider = Directions()
            for field in (dict(name="another"), dict(revision="v2"), dict(config={"pooling": "other"})):
                provider.identity = replace(Directions.identity, **field)
                with self.assertRaisesRegex(KnowledgeError, "compatible"):
                    search(self.config, provider, 1, SHA, QUERY)
            with self.assertRaisesRegex(KnowledgeError, "coverage"):
                self.lookup(budget=Budget(target=300))
        self.assertEqual(counts(), before)

    def test_multiple_models_and_strategies_on_one_revision(self):
        data = snapshot(7, {"a.py": "tie", "b.py": "opposite"})
        base = process(self.config, data, Directions())
        alternate = process(self.config, data, Directions(), Budget(target=300))
        # The same chunks can also have embeddings with different dimensions.
        with transaction(self.config) as kb:
            model = kb.register_model("test-only", "fixture-1", 2, Directions.identity.config)
            for path in ("a.py", "b.py"):
                file = kb.file(base["revision_id"], path)
                chunk = kb.chunk(file["id"], base["strategy"], 0)
                kb.put_embedding(chunk["id"], model, [0, 1])
            kb.record_coverage(base["revision_id"], base["strategy"], model, 2)
        original = self.lookup(7)["results"]
        other = self.lookup(7, budget=Budget(target=300))
        self.assertEqual(other["strategy"], alternate["strategy"])
        self.assertEqual([r["similarity"] for r in original], [1, -1])
        self.assertEqual([r["similarity"] for r in other["results"]], [1, -1])
        self.assertTrue({r["chunk_id"] for r in original}.isdisjoint(
            r["chunk_id"] for r in other["results"]))

    def test_partial_coverage_and_unsealed_revision(self):
        data = snapshot(3, {"a.py": "tie", "b.py": "close"})
        result = process(self.config, data, Directions())
        with transaction(self.config) as kb:
            kb.conn.execute("DELETE FROM embedding_coverage WHERE revision_id=%s", (result["revision_id"],))
            repo = kb.repository(3)
            kb.start_run(kb.put_revision(repo["id"], "c"*40))
        for sha in (SHA, "c"*40):
            with self.assertRaisesRegex(KnowledgeError, "coverage"):
                self.lookup(3, sha)

    def test_concurrent_change_visible_only_to_next_search(self):
        data = snapshot(4, {"a.py": "tie", "b.py": "close"})
        result = process(self.config, data, Directions())
        original = KnowledgeStore.embedding_ready

        def after_check(reader, *args):
            self.assertEqual(reader.conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"], "on")
            self.assertTrue(original(reader, *args))
            with transaction(self.config) as writer:
                file = writer.file(result["revision_id"], "b.py")
                chunk = writer.chunk(file["id"], result["strategy"], 0)
                writer.conn.execute("DELETE FROM chunk_embeddings WHERE chunk_id=%s", (chunk["id"],))
            return True

        with patch.object(KnowledgeStore, "embedding_ready", after_check):
            self.assertEqual(len(self.lookup(4)["results"]), 2)
        with self.assertRaisesRegex(KnowledgeError, "coverage"):
            self.lookup(4, top_k=1, path="a.py")

    def test_zero_vector_outside_filter_and_corrupt_source(self):
        data = snapshot(5, {"a.py": "tie", "b.py": "opposite"})
        result = process(self.config, data, Directions())
        with transaction(self.config) as kb:
            file = kb.file(result["revision_id"], "b.py")
            chunk = kb.chunk(file["id"], result["strategy"], 0)
            kb.conn.execute("UPDATE chunk_embeddings SET embedding='[0,0,0]' WHERE chunk_id=%s", (chunk["id"],))
        with self.assertRaisesRegex(KnowledgeError, "zero"):
            self.lookup(5, top_k=1, path="a.py")
        with transaction(self.config) as kb:
            kb.conn.execute("UPDATE chunk_embeddings SET embedding='[-1,0,0]' WHERE chunk_id=%s", (chunk["id"],))
            kb.conn.execute("UPDATE chunks SET end_line=2 WHERE id=%s", (chunk["id"],))
        with self.assertRaisesRegex(KnowledgeError, "source line"):
            self.lookup(5, top_k=50)

    def test_database_failure(self):
        missing = replace(self.config, dbname="missing_fixture")
        with self.assertRaisesRegex(DatabaseUnavailable, "^PostgreSQL operation failed[.]$"):
            search(missing, Directions(), 1, SHA, QUERY)

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1", "CPU model smoke disabled")
    def test_real_cpu_cli(self):
        files = {
            "payments.py": "def can_retry_payment(status):\n    return status == 'failed'\n",
            "dates.py": "def format_date(day):\n    return day.strftime('%Y-%m-%d')\n",
            "shipping.py": "def shipping_cost(weight):\n    return weight * 2.5\n",
        }
        provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu")
        indexed = process(self.config, snapshot(6, files), provider)
        self.assertTrue(indexed["ready"])
        with self.assertRaises(EmbeddingError):
            search(self.config, provider, 6, SHA, " return"*600)
        del provider
        query = "When can a failed payment be retried?"
        output = StringIO()
        settings = dict(REVIEWIQ_CHUNK_TARGET="384", REVIEWIQ_CHUNK_MAX="512", REVIEWIQ_CHUNK_OVERLAP="64")
        with patch.dict(os.environ, settings), patch("reviewiq.semantic.load_dotenv"), redirect_stdout(output):
            code = main(["--repo-id", "6", "--sha", SHA, "--query", query])
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["model"]["dimensions"], 768)
        self.assertEqual(report["model"]["id"], indexed["model_id"])
        rows = report["results"]
        self.assertEqual({row["path"] for row in rows}, set(files))
        scores = [row["similarity"] for row in rows]
        self.assertTrue(all(math.isfinite(score) for score in scores))
        self.assertEqual(scores, sorted(scores, reverse=True))
        print(json.dumps(dict(query=query, ranking=[(r["path"], r["similarity"]) for r in rows],
                              load_seconds=report["load_seconds"], encode_seconds=report["encode_seconds"],
                              database_seconds=report["database_seconds"])))
