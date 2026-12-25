"""Real PostgreSQL revision indexing. Network inputs are synthetic and CPU inference is opt-in."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

import httpx

from postgres_fixture import isolated_postgres
from reviewiq import hybrid, semantic
from reviewiq.chunking import Budget
from reviewiq.embed_snapshot import process
from reviewiq.embeddings import EmbeddingError, LocalProvider
from reviewiq.incremental import index_snapshot, main
from reviewiq.knowledge import KnowledgeError, transaction
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig
from test_embeddings import Fake
from test_incremental import github_fixture


BASE = "a"*40
TARGET = "b"*40
QUERY = "When can a failed payment be retried?"


def snapshot(repo, sha, sources):
    return dict(external_id=repo, owner="fictional", name="sample", sha=sha,
                files=[dict(path=path, content=text) for path, text in sources.items()])


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == "1", "isolated Docker tests disabled")
class IndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(isolated_postgres())
        cls.config = DatabaseConfig.from_env()
        migrate(cls.config)

    def test_full_incremental_shifted_chunks_and_repeat(self):
        provider = Fake()
        budget = Budget(3, 3, 0)
        before = snapshot(1, BASE, {"fixed.py": "same", "edited.py": "keep\nold", "removed.py": "moved"})
        after = snapshot(1, TARGET, {"fixed.py": "same", "edited.py": "new\nkeep", "added.py": "moved",
                                     "duplicate.py": "new"})
        base = index_snapshot(self.config, before, provider, budget=budget)
        self.assertEqual((base["mode"], base["generated"], base["chunks_created"]), ("full", 4, 4))
        target = index_snapshot(self.config, after, provider, baseline_sha=BASE.upper(), budget=budget)
        self.assertEqual(target["file_counts"], dict(unchanged=1, added=2, deleted=1, modified=1))
        self.assertEqual(target["changes"]["equivalent_locations"],
                         [dict(previous="removed.py", current="added.py")])
        self.assertEqual((target["chunks"], target["boundaries_reused"], target["chunks_planned"]), (5, 1, 4))
        self.assertEqual((target["reused_from_baseline"], target["reused_within_target"]), (3, 1))
        self.assertEqual((target["generated"], target["inference_calls"], provider.calls), (1, 1, 2))
        self.assertTrue(target["ready"])
        with transaction(self.config) as kb:
            def rows(report):
                return list(kb.index_entries(report["revision_id"], report["strategy"], report["model"]["id"]))
            old, new = rows(base), rows(target)
            self.assertTrue({r["id"] for r in old}.isdisjoint(r["id"] for r in new))
            previous = next(r for r in old if r["content"] == "keep")
            shifted = next(r for r in new if r["content"] == "keep")
            self.assertEqual((previous["start_line"], shifted["start_line"]), (1, 2))
            self.assertEqual(previous["vector"], shifted["vector"])
            self.assertIsNone(kb.file(target["revision_id"], "removed.py"))
        repeat = index_snapshot(self.config, after, provider, baseline_sha=BASE, budget=budget)
        self.assertEqual(repeat["mode"], "already_ready")
        self.assertEqual((repeat["generated"], repeat["chunks_created"], repeat["existing_vectors"]), (0, 0, 5))
        self.assertEqual(provider.calls, 2)
        with transaction(self.config) as kb:
            self.assertEqual(rows(base), old)
            self.assertEqual(rows(target), new)
        with self.assertRaisesRegex(KnowledgeError, "manifest differs"):
            index_snapshot(self.config, dict(after, files=[]), provider, baseline_sha=BASE)

    def test_incompatible_configuration_and_legacy_manifest(self):
        before = snapshot(2, BASE, {"file.py": "same"})
        process(self.config, before, Fake())
        source = snapshot(2, TARGET, {"file.py": "same"})
        result = index_snapshot(self.config, source, Fake(), baseline_sha=BASE)
        self.assertEqual(result["reused_from_baseline"], 1)
        other = Fake()
        other.identity = replace(other.identity, config={"pooling": "changed", "prefix": "other"})
        result = index_snapshot(self.config, source, other, baseline_sha=BASE)
        self.assertEqual((result["baseline_status"], result["generated"], result["reused"]),
                         ("boundaries_only", 1, 0))
        self.assertEqual((result["boundaries_reused"], result["chunks_created"]), (1, 0))
        for provider, budget in ((Fake(), Budget(target=123)), (Fake(), Budget())):
            if budget == Budget():
                provider.identity = replace(provider.identity, tokenizer="other")
            result = index_snapshot(self.config, source, provider, baseline_sha=BASE, budget=budget)
            self.assertEqual(result["baseline_status"], "no_compatible_coverage")
            self.assertEqual((result["mode"], result["reused"], result["generated"]), ("full", 0, 1))
        self.assertTrue(process(self.config, source, Fake())["ready"])

    def test_unknown_cross_repository_and_unsealed_baselines(self):
        data = snapshot(3, TARGET, {"a.py": "same"})
        index_snapshot(self.config, snapshot(4, BASE, {"a.py": "same"}), Fake())
        with transaction(self.config) as kb:
            repo = kb.put_repository(3, "fictional", "sample")
            kb.start_run(kb.put_revision(repo, "c"*40))
        for sha in (BASE, "c"*40, "d"*40):
            with self.assertRaisesRegex(KnowledgeError, "Baseline"):
                index_snapshot(self.config, data, Fake(), baseline_sha=sha)
        with transaction(self.config) as kb:
            self.assertIsNone(kb.revision(repo, TARGET))

    def test_failure_rolls_back_target_and_retry(self):
        before = snapshot(5, BASE, {"a.py": "same"})
        after = snapshot(5, TARGET, {"a.py": "same", "b.py": "new", "c.py": "more"})
        base = index_snapshot(self.config, before, Fake())
        failing = Fake()
        failing.fail_on = 2
        with self.assertRaises(EmbeddingError):
            index_snapshot(self.config, after, failing, baseline_sha=BASE, batch_size=1)
        with transaction(self.config) as kb:
            target = kb.revision(kb.repository(5)["id"], TARGET)
            self.assertTrue(kb.eligible(target["id"]))
            self.assertEqual(kb.embedding_counts(target["id"], base["strategy"], base["model"]["id"]), (0, 0))
        self.assertEqual(semantic.search(self.config, Fake(), 5, BASE, QUERY)["results"][0]["path"], "a.py")
        with self.assertRaisesRegex(KnowledgeError, "coverage"):
            hybrid.search(self.config, Fake(), 5, TARGET, QUERY)
        recovered = index_snapshot(self.config, after, Fake(), baseline_sha=BASE)
        self.assertTrue(recovered["ready"])
        self.assertEqual((recovered["generated"], recovered["reused"]), (2, 1))
        self.assertEqual(recovered["revision_id"], target["id"])

    def test_oversized_line_or_empty_snapshot_never_ready(self):
        budget = Budget(4, 5, 0)
        for repo, files in [(6, {"bad.py": "ok\none two three four"}), (7, {})]:
            data = snapshot(repo, TARGET, files)
            result = index_snapshot(self.config, data, Fake(), budget=budget)
            self.assertFalse(result["ready"])
            self.assertEqual(result["incomplete_reason"], "oversized_lines" if files else "no_chunks")
            repeat = index_snapshot(self.config, data, Fake(), budget=budget)
            self.assertEqual(repeat["generated"], 0)
            self.assertEqual(repeat["existing_vectors"], int(bool(files)))
            for retrieve in (semantic.search, hybrid.search):
                with self.assertRaisesRegex(KnowledgeError, "coverage"):
                    retrieve(self.config, Fake(), repo, TARGET, QUERY, budget=budget)

    def test_invalid_baseline_vector_and_source(self):
        for repo in (8, 9):
            before = snapshot(repo, BASE, {"a.py": "same"})
            base = index_snapshot(self.config, before, Fake())
            with transaction(self.config) as kb:
                file = kb.file(base["revision_id"], "a.py")
                chunk = kb.chunk(file["id"], base["strategy"], 0)
                if repo == 8:
                    kb.conn.execute("UPDATE chunk_embeddings SET embedding='[0,0,0]' WHERE chunk_id=%s",
                                    (chunk["id"],))
                else:
                    kb.conn.execute("UPDATE chunks SET end_line=2 WHERE id=%s", (chunk["id"],))
            with self.assertRaises(KnowledgeError):
                index_snapshot(self.config, dict(before, sha=TARGET), Fake(), baseline_sha=BASE)

    def test_concurrent_target_indexing(self):
        index_snapshot(self.config, snapshot(10, BASE, {"a.py": "keep"}), Fake())
        data = snapshot(10, TARGET, {"a.py": "keep", "b.py": "new"})
        barrier = Barrier(2)

        def write(provider):
            barrier.wait(timeout=10)
            return index_snapshot(self.config, data, provider, baseline_sha=BASE)

        with ThreadPoolExecutor(max_workers=2) as pool:
            reports = list(pool.map(write, [Fake(), Fake()]))
        self.assertTrue(all(r["ready"] for r in reports))
        self.assertEqual({r["mode"] for r in reports}, {"incremental", "already_ready"})
        self.assertEqual(sum(r["inference_calls"] for r in reports), 1)
        self.assertEqual(sum(r["chunks_created"] for r in reports), 2)
        self.assertEqual(len({r["revision_id"] for r in reports}), 1)

    def test_mocked_github_cli_and_local_manifest(self):
        objects = github_fixture({"notes.md": b"skip"})
        output = StringIO()

        def response(request):
            key = request.url.path.removeprefix("/repos/fictional/sample").lstrip("/")
            return httpx.Response(200, json=objects[key])

        client = httpx.Client(transport=httpx.MockTransport(response))
        settings = dict(GITHUB_REPO="fictional/sample", GITHUB_TOKEN="", REVIEWIQ_KB_MODEL_DIR=".",
                        REVIEWIQ_CHUNK_TARGET="384", REVIEWIQ_CHUNK_MAX="512", REVIEWIQ_CHUNK_OVERLAP="64")
        with patch.dict(os.environ, settings), patch("reviewiq.incremental.load_dotenv"), \
                patch("reviewiq.incremental.LocalProvider", return_value=Fake()), \
                patch("reviewiq.incremental.httpx.Client", return_value=client), redirect_stdout(output):
            self.assertEqual(main(["--github", "--repo-id", "72", "--sha", BASE]), 0)
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.json"
                path.write_text(json.dumps(snapshot(72, TARGET, {"src/x.py": "x\n"})), encoding="utf8")
                self.assertEqual(main(["--manifest", str(path), "--baseline", BASE]), 0)
        first, second = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(second["reused_from_baseline"], 1)
        with transaction(self.config) as kb:
            revision = kb.revision(kb.repository(72)["id"], BASE)
            self.assertEqual(revision["metadata"], first["acquisition"])
            self.assertEqual(len(revision["metadata"]["exclusions"]), 3)

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1", "CPU model smoke disabled")
    def test_real_cpu_two_revisions(self):
        provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu")
        policy = "def can_retry_payment(status):\n    return status == 'failed'\n"
        before = {"policy.py": policy, "worker.py": "def dispatch(status):\n    return False\n",
                  "legacy.py": "def manual_retry():\n    return False\n"}
        after = {"policy.py": policy, "worker.py": "def dispatch(status):\n    return can_retry_payment(status)\n",
                 "audit.py": "def record_retry(log):\n    log.write('retry')\n"}
        base = index_snapshot(self.config, snapshot(11, BASE, before), provider)
        data = snapshot(11, TARGET, after)
        target = index_snapshot(self.config, data, provider, baseline_sha=BASE)
        self.assertEqual(base["generated"], 3)
        self.assertEqual(target["file_counts"], dict(unchanged=1, added=1, modified=1, deleted=1))
        self.assertEqual((target["generated"], target["reused_from_baseline"]), (2, 1))
        self.assertEqual(target["model"]["dimensions"], 768)
        rankings = {}
        for sha, files in ((BASE, before), (TARGET, after)):
            for label, retrieve, options in (("semantic", semantic.search, {}),
                                              ("hybrid", hybrid.search, {"seed_path": "policy.py"})):
                report = retrieve(self.config, provider, 11, sha, QUERY, **options)
                self.assertEqual(report["sha"], sha)
                self.assertEqual(report["repository"]["external_id"], 11)
                self.assertEqual({row["path"] for row in report["results"]}, set(files))
                for row in report["results"]:
                    self.assertEqual(row["text"], files[row["path"]].rstrip())
                    self.assertEqual((row["start_line"], row["end_line"]), (1, 2))
                rankings[label + "_" + sha[0]] = [(r["path"], r["chunk_id"]) for r in report["results"]]
        with patch.object(provider, "encode", side_effect=AssertionError("unexpected inference")):
            repeat = index_snapshot(self.config, data, provider, baseline_sha=BASE)
        self.assertEqual((repeat["generated"], repeat["existing_vectors"]), (0, 3))
        fields = ("mode", "ready", "chunks", "boundaries_reused", "reused_from_baseline", "generated",
                  "existing_vectors", "inference_calls", "model_init_seconds", "planning_seconds",
                  "encode_seconds", "storage_and_validation_seconds", "total_seconds")
        metrics = [{key: report[key] for key in fields} for report in (base, target, repeat)]
        print(json.dumps(dict(incremental_cpu=metrics, rankings=rankings)))
