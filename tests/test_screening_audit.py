"""Offline regression checks for immutable replay and evidence feasibility."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from benchmark import live_continuation as live
from benchmark.screening import __main__ as screening, audit, runner, spec


class AuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exp = spec.Experiment()
        cls.cases = audit.analyze(cls.exp)["cases"]

    def test_alternatives_are_disjunctive_and_coordinates_are_unique(self):
        def point(line):
            return ("head", "gate.py", line)

        def span(*numbers):
            return SimpleNamespace(points=lambda: {point(n) for n in numbers})

        truth = SimpleNamespace(criterion=1, verdict="met",
                                alternatives=[[span(1, 2), span(2, 3)], [span(4), span(5)]])
        r = audit.alternatives(truth, 2, {point(1), point(4), point(5)}, {point(4)})
        first, second = r["alternatives"]
        self.assertTrue(r["reachable"])
        self.assertEqual(r["minimum"], 2)
        self.assertEqual(first["minimum"], 3)
        self.assertFalse(first["fits_cap"])
        self.assertEqual(first["unavailable"], [point(2), point(3)])
        self.assertEqual(second["visible_uncited"], [point(5)])

    def test_development_has_no_coordinate_contrast(self):
        dev = [x for k, x in self.cases.items() if k.startswith("req-")]
        self.assertEqual(len(dev), 16)
        self.assertEqual(sum(not x["allocation_changes"]["request"] for x in dev), 10)
        self.assertEqual(sum(x["allocation_changes"]["classification_and_refs_only"] for x in dev), 6)
        self.assertFalse(any(x["allocation_changes"]["coordinates"] for x in dev))
        for arm in "AC":
            targets = [t for x in dev for t in x["arms"][arm]["requirements"]]
            self.assertEqual(len(targets), 27)
            self.assertTrue(all(t["reachable"] for t in targets))
            self.assertEqual(sum(t["decisive_truth"] for t in targets), 22)
            self.assertTrue(all(t["alternatives"][0]["visible_uncited"] is None for t in targets))

    def test_supplemental_availability_and_impossible_targets(self):
        expected = {"supp-01": ([4, 5, 7], [3, 4, 3]), "supp-02": ([2, 1], [2, 0]),
                    "supp-03": ([9, 5], [3, 3]), "supp-04": ([5, 1], [2, 0])}
        for key, (sizes, missing) in expected.items():
            case = self.cases[key]
            self.assertTrue(case["allocation_changes"]["coordinates"])
            for arm in "AC":
                rows = case["arms"][arm]["requirements"]
                self.assertEqual([r["minimum"] for r in rows], sizes)
                self.assertEqual([len(r["alternatives"][0]["unavailable"]) for r in rows],
                                 missing if arm == "A" else [0]*len(missing))
                self.assertEqual([r["reachable"] for r in rows],
                                 [n <= 5 and (arm == "C" or m == 0) for n, m in zip(sizes, missing)])

    def test_prepare_is_a_preview_after_a_claim(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/"live"
            archive.mkdir()
            saved = root/"proposal.json"
            saved.write_bytes(b"preserve exactly")
            with (patch.object(screening, "OUT", root), patch.object(screening, "LIVE", archive),
                  patch.object(screening, "Experiment", return_value=self.exp),
                  patch.object(screening.sys, "addaudithook"), patch.object(screening.sys, "argv", ["screening"]),
                  patch.object(runner, "demonstration", side_effect=AssertionError("Unexpected mock run")),
                  patch("builtins.print")):
                screening.main()
            self.assertEqual(saved.read_bytes(), b"preserve exactly")
            self.assertFalse((root/"proposal.md").exists())

    def test_mock_never_prepares_a_proposal_before_a_claim(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (patch.object(screening, "OUT", root), patch.object(screening, "LIVE", root/"absent"),
                  patch.object(screening, "Experiment", return_value=self.exp),
                  patch.object(screening.sys, "addaudithook"), patch.object(screening.sys, "argv", ["screening", "mock"]),
                  patch.object(runner, "demonstration", side_effect=InterruptedError) as demo,
                  self.assertRaises(InterruptedError)):
                screening.main()
            demo.assert_called_once_with(self.exp)
            self.assertEqual(list(root.iterdir()), [])

    def test_terminal_status_cannot_misrepresent_provider_failure(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)/"fixture"
            runner.mock(self.exp, folder, lambda req: httpx.Response(503), spec.Approval(self.exp.pin, 12))
            with closing(sqlite3.connect(folder/"journal.sqlite3")) as db:
                for state in ("received", "rejected", "other"):
                    with db:
                        db.execute("UPDATE requests SET state=?", (state,))
                    with self.assertRaises(ValueError):
                        runner.inspect(self.exp, folder, "scripted")

    def test_changed_or_incomplete_archive_refused_before_replay(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root/"child"
            folder.mkdir()
            journal = folder/"journal.sqlite3"
            journal.write_bytes(b"fixture")
            combined = root/"combined.json"
            combined.write_bytes(b"preserve")
            with (patch.object(live, "OUT", root), patch.object(live, "LIVE", folder),
                  patch.object(live, "inspect", side_effect=AssertionError("Unexpected replay"))):
                with self.assertRaises(ValueError):
                    live.verified_archive(self.exp)
                with patch.object(live, "CHILD_JOURNAL_SHA256", live.sha256(journal.read_bytes()).hexdigest()):
                    with self.assertRaises(ValueError):
                        live.verified_archive(self.exp)
                self.assertEqual(combined.read_bytes(), b"preserve")

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_ARCHIVES") == "1", "requires sealed local observations")
    def test_recorded_replay_keeps_rejected_evidence_and_uncertainty_separate(self):
        report = live.verified_archive(self.exp)
        result = audit.analyze(self.exp, report)
        self.assertEqual(result["observed_requests"], 12)
        payment = result["cases"]["supp-01"]["arms"]
        self.assertEqual(payment["A"]["requirements"][0]["submitted"], [])
        self.assertEqual(payment["A"]["requirements"][0]["proposed"], "unknown")
        self.assertEqual(payment["C"]["requirements"][0]["alternatives"][0]["visible_uncited"],
                         [("head", "Service.cs", 2), ("head", "Service.cs", 3)])
        self.assertFalse(payment["C"]["requirements"][2]["fits_cap"])
        self.assertEqual(report["scores"]["progress"]["completed"], 8)
        self.assertEqual(report["scores"]["progress"]["incomplete_assessments"], 4)
        self.assertIsNone(report["scores"]["development_shortlist"])
