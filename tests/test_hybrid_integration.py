"""Persistent retrieval checks using an isolated database and synthetic source only."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch

from postgres_fixture import isolated_postgres
from reviewiq import hybrid, semantic
from reviewiq.chunking import Budget
from reviewiq.embed_snapshot import process
from reviewiq.embeddings import LocalProvider
from reviewiq.knowledge import KnowledgeError, KnowledgeStore, transaction
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig, DatabaseUnavailable
from test_embeddings import Fake


SHA = "d"*40
QUERY = "When can a failed payment be retried?"
FILES = {
    "audit.py": "def record_event(log):\n    log.write('failed payment retried')\n",
    "policy.py": "def can_retry_payment(status):\n    return status == 'failed'\n",
    "worker.py": "def dispatch(status):\n    if can_retry_payment(status):\n        enqueue()\n",
    "dates.py": "def format_date(day):\n    return day.isoformat()\n",
}
# Three distinct labels: audit wording, eligibility rule and caller.
LEADERS = dict(lexical="audit.py", semantic="policy.py", dependency="worker.py")


def snapshot(repo_id, sha=SHA, files=FILES):
    return dict(external_id=repo_id, owner="fictional", name="billing", sha=sha,
                files=[dict(path=path, content=body) for path, body in files.items()])


class Directions(Fake):
    vectors = {QUERY: [1, 0, 0], FILES["policy.py"].strip(): [1, 0, 0],
               FILES["worker.py"].strip(): [4, 3, 0], FILES["audit.py"].strip(): [3, 4, 0]}

    def encode(self, texts):
        self.calls += 1
        return [self.vectors.get(text, [-1, 0, 0]) for text in texts]


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == "1", "isolated Docker tests disabled")
class HybridIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(isolated_postgres())
        cls.config = DatabaseConfig.from_env()
        migrate(cls.config)
        cls.base = process(cls.config, snapshot(1), Directions())

    def lookup(self, repo=1, sha=SHA, provider=None, **kwargs):
        return hybrid.search(self.config, provider or Directions(), repo, sha, QUERY, **kwargs)

    def check_labels(self, report):
        for branch, path in LEADERS.items():
            self.assertEqual(report["rankings"][branch][0]["path"], path)
        self.assertEqual([r["path"] for r in report["results"]],
                         ["worker.py", "policy.py", "audit.py", "dates.py"])
        winner = report["results"][0]
        self.assertAlmostEqual(winner["fused_score"], 1/63 + 1/62 + 1/61)
        self.assertEqual(winner["branches"]["dependency"]["matches"], {"likely_caller": ["can_retry_payment"]})
        self.assertEqual(winner["text"], FILES["worker.py"].rstrip())
        self.assertEqual((winner["start_line"], winner["end_line"]), (1, 3))

    def test_labeled_branches_and_semantic_compatibility(self):
        provider = Directions()
        report = self.lookup(provider=provider, seed_path="policy.py")
        self.assertEqual(provider.calls, 1)
        self.check_labels(report)
        original = semantic.search(self.config, provider, 1, SHA, QUERY)
        for name in ("repository", "model", "strategy", "sha"):
            self.assertEqual(report[name], original[name])
        self.assertEqual([(r["chunk_id"], r["score"]) for r in report["rankings"]["semantic"]],
                         [(r["chunk_id"], r["similarity"]) for r in original["results"]])
        clipped = self.lookup(ranking=hybrid.Ranking(depth=1, top_k=2), seed_path="policy.py")
        self.assertEqual([r["path"] for r in clipped["results"]], ["audit.py", "policy.py"])
        self.assertTrue(all(len(rows) == 1 for rows in clipped["rankings"].values()))
        weighted = self.lookup(ranking=hybrid.Ranking(depth=1, semantic=2), seed_path="policy.py")
        self.assertEqual(weighted["results"][0]["path"], "policy.py")

    def test_path_seed_and_disabled_semantic(self):
        provider = Directions()
        options = hybrid.Ranking(lexical=0, semantic=0)
        for path in ("Worker.py", "%.py", "x'or'1'='1", "dates.py"):
            self.assertEqual(self.lookup(path=path, ranking=options, seed_path="policy.py")["results"], [])
        report = self.lookup(provider=provider, path="worker.py", ranking=options, seed_path="policy.py")
        self.assertEqual(provider.calls, 0)
        row, = report["results"]
        self.assertEqual(row["path"], "worker.py")
        self.assertEqual(row["branches"]["dependency"]["score"], 7)
        self.assertEqual(self.lookup(path="missing.py")["results"], [])
        with self.assertRaisesRegex(KnowledgeError, "Seed"):
            self.lookup(seed_path="missing.py")

    def test_repository_revision_model_and_strategy(self):
        process(self.config, snapshot(2, files={"other.py": "other"}), Directions())
        process(self.config, snapshot(1, "e"*64, {"later.py": "later"}), Directions())
        self.assertEqual(self.lookup(2)["results"][0]["path"], "other.py")
        self.assertEqual(self.lookup(1, "E"*64)["results"][0]["path"], "later.py")
        for repo, sha in [(555, SHA), (2, "e"*64)]:
            with self.assertRaisesRegex(KnowledgeError, "Unknown"):
                self.lookup(repo, sha)
        other = Directions()
        other.identity = replace(other.identity, config={"pooling": "other"})
        with self.assertRaisesRegex(KnowledgeError, "compatible"):
            self.lookup(provider=other)
        alternate = process(self.config, snapshot(1), other)
        self.assertEqual(self.lookup(provider=other)["model"]["id"], alternate["model_id"])
        budget = Budget(target=300)
        with self.assertRaisesRegex(KnowledgeError, "coverage"):
            self.lookup(budget=budget)
        process(self.config, snapshot(1), Directions(), budget)
        first = self.lookup()
        self.assertEqual(first["model"]["id"], self.base["model_id"])
        self.assertEqual(first["candidates"], len(FILES))
        old = {hit["chunk_id"] for hit in first["results"]}
        self.assertTrue(old.isdisjoint(hit["chunk_id"] for hit in self.lookup(budget=budget)["results"]))

    def test_repeatable_read_between_branches(self):
        indexed = process(self.config, snapshot(3), Directions())
        original = KnowledgeStore.search_corpus

        def concurrent_change(reader, *args):
            self.assertEqual(reader.conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"], "on")
            with transaction(self.config) as writer:
                file = writer.file(indexed["revision_id"], "worker.py")
                chunk = writer.chunk(file["id"], indexed["strategy"], 0)
                writer.conn.execute("DELETE FROM chunk_embeddings WHERE chunk_id=%s", (chunk["id"],))
            return original(reader, *args)

        with patch.object(KnowledgeStore, "search_corpus", concurrent_change), \
                patch.object(KnowledgeStore, "register_model", side_effect=AssertionError):
            self.check_labels(self.lookup(3, seed_path="policy.py"))
        with self.assertRaisesRegex(KnowledgeError, "coverage"):
            self.lookup(3, path="audit.py", ranking=hybrid.Ranking(semantic=0))

    def test_invalid_storage_and_database_failure(self):
        indexed = process(self.config, snapshot(4), Directions())
        with transaction(self.config) as kb:
            file = kb.file(indexed["revision_id"], "dates.py")
            chunk = kb.chunk(file["id"], indexed["strategy"], 0)
            kb.conn.execute("UPDATE chunk_embeddings SET embedding='[0,0,0]' WHERE chunk_id=%s", (chunk["id"],))
        for weight in (0, 1):
            with self.assertRaisesRegex(KnowledgeError, "zero"):
                self.lookup(4, path="audit.py", ranking=hybrid.Ranking(semantic=weight))
        with transaction(self.config) as kb:
            kb.conn.execute("UPDATE chunk_embeddings SET embedding='[1,0,0]' WHERE chunk_id=%s", (chunk["id"],))
            kb.conn.execute("UPDATE chunks SET end_line=99 WHERE id=%s", (chunk["id"],))
        with self.assertRaisesRegex(KnowledgeError, "source line"):
            self.lookup(4, ranking=hybrid.Ranking(depth=1))
        with self.assertRaises(DatabaseUnavailable):
            hybrid.search(replace(self.config, dbname="missing_fixture"), Directions(), 1, SHA, QUERY)

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1", "CPU model smoke disabled")
    def test_real_cpu_cli(self):
        provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu")
        self.assertTrue(process(self.config, snapshot(5), provider)["ready"])
        del provider
        output = StringIO()
        settings = dict(REVIEWIQ_CHUNK_TARGET="384", REVIEWIQ_CHUNK_MAX="512", REVIEWIQ_CHUNK_OVERLAP="64")
        with patch.dict(os.environ, settings), patch("reviewiq.semantic.load_dotenv"), redirect_stdout(output):
            status = hybrid.main(["--repo-id", "5", "--sha", SHA, "--query", QUERY, "--seed-path", "policy.py"])
        self.assertEqual(status, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["model"]["dimensions"], 768)
        print(json.dumps(dict(query=QUERY, rankings=report["rankings"],
                              fused=[(r["path"], r["fused_score"]) for r in report["results"]],
                              times={k: v for k, v in report.items() if k.endswith("_seconds")})))
        self.check_labels(report)
