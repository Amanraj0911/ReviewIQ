"""Opt-in isolated PostgreSQL and local CPU verification, synthetic sources only."""
from dataclasses import replace
import json
import os
import unittest

from postgres_fixture import isolated_postgres
from reviewiq import engine, hybrid, semantic
from reviewiq.chunking import Budget
from reviewiq.embeddings import LocalProvider
from reviewiq.incremental import index_snapshot
from reviewiq.knowledge import KnowledgeError, transaction
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig
from reviewiq.review_context import ContextBudget, Retrieval, assemble
from test_embeddings import Fake
from test_review_context import BASE, HEAD, SOURCES, CRITERION, request, assessment


def index_pair(config, repo, provider):
    def snapshot(side, sha):
        return dict(external_id=repo, owner="fictional", name="billing", sha=sha,
                    files=[dict(path=p, content=s) for p, s in SOURCES[side].items()])
    initial = index_snapshot(config, snapshot("base", BASE), provider)
    target = index_snapshot(config, snapshot("head", HEAD), provider, baseline_sha=BASE)
    if not initial["ready"] or not target["ready"] or target["reused_from_baseline"] != 1:
        raise AssertionError("Expected two searchable revisions and one reused policy vector.")
    return initial, target


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == "1", "isolated database disabled")
class ContextIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(isolated_postgres())
        cls.config = DatabaseConfig.from_env()
        migrate(cls.config)
        cls.base, cls.head = index_pair(cls.config, 91, Fake())

    def test_read_only_search_and_coverage(self):
        provider = Fake()
        result = assemble(request(), self.config, provider)
        self.assertEqual(provider.calls, 1)
        self.assertTrue(result.report["complete"])
        self.assertEqual(result.report["retrieval"]["encoded"], 1)
        with transaction(self.config) as kb:
            kb.conn.execute("DELETE FROM embedding_coverage WHERE revision_id=%s", (self.head["revision_id"],))
        try:
            data = assemble(request(), self.config, Fake()).report
            self.assertTrue(data["changes_complete"])
            self.assertFalse(data["complete"])
            self.assertEqual([r["status"] for r in data["retrieval"]["searches"]], ["ok", "incomplete_coverage"])
        finally:
            with transaction(self.config) as kb:
                kb.record_coverage(self.head["revision_id"], self.head["strategy"],
                                   self.head["model"]["id"], self.head["chunks"])

    def test_adaptive_uses_identical_persisted_hits_and_verified_coordinates(self):
        def run(policy):
            provider = Fake()
            ctx = assemble(request(), self.config, provider, review_id="allocation-pair", allocation_policy=policy)
            self.assertEqual(provider.calls, 1)
            self.assertTrue(ctx.mandatory_complete)
            for ref, line in ctx.catalog.entries.items():
                self.assertEqual(ctx.resolve(ref), (line, None))
                self.assertEqual(line.quote, SOURCES[line.side][line.path].splitlines()[line.line-1])
            return ([r for r in ctx.report["evidence"] if r["role"] == "changed"],
                    [(s["side"], s["revision"], h["path"], h["start"], h["end"], h["score"], h["rank"])
                     for s in ctx.report["retrieval"]["searches"] for h in s["hits"]])

        control = run("existing-v1")
        self.assertTrue(control[1])
        self.assertEqual(control, run("adaptive-v1"))

    def test_missing_mismatched_and_corrupt_sources(self):
        for args in (dict(repo="unrelated/billing"), dict(repository_id=500),
                     dict(head="c"*40), dict(base="c"*40), dict(base=HEAD, head=BASE)):
            with self.assertRaises(KnowledgeError):
                assemble(request(**args), self.config, Fake())
        _, target = index_pair(self.config, 93, Fake())
        # Simulate a seal that claims one more source than is readable. Leave
        # all file/chunk foreign keys intact in this dedicated synthetic repo.
        with transaction(self.config) as kb:
            kb.conn.execute("UPDATE indexing_runs SET file_count=file_count+1 WHERE revision_id=%s",
                            (target["revision_id"],))
        with self.assertRaisesRegex(KnowledgeError, "sealed source"):
            assemble(request(repository_id=93), self.config, Fake())

    def test_incompatible_model_and_chunking(self):
        provider = Fake()
        provider.identity = replace(provider.identity, revision="different")
        report = assemble(request(), self.config, provider).report
        self.assertTrue(report["changes_complete"])
        self.assertEqual({row["status"] for row in report["retrieval"]["searches"]}, {"model_incompatible"})
        settings = Retrieval(chunking=Budget(target=222))
        report = assemble(request(), self.config, Fake(), retrieval=settings).report
        self.assertEqual({row["status"] for row in report["retrieval"]["searches"]}, {"incomplete_coverage"})

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1", "pinned CPU model disabled")
    def test_real_cpu_removed_call(self):
        provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu")
        initial, target = index_pair(self.config, 92, provider)
        pr = request(repository_id=92)
        standalone = hybrid.search(self.config, provider, 92, HEAD, CRITERION,
                                   ranking=hybrid.Ranking(semantic=0, dependency=0))
        standalone_paths = [r["path"] for r in standalone["results"]]
        self.assertNotIn("Ledger.cs", standalone_paths)
        self.assertIn("Rules.cs", standalone_paths)
        direct = semantic.search(self.config, provider, 92, HEAD, CRITERION)
        observations = {}
        for strategy in ("semantic", "hybrid", "bm25"):
            options = Retrieval(strategy=strategy, seeded=strategy == "hybrid")
            ctx = assemble(pr, self.config, provider, retrieval=options, review_id="synthetic-regression")
            report = ctx.report
            self.assertTrue(report["complete"])
            self.assertGreater(report["budget"]["local_line_tokens"], 0)
            self.assertEqual(report["retrieval"]["encoded"], int(strategy != "bm25"))
            for r in report["retrieval"]["searches"]:
                self.assertEqual(r["seed_path"], "Ledger.cs" if strategy == "hybrid" else None)
                policy = next(hit for hit in r["hits"] if hit["path"] == "Rules.cs")
                self.assertEqual(ctx.catalog.entries[policy["refs"][1]].revision, r["revision"])
            changes = [e for e in report["evidence"] if e["role"] == "changed"]
            self.assertEqual(len(changes), 5)
            self.assertIn("CanRetry", changes[0]["quote"])
            self.assertEqual(changes[-1]["quote"].strip(), "return false;")
            old, new = changes[0]["ref_id"], changes[-1]["ref_id"]
            self.assertEqual((ctx.catalog.entries[old].revision, ctx.catalog.entries[new].revision), (BASE, HEAD))
            self.assertEqual(engine.validate_persistent(ctx, assessment([old]))[2], 1)
            self.assertEqual(engine.validate_persistent(ctx, assessment([old, new]))[2], 0)
            self.assertIn(new, engine.prompt_for(ctx.pr, ctx.catalog))
            observations[strategy] = [[hit["path"] for hit in s["hits"]]
                                      for s in report["retrieval"]["searches"]]
        self.assertEqual(observations["semantic"][1], [h["path"] for h in direct["results"]])
        limited = assemble(pr, self.config, provider, budget=ContextBudget(total=1))
        self.assertFalse(limited.report["changes_complete"])
        self.assertFalse(limited.catalog.entries)
        print(json.dumps(dict(cpu_context=observations, standalone_bm25=standalone_paths,
                              chunks=[initial["chunks"], target["chunks"]], old_id=old, new_id=new,
                              bytes=report["budget"]["used"], line_tokens=report["budget"]["local_line_tokens"])))
