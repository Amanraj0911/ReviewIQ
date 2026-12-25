"""Real CPU runner on its own Docker project. No network providers."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmark.persistent import __main__ as runner
from benchmark.persistent.suite import ARMS, load


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_ALL_SPLITS") == "1", "includes held-out retrieval evaluation")
@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == os.getenv("REVIEWIQ_TEST_MODEL_CPU") == "1",
                     "requires isolated Docker and pinned CPU model")
class PersistentBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(TemporaryDirectory()))
        out = root / "sample"
        with patch.object(runner, "OUTPUT", root):
            runner.main(["--out", str(out), "--split", "heldout", "--repeats", "1", "--indexing"])
            replay = root / "replay"
            runner.main(["--out", str(replay), "--rescore", str(out / "observations.json")])
        cls.raw = json.loads((out / "observations.json").read_text(encoding="utf8"))
        cls.summary = json.loads((out / "summary.json").read_text(encoding="utf8"))
        cls.out, cls.replay = out, replay

    def test_output_and_offline_replay(self):
        for name in ("summary.json", "summary.md"):
            self.assertEqual((self.out / name).read_bytes(), (self.replay / name).read_bytes())
        self.assertEqual(self.raw["model"]["config"]["device"], "cpu")
        self.assertEqual(self.raw["model"]["dimensions"], 768)
        self.assertNotIn("password", json.dumps(self.raw).lower())
        self.assertNotIn("export function", json.dumps(self.raw))
        self.assertEqual(len(self.raw["corpora"]), 4)

    def test_all_branches_and_seeds(self):
        arms = self.summary["results"]["heldout"]
        self.assertEqual(set(arms), set(ARMS))
        for name, result in arms.items():
            self.assertEqual(set(result["quality"]), {"1", "3", "5", "10"})
            self.assertEqual(result["quality"]["5"]["positives"], 16)
            self.assertEqual(result["quality"]["5"]["absent"]["n"], 2)
            self.assertEqual(result["milliseconds"]["total"]["n"], 18)
            self.assertGreater(result["quality"]["10"]["macro"]["recall"], 0)
            for key, q in load().cases("heldout").items():
                row = self.raw["observations"]["heldout"][name][key]
                self.assertEqual(row["seed"], q.seed if name.endswith("-seeded") else None)
                self.assertEqual((row["sha"], row["external_id"]), (q.sha, q.external_id))

    def test_revision_and_overlap(self):
        rows = self.raw["observations"]["heldout"]
        self.assertIn("legacy.js", {h["path"] for h in rows["bm25"]["ledger-6"]["hits"]})
        for arm in rows.values():
            self.assertNotIn("legacy.js", {h["path"] for h in arm["ledger-7"]["hits"]})
        self.assertGreater(self.raw["corpora"]["library-head"]["chunks"],
                           self.raw["corpora"]["library-head"]["files"])

    def test_equivalent_writes(self):
        self.assertEqual(len(self.raw["indexing"]), 4)
        for name, samples in self.raw["indexing"].items():
            row, = samples
            self.assertLessEqual(row["max_vector_error"], 1e-5)
            self.assertLessEqual(row["max_score_error"], 1e-5)
            self.assertEqual(row["full"]["repeat_calls"], 0)
            self.assertEqual(row["incremental"]["repeat_calls"], 0)
            self.assertGreater(row["incremental"]["reused_from_baseline"], 0)
            self.assertLess(row["incremental"]["generated"], row["full"]["generated"])
            if name.startswith("ledger"):
                self.assertEqual(row["changes"], dict(unchanged=13, modified=6, added=1, deleted=1))
