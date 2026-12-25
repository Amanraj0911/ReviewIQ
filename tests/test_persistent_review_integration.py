"""Real preparation, outgoing request, validation and SQLite. All provider HTTP is mocked."""
from collections import Counter
import json
import os
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

with patch("dotenv.load_dotenv", return_value=False):
    from reviewiq.app import app
from reviewiq import store
from reviewiq.embeddings import LocalProvider
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig
from postgres_fixture import isolated_postgres
from preparation_fixture import BASE, HEAD, TIP, CRITERIA, SETTINGS
from persistent_fixture import AI, GenerationRemote, URL


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1",
                     "isolated database and CPU model required")
class PersistentIntegrationTests(unittest.TestCase):
    def test_persistent_cpu(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, SETTINGS | AI | {"REVIEWIQ_DATA":root}))
        self.enterContext(isolated_postgres())
        migrate(DatabaseConfig.from_env())
        remote = GenerationRemote()
        self.enterContext(patch.object(app.state, "preparation", remote.service()))
        client = self.enterContext(TestClient(app))
        factory = self.enterContext(patch("reviewiq.preparation.LocalProvider", wraps=LocalProvider))
        original_encode, original_save = LocalProvider.encode, store.remember
        inputs, saves = Counter(), []

        def encode(provider, texts):
            inputs["queries" if all(t in CRITERIA for t in texts) else "documents"] += len(texts)
            return original_encode(provider, texts)

        def save(report):
            start = perf_counter()
            original_save(report)
            saves.append(round(1000 * (perf_counter() - start), 3))

        self.enterContext(patch.object(LocalProvider, "encode", encode))
        self.enterContext(patch.object(store, "remember", save))
        ids = set()
        for index, strategy in enumerate(("semantic", "hybrid"), 1):
            inputs.clear()
            remote.calls.clear()
            response = client.post(URL, json=dict(number=7, strategy=strategy, top_k=2, use_ai=True))
            self.assertEqual(response.status_code, 200, response.text)
            report = response.json()
            self.assertEqual((report["status"], report["retrieval"]), ("completed", strategy))
            self.assertEqual((report["target_tip"], report["base"], report["head"]), (TIP, BASE, HEAD))
            self.assertEqual([c["status"] for c in report["checks"]], ["met", "gap", "unknown"])
            finding, = report["findings"]
            self.assertEqual((finding["placement"], finding["path"], finding["line"]), ("inline", "gate.py", 2))
            removed, added = report["checks"][1]["evidence"]
            self.assertEqual((removed["revision"], removed["quote"].strip()), (BASE, "return can_retry(status)"))
            self.assertEqual((added["revision"], added["quote"].strip()), (HEAD, "return False"))
            self.assertEqual(finding["anchor_id"], added["ref_id"])
            diag = report["diagnostics"]
            body = remote.payloads[-1]
            prompt = body["contents"][0]["parts"][0]["text"]
            payload = remote.data[-1]
            self.assertEqual(diag["prompt_version"], "review-v5-persistent")
            self.assertEqual(payload["version"], diag["prompt_version"])
            self.assertEqual(payload["ticket"]["criteria"][2]["text"], CRITERIA[2])
            self.assertEqual(diag["prompt_budget"]["request_bytes"], remote.request_sizes[-1])
            self.assertEqual(diag["prompt_budget"]["prompt_bytes"], len(prompt.encode()))
            self.assertEqual(diag["availability"]["mandatory_selected"], 4)
            visible = {r["ref_id"] for r in payload["evidence"] if "ref_id" in r}
            self.assertEqual(len(visible), diag["catalog_size"])
            self.assertTrue(all(e["ref_id"] in visible for c in report["checks"] for e in c["evidence"]))
            self.assertFalse(ids & visible)
            ids.update(visible)
            self.assertEqual(len(remote.payloads), index)
            self.assertEqual((factory.call_count, inputs["queries"], inputs["documents"]), (1, 3, 6 if index==1 else 0))
            if index == 2:
                self.assertFalse(any(k.startswith("git/") for k in remote.calls))
            self.assertEqual(len(saves), index)
            before = list(remote.calls)
            self.assertEqual(client.get("/api/reviews/" + report["id"]).json(), report)
            self.assertEqual(len(client.get("/api/reviews").json()), index)
            self.assertEqual(remote.calls, before)
            self.assertEqual(len(remote.payloads), index)
            print("persistent_cpu", json.dumps(dict(strategy=strategy, version=diag["prompt_version"],
                  budget=diag["prompt_budget"], refs=len(visible), encoded=inputs, loads=factory.call_count,
                  requests=len(remote.payloads), prep_ms=report["timings_ms"]["preparation"]["total"],
                  validation_ms=report["timings_ms"]["validation"], persistence_ms=saves[-1],
                  outcomes=diag["outcomes"], changed=[r for r in payload["evidence"] if r["role"]=="changed"])))
