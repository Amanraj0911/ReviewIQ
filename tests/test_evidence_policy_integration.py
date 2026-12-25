"""Real isolated pgvector and pinned CPU embeddings. Assessments are scripted."""
import json
import os
import unittest

from postgres_fixture import isolated_postgres
from reviewiq import engine
from reviewiq.embeddings import LocalProvider
from reviewiq.incremental import index_snapshot
from reviewiq.knowledge import KnowledgeError
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig
from reviewiq.review_context import Retrieval, assemble
from test_review_context import BASE, HEAD, request


CRITERIA = ["Order quantities must be strictly positive.",
            "Retry declined orders when the retry policy allows it.",
            "Generate a monthly lunar tide chart in a PDF."]
BASE_FILES = {"limits.py": "def valid_quantity(quantity):\n    return quantity >= 0",
              "gate.py": "def retry(status):\n    return can_retry(status)",
              "policy.py": "def can_retry(status):\n    return status == 'declined'"}
HEAD_FILES = BASE_FILES | {"limits.py": "def valid_quantity(quantity):\n    return quantity > 0",
                           "gate.py": "def retry(status):\n    return False"}
PATCHES = {"limits.py": "@@ -2 +2 @@\n-    return quantity >= 0\n+    return quantity > 0",
           "gate.py": "@@ -2 +2 @@\n-    return can_retry(status)\n+    return False"}


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1",
                     "isolated PostgreSQL and CPU model required")
class PolicyIntegrationTests(unittest.TestCase):
    def test_cpu_policy(self):
        with isolated_postgres():
            config = DatabaseConfig.from_env()
            migrate(config)
            provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu")
            for sha, sources in ((BASE, BASE_FILES), (HEAD, HEAD_FILES)):
                manifest = dict(external_id=91, owner="fictional", name="billing", sha=sha,
                                files=[dict(path=p, content=s) for p, s in sources.items()])
                report = index_snapshot(config, manifest, provider, baseline_sha=BASE if sha == HEAD else None)
                self.assertTrue(report["ready"])

            failure = {}
            with self.assertRaises(KnowledgeError):
                assemble(request(PATCHES, head="c"*40), config, provider, diagnostics=failure)
            self.assertIn("SNAPSHOT_UNAVAILABLE", failure["availability"]["reason_codes"])
            self.assertEqual(failure["availability"]["affected"][0]["side"], "head")

            for strategy in ("semantic", "hybrid"):
                with self.subTest(strategy=strategy):
                    options = Retrieval(strategy=strategy, top_k=2, seeded=strategy == "hybrid")
                    ctx = assemble(request(PATCHES, criteria=CRITERIA), config, provider, retrieval=options)
                    self.verify_context(ctx)

    def verify_context(self, ctx):
        report = ctx.report
        data = report["availability"]
        self.assertTrue(data["mandatory_complete"])
        self.assertEqual(data["mandatory_selected"], 4)
        changed = {(e["path"], e["side"]): e["ref_id"] for e in report["evidence"] if e["role"] == "changed"}
        old, new = [changed["gate.py", side] for side in ("base", "head")]
        self.assertEqual(ctx.catalog.entries[old].quote.strip(), "return can_retry(status)")
        self.assertEqual(ctx.catalog.entries[new].quote.strip(), "return False")
        self.assertEqual((ctx.catalog.entries[old].revision, ctx.catalog.entries[new].revision), (BASE, HEAD))
        unrelated = data["criteria"][2]["head"]
        self.assertGreater(unrelated["candidate_count"], 0)
        self.assertIn("CANDIDATES_UNASSESSED", unrelated["reason_codes"])
        empty, findings, rejected = engine.validate_persistent(ctx, [])
        self.assertEqual(([c["status"] for c in empty], findings, rejected), (["unknown"]*3, [], 0))

        mock = [dict(criterion=1, status="met", evidence=[changed["limits.py", "head"]],
                     reason="The check excludes zero and negative quantities."),
                dict(criterion=2, status="gap", evidence=[old, new], reason="Retry now always fails.",
                     finding=dict(title="Restore the retry policy call", anchor=new)),
                dict(criterion=3, status="unknown", evidence=[], reason="No tide chart evidence.")]
        diagnostics = {}
        checks, findings, rejected = engine.validate_persistent(ctx, mock, diagnostics=diagnostics)
        self.assertEqual([c["status"] for c in checks], ["met", "gap", "unknown"])
        self.assertEqual((rejected, len(findings), findings[0]["placement"], findings[0]["line"]),
                         (0, 1, "inline", 2))
        self.assertEqual(diagnostics["outcomes"][2]["origin"], "model_unknown")
        self.assertNotIn("can_retry", json.dumps(diagnostics, allow_nan=False))

        searches = []
        for s in report["retrieval"]["searches"]:
            side = data["criteria"][s["criterion"]-1][s["side"]]
            self.assertEqual(side["candidate_count"], len(s["hits"]))
            searches.append(dict(criterion=s["criterion"], side=s["side"], status=side["status"],
                                 ranked=[(h["path"], round(h["score"], 6)) for h in s["hits"]],
                                 selected=side["selected_evidence"], reused=side["reused_lines"],
                                 omitted=side["omitted_lines"]))
        print("cpu_policy", json.dumps(dict(strategy=data["strategy"], scope=data["scope"],
              codes=data["reason_codes"], mandatory=data["mandatory_selected"],
              base=data["verified_base"], head=data["verified_head"], searches=searches,
              budget=report["budget"]["used"], tokens=report["budget"]["local_line_tokens"],
              mock=diagnostics["outcomes"])))
