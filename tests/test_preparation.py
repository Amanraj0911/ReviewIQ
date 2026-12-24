"""Offline service and HTTP regressions with real PR parsing and evidence assembly."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

with patch("dotenv.load_dotenv", return_value=False):
    from reviewiq.app import app
from reviewiq import engine, preparation
from reviewiq.embeddings import EmbeddingError
from reviewiq.knowledge import KnowledgeError
from reviewiq.postgres import DatabaseUnavailable
from reviewiq.preparation import PrepareRequest, PreparationError
from preparation_fixture import BASE, HEAD, TIP, BASE_FILES, HEAD_FILES, CRITERIA, Remote, SETTINGS, URL
from test_embeddings import Fake


def search(config, provider, pr, sha, text, options, seed):
    if options.strategy != "bm25":
        provider.encode([text])
    model = provider.identity
    result = dict(path="policy.py", text=HEAD_FILES["policy.py"], start_line=1, end_line=2,
                  rank=1, similarity=.25, fused_score=.03, branches=dict(lexical=dict(score=1.2)))
    return dict(repository=dict(provider="github", external_id=72, owner="fictional", name="sample"),
                sha=sha, strategy=options.chunking.strategy(model.tokenizer),
                model=dict(name=model.name, version=model.revision, dimensions=model.dimensions),
                results=[result])


def stored(config, pr, sha, provider, budget):
    return (dict(sha=sha, files=[{}]*4), dict(exclusions=[]), (4, 4) if provider else None)


class Harness(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        env = SETTINGS | dict(REVIEWIQ_KB_MODEL_DIR="synthetic", REVIEWIQ_PG_PASSWORD="mock-password",
                              REVIEWIQ_DATA=root)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.remote = Remote()
        self.service = self.remote.service()
        self.generate = self.enterContext(patch("reviewiq.engine.generate", side_effect=AssertionError))
        self.addCleanup(self.generate.assert_not_called)
        self.factory = self.enterContext(patch("reviewiq.preparation.LocalProvider", return_value=Fake()))
        self.stored_original = preparation._stored
        self.stored = self.enterContext(patch("reviewiq.preparation._stored", side_effect=stored))
        self.sources = dict(base=BASE_FILES.copy(), head=HEAD_FILES.copy())
        self.enterContext(patch("reviewiq.review_context._snapshots", return_value=self.sources))
        self.search = self.enterContext(patch("reviewiq.context_retrieval._search", side_effect=search))
        self.index = self.enterContext(patch("reviewiq.incremental.index_snapshot", side_effect=AssertionError))

    def run_service(self, **options):
        return self.service.prepare(PrepareRequest(number=7, **options))


class ServiceTests(Harness):
    def test_merge_base_and_mandatory_removed_call_survive_retrieval_miss(self):
        result = self.run_service()
        data, ctx = result.summary, result.context
        self.assertEqual((data["target_tip"], ctx.pr.base, ctx.pr.head), (TIP, BASE, HEAD))
        self.assertEqual(ctx.pr.criteria, CRITERIA)
        self.assertEqual([c.args[2] for c in self.stored.call_args_list], [BASE, HEAD])
        self.assertEqual(data["retrieval"], dict(strategy="semantic", top_k=5, query_encodings=3))
        self.assertEqual(data["status"], "prepared")
        lines = [line for line in ctx.catalog.entries.values() if line.path == "gate.py" and line.line == 2]
        self.assertEqual([(l.revision, l.quote.strip()) for l in lines],
                         [(BASE, "return can_retry(status)"), (HEAD, "return False")])
        self.assertEqual(data["availability"]["mandatory_selected"], 4)
        self.assertEqual(len(data["availability"]["criteria"]), 3)
        self.assertFalse(any(p.startswith("git/") for p in self.remote.calls))
        self.index.assert_not_called()

    def test_initial_and_incremental_indexing(self):
        self.stored.side_effect = None
        self.stored.return_value = None
        self.index.side_effect = [dict(mode="full", ready=True, generated=4),
                                  dict(mode="incremental", ready=True, generated=2, reused_from_baseline=2)]
        data = self.run_service().summary
        first, second = self.index.call_args_list
        self.assertEqual([c.args[1]["sha"] for c in (first, second)], [BASE, HEAD])
        self.assertIsNone(first.kwargs["baseline_sha"])
        self.assertEqual(second.kwargs["baseline_sha"], BASE)
        self.assertEqual(first.kwargs["metadata"]["scope"], "github-source-v1")
        self.assertEqual(data["indexing"]["head"]["reused_from_baseline"], 2)
        self.assertEqual(sum(k.startswith("git/blobs/") for k in self.remote.calls), 8)

    def test_incomplete_or_incompatible_coverage_reuses_only_source(self):
        self.stored.side_effect = lambda *args: (*stored(*args)[:2], None)
        self.index.side_effect = lambda *a, **k: dict(ready=False, mode="full", incomplete_reason="oversized_lines")
        self.search.side_effect = KnowledgeError("Incomplete embedding coverage for this revision, strategy and model.")
        data = self.run_service().summary
        self.assertTrue(data["mandatory_complete"])
        self.assertTrue(data["indexing"]["head"]["source_reused"])
        self.assertFalse(data["indexing"]["head"]["ready"])
        self.assertIn("INCOMPLETE_COVERAGE", data["warnings"])
        self.assertEqual(data["status"], "degraded")
        self.assertFalse(any(p.startswith("git/") for p in self.remote.calls))

    def test_concurrent_preparations_share_model_only(self):
        self.assertFalse(self.factory.called)
        barrier = Barrier(4)
        def worker(i):
            barrier.wait(timeout=10)
            return self.run_service(top_k=i)
        with ThreadPoolExecutor(max_workers=4) as pool:
            runs = list(pool.map(worker, range(1, 5)))
        self.factory.assert_called_once()
        self.assertEqual(len({r.context.catalog.review_id for r in runs}), 4)
        self.assertEqual([r.summary["retrieval"]["top_k"] for r in runs], [1, 2, 3, 4])
        ref = next(k for k, v in runs[0].context.catalog.entries.items() if v.kind == "add")
        raw = [dict(criterion=1, status="met", evidence=[ref], reason="Synthetic")]
        self.assertEqual(engine.validate_persistent(runs[0].context, raw)[2], 0)
        self.assertEqual(engine.validate_persistent(runs[1].context, raw)[2], 1)

    def test_identical_queries_cached_only_within_preparation(self):
        self.remote.ticket["fields"]["description"] = "Acceptance criteria:\nRepeat\nRepeat"
        for i in range(2):
            data = self.run_service().summary
            self.assertEqual(data["retrieval"]["query_encodings"], 1)
        self.assertEqual(self.factory.return_value.calls, 2)
        self.factory.assert_called_once()
        with patch.dict(os.environ, REVIEWIQ_EMBED_BATCH="2"):
            self.run_service()
        self.assertEqual(self.factory.call_count, 2)

    def test_failed_initialization_retry_with_sealed_source(self):
        self.factory.side_effect = [EmbeddingError("hidden"), Fake()]
        first = self.run_service().summary
        self.assertEqual((first["status"], first["model"]), ("degraded", "unavailable"))
        self.assertTrue(first["mandatory_complete"])
        self.assertIn("PROVIDER_UNAVAILABLE", first["warnings"])
        self.assertEqual(self.run_service().summary["status"], "prepared")
        self.assertEqual(self.factory.call_count, 2)

    def test_unavailable_model_and_missing_source(self):
        self.factory.side_effect = EmbeddingError("private")
        self.stored.side_effect = None
        self.stored.return_value = None
        with self.assertRaises(PreparationError) as failure:
            self.run_service()
        self.assertEqual(failure.exception.body["code"], "MODEL_UNAVAILABLE")
        self.index.assert_not_called()

    def test_preexisting_explicit_manifest_is_not_github_provenance(self):
        with patch("reviewiq.preparation.transaction") as tx:
            kb = tx.return_value.__enter__.return_value
            kb.repository.return_value = dict(id=1, provider="github", external_id=72, owner="fictional", name="sample")
            kb.revision.return_value = dict(repository_id=1, sha=BASE, status="complete", metadata={})
            self.stored.side_effect = self.stored_original
            with self.assertRaises(PreparationError) as error:
                self.run_service()
            self.assertEqual(error.exception.body["code"], "SNAPSHOT_CONFLICT")
            kb.sealed_sources.assert_not_called()

    def test_other_model_cannot_claim_ready_vectors(self):
        with patch("reviewiq.preparation.transaction") as tx:
            kb = tx.return_value.__enter__.return_value
            kb.repository.return_value = dict(id=1, provider="github", external_id=72, owner="fictional", name="sample")
            kb.revision.side_effect = lambda repo, sha: dict(id=2, repository_id=repo, sha=sha, status="complete",
                    metadata=dict(scope="github-source-v1", tree_sha="f"*40, exclusions=[]))
            kb.sealed_sources.return_value = BASE_FILES
            kb.model.return_value = None
            self.stored.side_effect = self.stored_original
            self.index.side_effect = lambda *a, **k: dict(mode="full", ready=True, generated=4)
            data = self.run_service().summary
            kb.embedding_ready.assert_not_called()
            self.assertEqual(self.index.call_count, 2)
            self.assertEqual(data["indexing"]["head"]["existing_vectors"], 0)
            self.assertFalse(any(p.startswith("git/") for p in self.remote.calls))


class EndpointTests(Harness):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(app.state, "preparation", self.service))
        self.client = self.enterContext(TestClient(app))

    def post(self, status=200, **options):
        response = self.client.post(URL, json={"number": 7} | options)
        self.assertEqual(response.status_code, status, response.text)
        for private in ("synthetic-private", "mock-password", "private description", "return False",
                        "can_retry", "ref_id", "secret-field", "Authorization"):
            self.assertNotIn(private, response.text)
        return response.json()

    def test_preparation_display_fields_do_not_publish_source_or_citations(self):
        data = self.post()
        self.assertEqual((data["title"], data["branch"], data["target"]),
                         ("PAY-7 Update retry", "fix", "main"))
        self.assertEqual(set(data["changed_paths"]), {"limits.py", "gate.py"})
        self.assertEqual({(s["side"], s["revision"]) for s in data["source_ranges"]},
                         {("base", BASE), ("head", HEAD)})
        for item in data["source_ranges"]:
            self.assertEqual(set(item), {"side", "path", "revision", "start", "end"})
            self.assertGreaterEqual(item["end"], item["start"])
        self.assertEqual(self.client.get("/api/reviews").json(), [])

    def test_opt_in_strategies_and_history_compatibility(self):
        original = self.client.post("/api/reviews", json={"source":"fixed"}).json()
        self.factory.assert_not_called()
        for strategy in ("hybrid", "bm25", "semantic"):
            data = self.post(strategy=strategy, top_k=4)
            self.assertEqual(data["retrieval"]["strategy"], strategy)
            self.assertEqual(data["retrieval"]["query_encodings"], 0 if strategy == "bm25" else 3)
            self.assertEqual(self.search.call_args.args[5].strategy, strategy)
            self.assertFalse({"catalog", "checks", "findings", "evidence", "id"} & data.keys())
        self.assertEqual(len(self.client.get("/api/reviews").json()), 1)
        url = "/api/reviews/" + original["id"]
        self.assertEqual(self.client.get(url).json(), original)
        self.assertEqual(self.client.post(url + "/latest", json={}).status_code, 409)

    def test_rejects_untrusted_fields_bad_limits_and_wrong_origins(self):
        for bad in (dict(number=0), dict(number=True), dict(number="7"), dict(source="manual"),
                    dict(strategy="auto"), dict(top_k=51), dict(top_k=0), dict(top_k=True),
                    dict(catalog={}), dict(head=HEAD), dict(repository_id=72), dict(mandatory_complete=True),
                    dict(use_ai=True), {"secret-field": "synthetic-private"}):
            self.assertEqual(self.post(422, **bad)["code"], "INVALID_REQUEST")
        self.assertEqual(self.client.post(URL, headers={"origin":"https://wrong.invalid"}, json={}).status_code, 403)
        self.assertEqual(self.remote.calls, [])

    def test_github_latest_stays_on_original_review_path(self):
        first = dict(source="github", number=7, use_context=False)
        with patch("reviewiq.app.httpx.Client", return_value=self.service.client_factory()):
            original = self.client.post("/api/reviews", json=first).json()
        self.assertEqual(original["retrieval"], "Off")
        self.assertEqual(self.post()["comparison_base"], BASE)
        saved = "/api/reviews/" + original["id"]
        with patch("reviewiq.app.httpx.Client", return_value=self.service.client_factory()):
            fresh = self.client.post(saved + "/latest", json={}).json()
        self.assertNotEqual(original["id"], fresh["id"])
        self.assertEqual(fresh["retrieval"], "Off")
        self.assertEqual(self.client.get(saved).json(), original)
        self.assertEqual(len(self.client.get("/api/reviews").json()), 2)
        self.assertEqual(self.stored.call_count, 2)

    def test_moved_head_during_import_or_after_assembly(self):
        for step in (2, 3):
            self.remote.calls.clear()
            self.remote.move_at = step
            self.assertEqual(self.post(409)["code"], "REVISION_CONFLICT")
            self.assertEqual(self.search.call_count, 0 if step == 2 else 6)
        self.assertEqual(self.client.get("/api/reviews").json(), [])

    def test_forks_mismatched_repo_pr_identity_and_short_sha(self):
        initial = deepcopy(self.remote.meta)
        for side, value in (("head", None), ("head", dict(id=17, full_name="fictional/sample")),
                            ("base", dict(id=72, full_name="other/sample"))):
            self.remote.meta.update(deepcopy(initial))
            self.remote.meta[side]["repo"] = value
            self.assertEqual(self.post(409)["code"], "REPOSITORY_MISMATCH")
        self.remote.meta.update(initial)
        self.remote.meta["number"] = 8
        self.assertEqual(self.post(409)["code"], "REVISION_CONFLICT")
        self.remote.meta["number"] = 7
        self.remote.meta["base"]["sha"] = "main"
        self.assertEqual(self.post(409)["code"], "REVISION_CONFLICT")
        self.stored.assert_not_called()

    def test_wrong_comparison_or_stale_patch(self):
        for field in ("base_commit", "merge_base_commit"):
            with patch.dict(self.remote.compare, {field:dict(sha=HEAD)}):
                self.assertEqual(self.post(409)["code"], "REVISION_CONFLICT")
        with patch.dict(self.remote.compare, commits=[dict(sha=BASE)]):
            self.assertEqual(self.post(409)["code"], "REVISION_CONFLICT")
        self.remote.changes[0]["patch"] = self.remote.changes[0]["patch"].replace(">= 0", ">= 5")
        data = self.post(409)
        self.assertEqual(data["code"], "EVIDENCE_CONFLICT")
        self.assertIn("INVALID_PROVENANCE", data["availability"]["reason_codes"])

    def test_invalid_or_missing_provider_data(self):
        for endpoint in ("pulls/7", "issue"):
            with patch.dict(self.remote.resources, {endpoint:404}):
                self.assertEqual(self.post(502)["provider_error"]["status"], 404)
        with patch.dict(self.remote.ticket, key="PAY-8"):
            self.assertEqual(self.post(422)["code"], "INVALID_INPUTS")
        self.remote.changes[0]["additions"] = 2
        self.assertEqual(self.post(422)["code"], "INVALID_INPUTS")
        self.factory.assert_not_called()

    def test_configuration_and_database_errors(self):
        for key in ("JIRA_SITE", "GITHUB_REPO"):
            with patch.dict(os.environ, {key:""}):
                self.assertEqual(self.post(422)["code"], "INPUT_CONFIGURATION")
        with patch.dict(os.environ, REVIEWIQ_PG_PASSWORD=""):
            self.assertEqual(self.post(503)["code"], "DATABASE_CONFIGURATION")
        self.stored.side_effect = DatabaseUnavailable("mock-password")
        self.assertEqual(self.post(503)["code"], "DATABASE_UNAVAILABLE")

    def test_incomplete_repository_and_failed_index_do_not_issue_context(self):
        self.stored.side_effect = None
        self.stored.return_value = None
        tree = next(v for k,v in self.remote.resources.items() if k.startswith("git/trees/"))
        with patch.dict(tree, truncated=True):
            self.assertEqual(self.post(502)["code"], "ACQUISITION_FAILED")
        self.index.side_effect = KnowledgeError("synthetic-private")
        self.assertEqual(self.post(409)["code"], "INDEX_CONFLICT")
        self.search.assert_not_called()

    def test_support_failure_retains_mandatory(self):
        self.search.side_effect = DatabaseUnavailable("mock-password")
        data = self.post(strategy="hybrid")
        self.assertEqual(data["status"], "degraded")
        self.assertIn("DATABASE_UNAVAILABLE", data["warnings"])
        self.assertEqual(data["availability"]["mandatory_selected"], 4)
        self.assertEqual(data["retrieval"]["strategy"], "hybrid")
        self.assertEqual(self.search.call_count, 6)

    def test_budget_exhaustion_blocks_complete_status(self):
        long_line = "x"*3600
        self.sources["head"]["gate.py"] = "def retry(status):\n" + long_line
        self.remote.changes[1]["patch"] = "@@ -2 +2 @@\n-    return can_retry(status)\n+" + long_line
        data = self.post()
        self.assertFalse(data["mandatory_complete"])
        self.assertEqual(data["status"], "incomplete")
        self.assertIn("BUDGET_EXHAUSTED", data["warnings"])
        self.assertEqual(data["availability"]["affected"][0]["limit"], "line_length")
        self.search.assert_not_called()
