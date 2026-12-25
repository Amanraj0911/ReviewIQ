"""No credentials or live transport. The archive-dependent checks require the local frozen run."""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from benchmark import continuation as c, continuation_audit as audit
from benchmark.correctness.suite import digest, read
from benchmark.screening import runner, spec


class OfflineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exp = spec.Experiment()

    def setUp(self):
        for target in ("socket.socket.connect", "socket.getaddrinfo", "benchmark.screening.runner._gemini_key",
                       "benchmark.screening.runner._network_transport", "benchmark.controlled.evaluation.import_completed"):
            block = patch(target, side_effect=AssertionError("Forbidden during rehearsal"))
            block.start()
            self.addCleanup(block.stop)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class FrozenInputs(OfflineTests):
    def test_exact_ten_bodies_and_original_debit(self):
        rows, costs = c.inventory(self.exp)
        self.assertEqual([(r["position"], r["case"], r["arms"][0]) for r in rows[2:]], [
            (3, "req-002", "E"), (4, "req-002", "A"), (5, "req-009", "A"), (6, "req-009", "E"),
            (7, "req-013", "E"), (8, "req-013", "A"), (9, "supp-01", "A"), (10, "supp-01", "B"),
            (11, "supp-01", "C"), (12, "supp-01", "E")])
        self.assertEqual(len({r["request_sha256"] for r in rows}), 12)
        for body, row in zip(self.exp.bodies, rows, strict=True):
            self.assertEqual(sha256(body).hexdigest(), row["request_sha256"])
            self.assertEqual(row["output_tokens"], 8192)
        self.assertEqual(costs, dict(used_bytes=20534, remaining_bytes=89103, used_usd="0.0471202",
                                     remaining_usd="0.2315309", cumulative_usd="0.2786511", headroom_usd="0.0213489"))
        for index in (0, 1, 12):
            with self.assertRaises(ValueError):
                c.scripted(self.exp, index)

    def test_order_missing_duplicate_foreign_or_malformed_criteria_fail_closed(self):
        build = self.exp.build(self.exp.design["requests"][2])
        rows = c.scripted(self.exp, 2)
        for changed in (rows[::-1], rows[:1], rows[:1]*2, [rows[0], dict(rows[1], criterion=3)],
                        [dict(rows[0], behavior=None), rows[1]], {"value": rows}):
            with self.assertRaises(ValueError):
                c.structured(build, json.dumps(changed))

    def test_modified_wire_cannot_change_queue(self):
        bodies = self.exp.bodies
        with patch.object(self.exp, "bodies", bodies[:2] + (b" ",) + bodies[3:]), self.assertRaises(ValueError):
            c.inventory(self.exp)


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_ARCHIVES") == "1", "requires the original minimum archive")
class PartialRun(OfflineTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plan = c.proposal(cls.exp)
        cls.original = c.reconcile(cls.exp)

    def log(self, folder="trial"):
        return c.Rehearsal(self.exp, self.root/folder, c.mock_pin(self.plan))

    def test_partial_delivery_preserved_and_citations_checked(self):
        original = deepcopy(self.original)
        result = audit.diagnose(self.exp, self.original)
        rows = result["original_assessments"]
        self.assertTrue(all(r["schema_valid"] for r in rows))
        self.assertEqual([(r["proposed"], r["scored"]["actual"]) for r in rows],
                         [("met", "met"), ("gap", "gap"), ("met", "rejected"), ("gap", "gap")])
        self.assertEqual(rows[2]["validation"]["rejection_codes"], [c.REJECTION])
        self.assertEqual(rows[2]["validation"]["status"], "unknown")
        self.assertEqual([r["resolved"] for r in rows], [1, 3, 1, 2])
        self.assertEqual([r["label_hits"] for r in rows], [1, 2, 1, 2])
        for row in rows:
            self.assertEqual(row["missing_by_alternative"], [[("head", "Queue.cs", 2), ("head", "Queue.cs", 3)]])
            self.assertFalse(row["scored"]["evidence"]["complete"])
            self.assertIsNone(row["scored"]["support"])
        probes = result["diagnostic_copies_only"]
        self.assertEqual(probes["only_add_base_to_ac1"][0]["origin"], "accepted")
        self.assertFalse(probes["only_add_base_to_ac1"][0]["evidence"]["complete"])
        self.assertEqual(probes["base_as_counterevidence_only"][0]["rejection_codes"], [c.REJECTION])
        self.assertEqual(probes["remove_base_from_ac2"][1]["rejection_codes"], [c.REJECTION])
        self.assertTrue(all(r["evidence"]["complete"] for r in probes["add_base_and_caller_path"]))
        self.assertEqual(original, self.original)
        c.verify_archive()

    def test_changed_journal_or_observation_refused_before_read(self):
        for name in ("journal.sqlite3", "observations.json"):
            with (patch.dict(c.ARCHIVE, {name: "0"*64}), patch.object(runner, "inspect") as inspect,
                  self.assertRaises(ValueError)):
                c.reconcile(self.exp)
            inspect.assert_not_called()

    def test_uncertain_or_inconsistent_original_refused(self):
        for state in ("reserved", "dispatching", "timeout", "received"):
            report = deepcopy(self.original)
            report["requests"][1]["state"] = state
            with patch.object(runner, "inspect", return_value=report), self.assertRaises(ValueError):
                c.reconcile(self.exp)
        report = deepcopy(self.original)
        report["observations"]["responses"].popitem()
        with patch.object(runner, "inspect", return_value=report), self.assertRaises(ValueError):
            c.reconcile(self.exp)

    def test_approval_separation_and_policy_bound(self):
        plan = self.plan
        self.assertEqual(plan["authorization_sha256"], digest(plan["terms"]))
        self.assertNotEqual(plan["authorization_sha256"], c.ORIGINAL_PIN)
        self.assertEqual(plan["authorized_attempts"], 0)
        self.assertEqual(plan["terms"]["observation_bundle_sha256"], digest(self.original["observations"]))
        for field in ("charged", "amendment", "queue", "archive_sha256", "wait_after_commit_seconds"):
            self.assertNotEqual(plan["authorization_sha256"], digest(dict(plan["terms"], **{field: None})))
        for pin in ("", c.ORIGINAL_PIN, plan["authorization_sha256"]):
            with self.assertRaises(ValueError):
                c.Rehearsal(self.exp, self.root/"unauthorized", pin)
        self.assertFalse((self.root/"unauthorized").exists())

    def test_replay_order_duplicate_and_bytes(self):
        log = self.log()
        for forbidden in (0, 1, 3, 12):
            with self.assertRaises(ValueError):
                log.reserve(forbidden)
        log.reserve(2)
        self.assertEqual(log.spent, Decimal("0.0710358"))
        with self.assertRaises(ValueError):
            log.reserve(2)
        with self.assertRaises(ValueError):
            log.dispatch(2, self.exp.bodies[0])
        log.dispatch(2, self.exp.bodies[2])
        with self.assertRaises(ValueError):
            log.dispatch(2, self.exp.bodies[2])
        with self.assertRaises(FileExistsError):
            self.log()

    def test_over_budget_and_changed_claim_fail_closed(self):
        log = self.log()
        log.spent = Decimal("0.29")
        with self.assertRaises(ValueError):
            log.reserve(2)
        self.assertEqual(len(log.events), 1)
        log.events[0][0].write_bytes(b"{}")  # Disposable rehearsal only.
        with self.assertRaises(ValueError):
            log._verify()

    def test_interruption_before_and_after_handoff(self):
        before = self.log("before")
        before.reserve(2)
        with self.assertRaises(ValueError):
            before.run(lambda request: self.fail())
        with self.assertRaises(FileExistsError):
            self.log("before")
        after = self.log("after")
        calls = []

        def interrupt(request):
            calls.append(request.content)
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            after.run(interrupt)
        self.assertEqual(calls, [self.exp.bodies[2]])
        self.assertEqual(read(after.events[-1][0])["event"], "dispatching")
        self.assertEqual(after.spent, Decimal("0.0710358"))
        with self.assertRaises(ValueError):
            after.run(interrupt)
        with self.assertRaises(FileExistsError):
            self.log("after")

    def test_persistence_failure_cannot_advance(self):
        log = self.log()

        def fail_write(request):
            with patch.object(c.os, "fsync", side_effect=OSError):
                log.finish(2, "received", {})
            self.fail()

        with self.assertRaises(OSError):
            log.run(fail_write)
        self.assertEqual(log.state, "halted")
        self.assertEqual(log.next_index, 2)
        with self.assertRaises(ValueError):
            log.reserve(3)

    def test_provider_envelope_and_integrity_failures_stop_after_one(self):
        invalid = c.scripted(self.exp, 2)
        invalid[0]["evidence"] = ["unissued"]
        wrong_model = c.mock_response(c.scripted(self.exp, 2)).json()
        wrong_model["modelVersion"] = "different"
        cases = [(httpx.Response(429), "http_error"), (httpx.Response(503), "http_error"),
                 (httpx.ReadTimeout("timeout"), "timeout"), (httpx.Response(200, json={}), "invalid"),
                 (httpx.Response(200, json=wrong_model), "invalid"), (c.mock_response(invalid), "rejected")]
        for number, (reply, expected) in enumerate(cases):
            calls = []

            def handler(request):
                calls.append(request.content)
                if isinstance(reply, Exception):
                    raise reply
                return reply

            log = self.log(str(number))
            events = log.run(handler)
            self.assertEqual(calls, [self.exp.bodies[2]])
            self.assertEqual(events[-1]["state"], expected)
            self.assertEqual(log.state, "halted")
            self.assertEqual(log.spent, Decimal("0.0710358"))
            with self.assertRaises(ValueError):
                c.combined(log)

    def test_only_provenance_rejection_permits_next_mock(self):
        log = self.log()
        rows = c.scripted(self.exp, 2)
        ctx = self.exp.build(self.exp.design["requests"][2]).generation.visible
        rows[0]["evidence"] = [ref for ref in rows[0]["evidence"] if ctx.resolve(ref)[0].side == "head"]
        calls = []

        def handler(request):
            calls.append(request.content)
            return c.mock_response(rows) if len(calls) == 1 else httpx.Response(503)

        events = log.run(handler)
        self.assertEqual(calls, list(self.exp.bodies[2:4]))
        returned = [e for e in events if e["event"] == "result"]
        self.assertEqual([e["state"] for e in returned], ["rejected", "http_error"])
        result = returned[0]["result"]
        self.assertEqual(json.loads(result["response"]["text"]), rows)
        build = self.exp.build(self.exp.design["requests"][2])
        obs, validation = c.evaluation.validate(build, c.evaluation.Response(**result["response"]))
        self.assertEqual(validation["outcomes"][0]["rejection_codes"], [c.REJECTION])
        self.assertEqual([a.outcome for a in obs.assessments], ["rejected", "met"])

    def test_combined_rehearsal_preserves_partial_score_and_history(self):
        before = (spec.LIVE/"observations.json").read_bytes()
        mixed = audit.rehearse(self.exp, self.plan)
        self.assertEqual(mixed["virtual_waits_seconds"], [65]+[6]*9)
        self.assertEqual(mixed["historical_attempts"], 2)
        self.assertEqual(mixed["new_external_attempts"], 0)
        self.assertEqual(mixed["simulated_cumulative_usd"], "0.2786511")
        self.assertEqual(mixed["simulated"], [r["request_sha256"] for r in self.plan["terms"]["queue"]])
        self.assertTrue(set(mixed["historical"]).isdisjoint(mixed["simulated"]))
        progress = mixed["scripted_scorer_progress"]
        self.assertEqual((progress["pending"], progress["completed"], progress["incomplete_assessments"]), (0, 11, 1))
        self.assertFalse(progress["complete"])
        self.assertEqual(progress["reused"], 0)
        for arm, case in mixed["original_case"].items():
            self.assertEqual(case, self.original["scores"]["dev"][arm]["cases"]["req-001"])
        self.assertEqual(mixed["original_case"]["E"]["criteria"][0]["actual"], "rejected")
        self.assertEqual(mixed["validation"]["dev"]["E"]["req-013"]["outcomes"][0]["origin"], "model_unknown")
        self.assertEqual(before, (spec.LIVE/"observations.json").read_bytes())
        c.verify_archive()
