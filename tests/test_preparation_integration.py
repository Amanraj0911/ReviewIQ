"""Real FastAPI, PostgreSQL, pgvector and CPU preparation with in-memory HTTP fixtures."""
from collections import Counter
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

with patch("dotenv.load_dotenv", return_value=False):
    from reviewiq.app import app
from reviewiq.embeddings import LocalProvider
from reviewiq.knowledge import transaction
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig
from postgres_fixture import isolated_postgres
from preparation_fixture import BASE, HEAD, TIP, CRITERIA, Remote, SETTINGS, URL


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1",
                     "isolated database and pinned CPU model required")
class PreparationIntegrationTests(unittest.TestCase):
    def test_cpu_preparation(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, SETTINGS | {"REVIEWIQ_DATA": directory}))
        self.enterContext(isolated_postgres())
        config = DatabaseConfig.from_env()
        migrate(config)
        remote = Remote()
        service = remote.service()
        self.enterContext(patch.object(app.state, "preparation", service))
        client = self.enterContext(TestClient(app))
        generate = self.enterContext(patch("reviewiq.engine.generate", side_effect=AssertionError))
        factory = self.enterContext(patch("reviewiq.preparation.LocalProvider", wraps=LocalProvider))
        original = LocalProvider.encode
        counts = Counter()

        def encode(provider, texts):
            counts["queries" if all(t in CRITERIA for t in texts) else "documents"] += len(texts)
            return original(provider, texts)

        self.enterContext(patch.object(LocalProvider, "encode", encode))
        for i, strategy in enumerate(("semantic", "semantic", "hybrid", "bm25")):
            remote.calls.clear()
            counts.clear()
            body = {"number": 7, "top_k": 2}
            if i:
                body["strategy"] = strategy
            response = client.post(URL, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual((data["target_tip"], data["comparison_base"], data["head"]), (TIP, BASE, HEAD))
            self.assertEqual(data["retrieval"]["strategy"], strategy)
            self.assertTrue(data["mandatory_complete"])
            self.assertEqual(data["availability"]["mandatory_selected"], 4)
            self.assertEqual(data["model"], "reused" if i else "initialized")
            self.assertEqual(len(data["criteria"]), 3)
            for secret in ("synthetic-private", "private description", "return False", "can_retry",
                           "ref_id", "quote", "checks", "findings", config.password):
                self.assertNotIn(secret, response.text)
            expected = 0 if strategy == "bm25" else 3
            self.assertEqual((data["retrieval"]["query_encodings"], counts["queries"]), (expected, expected))
            if expected:
                self.assertEqual(data["status"], "prepared")
                self.assertEqual(data["availability"]["criteria"][2]["head"]["candidate_count"], 2)
            base, head = [data["indexing"][side] for side in ("base", "head")]
            self.assertTrue(base["ready"] and head["ready"])
            if not i:
                self.assertEqual((base["mode"], head["mode"]), ("full", "incremental"))
                self.assertEqual((base["generated"], head["generated"], head["reused_from_baseline"]), (4, 2, 2))
                self.assertEqual(counts["documents"], 6)
            else:
                for row in (base, head):
                    self.assertTrue(row["source_reused"])
                    self.assertEqual((row["mode"], row["generated"], row["existing_vectors"]),
                                     ("already_ready", 0, 4))
                self.assertEqual(counts["documents"], 0)
                self.assertFalse(any(k.startswith("git/") or not k for k in remote.calls))
            calls = Counter(k.split("/")[1] for k in remote.calls if k.startswith("git/"))
            print("cpu_preparation", json.dumps(dict(run=i, git_objects=calls, requests=len(remote.calls),
                  encoded=counts, loads=factory.call_count, response=data if not i else
                  {k:data[k] for k in ("timings_ms", "status", "model", "retrieval", "warnings")})))
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(client.get("/api/reviews").json(), [])
        generate.assert_not_called()

        # Leave vectors in place, remove just the head readiness marker, then repair through the endpoint.
        with transaction(config) as kb:
            rev = kb.revision(kb.repository(72)["id"], HEAD)
            kb.conn.execute("DELETE FROM embedding_coverage WHERE revision_id=%s", (rev["id"],))
        remote.calls.clear()
        counts.clear()
        repaired = client.post(URL, json={"number": 7}).json()
        head = repaired["indexing"]["head"]
        self.assertTrue(head["source_reused"] and head["ready"])
        self.assertEqual((head["existing_vectors"], head["generated"], counts["documents"]), (4, 0, 0))
        self.assertFalse(any(k.startswith("git/") for k in remote.calls))
        self.assertEqual(factory.call_count, 1)
        generate.assert_not_called()
