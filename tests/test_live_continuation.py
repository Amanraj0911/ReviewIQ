"""Test child transactions, pacing and scoring using temporary claims and mock HTTP only."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from benchmark import continuation as c, live_continuation as live
from benchmark.screening import runner, spec


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_ARCHIVES") == "1", "requires the original continuation archive")
class ChildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exp = spec.Experiment()
        cls.approval = live.Consent(c.CHILD, live.PIN, live.POLICY, 10)
        cls.terms = live.verify(cls.exp)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.claim = self.root/"fixed"
        self.waits = []
        self.clock = 0
        self.calls = []
        for target in ("socket.socket.connect", "socket.getaddrinfo", "benchmark.controlled.evaluation.import_completed"):
            self.start(patch(target, side_effect=AssertionError("Offline only")))
        self.start(patch.object(live, "LIVE", self.claim))
        self.start(patch.object(live, "print", create=True))
        self.start(patch.object(live, "perf_counter_ns", side_effect=lambda: self.clock))
        self.start(patch.object(live, "sleep", side_effect=self.wait))
        self.key = self.start(patch.object(runner, "_gemini_key", return_value="mock-test-key"))
        self.channel = self.start(patch.object(runner, "_network_transport",
                                               side_effect=lambda: httpx.MockTransport(self.respond)))

    def start(self, replacement):
        self.addCleanup(replacement.stop)
        return replacement.start()

    def wait(self, delay):
        self.waits.append(delay)
        self.clock += delay * 10**9

    def respond(self, request):
        index = len(self.calls)+2
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), spec.URL)
        self.assertEqual(request.content, self.exp.bodies[index])
        self.assertEqual(request.headers["x-goog-api-key"], "mock-test-key")
        self.calls.append(request.content)
        return c.mock_response(c.scripted(self.exp, index))

    def child(self):
        return live.Child(self.exp, self.claim, self.approval, scripted=False)

    def inspect(self):
        return live.inspect(self.exp, self.claim)

    def test_wrong_authorizations_and_claim_destination_fail_before_credentials(self):
        for change in (dict(experiment=spec.EXPERIMENT), dict(fingerprint=c.ORIGINAL_PIN),
                       dict(fingerprint=""), dict(amendment="anything"), dict(attempts=12), dict(attempts=9)):
            with self.assertRaises(ValueError):
                live.Child(self.exp, self.claim, replace(self.approval, **change), scripted=False)
        with self.assertRaises(ValueError):
            live.Child(self.exp, self.root/"alternate", self.approval, scripted=False)
        with self.assertRaises(ValueError):
            live.Child(self.exp, self.claim, self.approval, scripted=True)
        self.assertFalse(self.claim.exists())
        self.key.assert_not_called()
        self.channel.assert_not_called()

    def test_changed_policy_or_parent_and_altered_terms_block(self):
        with patch.dict(c.AMENDMENT, id="other"), self.assertRaises(ValueError):
            self.child()
        with patch.dict(c.ARCHIVE, {"journal.sqlite3": "0"*64}), self.assertRaises(ValueError):
            self.child()
        changed = deepcopy(c.proposal(self.exp))
        changed["terms"]["queue"].reverse()
        with patch.object(live, "read", return_value=changed), self.assertRaises(ValueError):
            self.child()
        self.assertFalse(self.claim.exists())
        log = self.child()
        log.terms["initial_idle_seconds"] = 0
        with self.assertRaises(ValueError):
            live._drive(log)
        self.key.assert_not_called()

    def test_exclusive_even_on_empty_claim(self):
        self.claim.mkdir()
        with self.assertRaises(FileExistsError):
            self.child()
        self.key.assert_not_called()

    def test_prevent_early_reservation_and_wrong_position(self):
        log = self.child()
        self.wait(64)
        with self.assertRaises(ValueError):
            log.reserve(2)
        self.assertEqual(log.snapshot, [])
        for index in (0, 1, 3, 12):
            other = live.Child(self.exp, self.root/str(index), None, scripted=True)
            with self.assertRaises(ValueError):
                other.reserve(index)
            self.assertEqual(other.snapshot, [])

    def test_reservation_and_ambiguous_handoff_cannot_restart(self):
        log = self.child()
        self.wait(65)
        log.reserve(2)
        before = self.inspect()
        self.assertEqual(before["cumulative_attempts"], 2)
        self.assertEqual(before["cumulative_reserved_usd"], "0.0710358")
        self.assertEqual(before["requests"][-1]["state"], "reserved")
        with self.assertRaises(ValueError):
            log.reserve(2)
        with self.assertRaises(ValueError):
            log.dispatch(2, self.exp.bodies[0])
        log.dispatch(2, self.exp.bodies[2])
        after = self.inspect()
        self.assertEqual(after["cumulative_attempts"], 3)
        self.assertEqual(after["requests"][-1]["state"], "dispatching")
        self.assertEqual(after["scores"]["progress"]["ambiguous_or_interrupted"], 1)
        with self.assertRaises(ValueError):
            log.dispatch(2, self.exp.bodies[2])
        with self.assertRaises(ValueError):
            live._drive(log)
        with self.assertRaises(FileExistsError):
            self.child()
        self.assertEqual(self.calls, [])

    def test_tampered_reservation_or_excess_cost_refused(self):
        log = self.child()
        self.wait(65)
        log.reserve(2)
        db = sqlite3.connect(self.claim/"journal.sqlite3")
        with db:
            db.execute("UPDATE requests SET reserved_usd='0'")
        db.close()
        with self.assertRaises(ValueError):
            log.dispatch(2, self.exp.bodies[2])
        with self.assertRaises(ValueError):
            self.inspect()
        with patch.object(live, "_spent", return_value=Decimal("0.29")), self.assertRaises(ValueError):
            log._available([], 2)
        self.channel.assert_not_called()

    def test_interrupt_at_transport_or_result_write_stops(self):
        def interrupted(request):
            self.calls.append(request.content)
            raise KeyboardInterrupt

        self.channel.side_effect = lambda: httpx.MockTransport(interrupted)
        with self.assertRaises(KeyboardInterrupt):
            live._drive(self.child())
        self.assertEqual(self.calls, [self.exp.bodies[2]])
        self.assertEqual(self.inspect()["requests"][-1]["state"], "dispatching")
        with self.assertRaises(FileExistsError):
            self.child()
        trial = live.Child(self.exp, self.root/"disk", None, scripted=True)
        with patch.object(trial, "finish", side_effect=sqlite3.OperationalError), self.assertRaises(sqlite3.Error):
            live._drive(trial, lambda req: c.mock_response(c.scripted(self.exp, 2)))
        self.assertEqual(trial.snapshot[-1][4], "dispatching")
        self.assertFalse(trial.ready)

    def test_failure_cases_never_issue_second_request(self):
        missing = c.scripted(self.exp, 2)[:1]
        unissued = c.scripted(self.exp, 2)
        unissued[0]["evidence"] = ["unissued"]
        wrong_model = c.mock_response(c.scripted(self.exp, 2)).json()
        wrong_model["modelVersion"] = "other"
        for n, response in enumerate((httpx.Response(429), httpx.Response(503), httpx.ReadTimeout("timeout"),
                                      httpx.Response(200, json={}), httpx.Response(200, json=wrong_model),
                                      c.mock_response(missing), c.mock_response(unissued))):
            calls = []

            def handler(req):
                calls.append(req.content)
                if isinstance(response, Exception):
                    raise response
                return response

            trial = live.Child(self.exp, self.root/str(n), None, scripted=True)
            live._drive(trial, handler)
            self.assertEqual(calls, [self.exp.bodies[2]])
            self.assertFalse(trial.ready)
            self.assertEqual(live._spent(self.terms, trial.snapshot), Decimal("0.0710358"))

    def test_provenance_only_preserves_unknown_and_advances_then_halts_on_http_error(self):
        rows = c.scripted(self.exp, 2)
        ctx = self.exp.build(self.exp.design["requests"][2]).generation.visible
        rows[0]["evidence"] = [k for k in rows[0]["evidence"] if ctx.resolve(k)[0].side == "head"]

        def handler(req):
            self.calls.append(req.content)
            return c.mock_response(rows) if len(self.calls) == 1 else httpx.Response(503)

        self.channel.side_effect = lambda: httpx.MockTransport(handler)
        live._drive(self.child())
        report = self.inspect()
        self.assertEqual(self.calls, list(self.exp.bodies[2:4]))
        self.assertEqual(self.waits, [65, 6])
        self.assertEqual([r["state"] for r in report["requests"][2:]], ["rejected", "http_error"])
        self.assertEqual([r["policy_passed"] for r in report["requests"][2:]], [True, False])
        checks = report["scores"]["dev"]["E"]["validation"]["req-002"]["outcomes"]
        self.assertEqual([o["status"] for o in checks], ["unknown", "met"])
        self.assertEqual(checks[0]["rejection_codes"], [c.REJECTION])
        self.assertEqual(report["cumulative_attempts"], 4)
        self.assertEqual(report["remaining_permission"], 0)

    def test_all_ten_paced_single_use_and_combined_rescore(self):
        with patch.object(spec, "Experiment", return_value=self.exp):
            self.assertTrue(live.execute(self.approval))
            with self.assertRaises(FileExistsError):
                live.execute(self.approval)
        self.key.assert_called_once()
        self.assertEqual(self.waits, [65]+[6]*9)
        self.assertEqual(self.channel.call_count, 10)
        self.assertEqual(self.calls, list(self.exp.bodies[2:]))
        report = self.inspect()
        self.assertEqual(report["cumulative_attempts"], 12)
        self.assertEqual(report["cumulative_reserved_usd"], "0.2786511")
        self.assertEqual(report["scores"]["progress"]["completed"], 11)
        self.assertEqual(report["scores"]["progress"]["pending"], 0)
        self.assertIsNone(report["scores"]["development_shortlist"])
        self.assertEqual(report["scores"]["dev"]["E"]["cases"]["req-001"]["criteria"][0]["actual"], "rejected")
        original = json.loads((spec.LIVE/"observations.json").read_text(encoding="utf8"))
        for key, value in original["responses"].items():
            self.assertEqual(report["observations"]["responses"][key], value)
        c.verify_archive()
