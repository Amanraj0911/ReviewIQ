"""Only synthetic answers, disposable journals and HTTPX's in-memory transport."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from benchmark.controlled import evaluation, plans
from benchmark.screening import journal, runner, spec, transport
from benchmark.screening.__main__ import plan_markdown, result_markdown
from reviewiq import resilience

FAKE = "synthetic-testing-canary-69342"


def envelope(text, finish="STOP"):
    return {"modelVersion": spec.MODEL, "usageMetadata": {
        "promptTokenCount": 100, "candidatesTokenCount": 40, "thoughtsTokenCount": 10, "totalTokenCount": 150},
        "candidates": [{"finishReason": finish, "content": {"parts": [{"text": text}]}}]}


class ScreeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exp = spec.Experiment()
        cls.approval = spec.Approval(cls.exp.pin, 12)
        cls.fixture = evaluation.mock(cls.exp.builds, cls.exp.manifest, plan="minimum")["responses"]

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root/"mock"
        self.calls = []
        for target in ("socket.socket.connect", "socket.getaddrinfo", "benchmark.screening.runner._gemini_key"):
            block = patch(target, side_effect=AssertionError("Offline test reached forbidden boundary"))
            block.start()
            self.addCleanup(block.stop)

    def respond(self, request):
        self.assertEqual(str(request.url), spec.URL)
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["x-goog-api-key"], FAKE)
        self.assertNotIn(FAKE, str(request.url))
        self.assertNotIn(FAKE.encode(), request.content)
        self.assertEqual(request.content, self.exp.bodies[len(self.calls)])
        sha = sha256(request.content).hexdigest()
        self.calls.append(sha)
        return httpx.Response(200, json=envelope(self.fixture[sha]["text"]))

    def run_mock(self, handler=None):
        return runner.mock(self.exp, self.folder, handler or self.respond, self.approval, FAKE)

    def read(self):
        return runner.inspect(self.exp, self.folder, "scripted")

    def test_live_waits_before_reserving_and_stops_without_retry(self):
        events = []
        log = SimpleNamespace(source="recorded", directory=runner.LIVE, exp=self.exp,
                              reserve=lambda index: events.append(("reserve", index)))
        with (patch.object(runner, "sleep", side_effect=lambda s: events.append(("wait", s))),
              patch.object(runner, "_network_transport", return_value=None),
              patch.object(transport, "send", side_effect=["received", "received", "http_error"])):
            runner._drive(log, FAKE)
        self.assertEqual(events, [("wait", 65), ("reserve", 0), ("wait", 6), ("reserve", 1),
                                  ("wait", 6), ("reserve", 2)])

    def test_exact_frozen_scope_and_reservation(self):
        proposal = self.exp.proposal()
        self.assertEqual(proposal["authorized_attempts"], 0)
        self.assertEqual(proposal["request_bytes"], 109637)
        self.assertEqual(proposal["input_proxy"], 27414)
        self.assertEqual(proposal["output_ceiling"], 98304)
        self.assertEqual(proposal["reservation_usd"], "0.2786511")
        self.assertEqual(proposal["estimated_usd"], "0.2539842")
        self.assertEqual([(r["case"], r["arms"][0]) for r in proposal["requests"]], spec.ORDER)
        self.assertIn(self.exp.pin, plan_markdown(proposal))

    def test_disabled_by_default_and_invalid_approval(self):
        with patch.object(runner, "Experiment", return_value=self.exp), patch.object(
                httpx, "HTTPTransport", side_effect=AssertionError):
            for invalid in (spec.Approval(), spec.Approval("wrong", 12), spec.Approval(self.exp.pin, 0),
                            spec.Approval(self.exp.pin, 13)):
                with self.assertRaises(ValueError):
                    runner.execute(invalid)
            with self.assertRaises(ValueError):
                runner.execute()
        self.assertFalse(self.folder.exists())

    def test_model_manifest_protocol_and_plan_mismatch(self):
        with patch.object(spec, "MODEL", "unapproved"), self.assertRaises(ValueError):
            self.run_mock()
        for key in spec.PINS:
            with patch.dict(self.exp.design, {key: "wrong"}), self.assertRaises(ValueError):
                self.run_mock()
        self.assertFalse(self.calls)
        self.assertFalse(self.folder.exists())

    def test_wire_drift_preflight_and_last_moment(self):
        with patch.object(self.exp, "bodies", (b"wrong", *self.exp.bodies[1:])), self.assertRaises(ValueError):
            self.run_mock()
        log = journal.Journal(self.folder, self.exp, self.approval, "scripted")
        log.reserve(0)
        gate = transport.Gate(log, 0, FAKE, httpx.MockTransport(self.respond))
        for url, body in ((spec.URL, b"wrong"), (spec.URL+"?q=wrong", self.exp.bodies[0])):
            with self.assertRaises(ValueError):
                gate.handle_request(httpx.Request("POST", url, content=body))
        self.assertEqual(self.read()["requests"][0]["state"], "reserved")
        self.assertFalse(self.calls)

    def test_limits_and_pricing_are_bound_before_claim(self):
        for edits in (dict(total=11), dict(per_run=11), dict(per_dev=1), dict(per_supplement=3),
                      dict(max_usd="0.2786510"), dict(prices=plans.Prices("0.30", "3.00"))):
            with self.subTest(edits=edits):
                changed = replace(self.exp.limits, **edits)
                with patch.object(self.exp, "limits", changed):
                    new = spec.digest(self.exp.terms())
                    self.assertNotEqual(new, self.approval.fingerprint)
                    with patch.object(self.exp, "pin", new), self.assertRaises(ValueError):
                        runner.mock(self.exp, self.folder, self.respond, spec.Approval(new, 12))
        for edits in (dict(max_usd="0.31"), dict(output=8193), dict(total=13), dict(per_request=2)):
            with self.assertRaises(ValueError):
                replace(self.exp.limits, **edits)
        self.assertFalse(self.calls)
        self.assertFalse(self.folder.exists())

    def test_no_labels_judgments_or_ground_truth_on_wire(self):
        for body, item in zip(self.exp.bodies, self.exp.design["requests"], strict=True):
            wire = json.loads(body)
            self.assertEqual(set(wire), {"contents", "generationConfig"})
            prompt = wire["contents"][0]["parts"][0]["text"]
            payload = json.loads(prompt.split("\nDATA\n", 1)[1])
            self.assertLessEqual(set(payload), {"version", "evidence_format", "pull_request", "ticket",
                                               "availability", "limitations", "evidence"})
            self.assertNotIn(item["case"], prompt)
            self.assertEqual(wire["generationConfig"]["maxOutputTokens"], 8192)
            case = self.exp.inventory.dev.cases.get(item["case"]) or self.exp.inventory.supplement.cases[item["case"]]
            for truth in case.labels.requirements:
                self.assertNotIn(truth.explanation, prompt)
            for field in ("judgments", "alternatives", "assessment_sha256", "verdict", "labels"):
                self.assertNotIn('"'+field+'":', json.dumps(payload))

    def test_success_and_read_only_restart(self):
        result = self.run_mock()
        expected = [r["request_sha256"] for r in self.exp.design["requests"]]
        self.assertEqual(self.calls, expected)
        self.assertEqual((result["completed"], result["external_attempts"], result["mock_attempts"]), (12, 0, 12))
        self.assertEqual(result["reserved_usd"], "0.2786511")
        db = self.folder/"journal.sqlite3"
        original = db.read_bytes()
        again = self.read()
        self.assertEqual(result, again)
        self.assertEqual(db.read_bytes(), original)
        self.assertEqual(result["scores"]["progress"]["status"], "screening")
        self.assertIsNone(result["scores"]["development_shortlist"])
        self.assertEqual(set(result["scores"]["dev"]), set("AE"))
        self.assertEqual(set(result["scores"]["supplemental"]), set("ABCE"))
        self.assertEqual(len(result["scores"]["paired"]["dev"]["AE"]["criteria"]), 6)
        self.assertIn("End-to-end defect F1", result_markdown(result))
        with self.assertRaises(FileExistsError):
            self.run_mock()
        self.assertEqual(self.calls, expected)
        for forbidden in (FAKE, "x-goog-api-key", "Authorization:"):
            self.assertNotIn(forbidden.encode(), original)
            self.assertNotIn(forbidden, json.dumps(result))

    def test_telemetry_never_adds_thoughts_to_total(self):
        data = transport.usage({"token_usage": envelope("")["usageMetadata"]}, self.exp.limits.prices)
        self.assertEqual((data["input_tokens"], data["output_tokens"], data["candidate_tokens"],
                          data["thinking_tokens"], data["total_tokens"]), (100, 50, 40, 10, 150))
        self.assertEqual(Decimal(data["estimated_usd"]), Decimal("0.000155"))
        self.assertIsNone(data["billed_usd"])
        self.assertIsNone(transport.usage({}, self.exp.limits.prices)["estimated_usd"])

    def test_http_policies_and_secret_safe_logging(self):
        with patch.object(httpx, "HTTPTransport") as constructor:
            runner._network_transport()
            options = constructor.call_args.kwargs
            self.assertEqual(options["retries"], 0)
            self.assertFalse(options["trust_env"])
            self.assertFalse(options["http2"])
            self.assertEqual(options["limits"].max_keepalive_connections, 0)

        def reject(request):
            self.respond(request)
            return httpx.Response(503, headers={"Retry-After": "0"}, json={"error": {"message": FAKE}})

        with (patch.object(resilience, "request", wraps=resilience.request) as send,
              patch.object(httpx, "Client", wraps=httpx.Client) as client,
              self.assertNoLogs(level="DEBUG")):
            self.run_mock(reject)
        self.assertFalse(client.call_args.kwargs["follow_redirects"])
        self.assertFalse(client.call_args.kwargs["trust_env"])
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.kwargs["policy"].attempts, 1)

    def test_wrong_returned_model_stops(self):
        def wrong(request):
            payload = self.respond(request).json()
            payload["modelVersion"] = "different-model"
            return httpx.Response(200, json=payload)
        result = self.run_mock(wrong)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result["requests"][0]["telemetry"]["failure"], "model_mismatch")
        self.assertEqual(result["completed"], 0)

    def test_mock_demonstration_has_a_separate_journal(self):
        with patch.object(runner, "OUT", self.root):
            folder, result = runner.demonstration(self.exp)
        self.assertTrue(folder.is_relative_to(self.root/"mock"))
        self.assertTrue((folder/"journal.sqlite3").is_file())
        self.assertEqual(result["source"], "scripted")
        self.assertEqual(result["mock_attempts"], 12)
        self.assertFalse((self.root/"live").exists())

    def test_duplicate_in_process_and_concurrent_claim(self):
        def claim(_):
            try:
                return journal.Journal(self.folder, self.exp, self.approval, "scripted")
            except FileExistsError:
                return None
        with ThreadPoolExecutor(max_workers=2) as workers:
            winners = [x for x in workers.map(claim, range(2)) if x]
        self.assertEqual(len(winners), 1)
        log = winners[0]
        log.reserve(0)
        with self.assertRaises(ValueError):
            log.reserve(0)
        with self.assertRaises(ValueError):
            log.reserve(1)
        transport.send(log, 0, FAKE, httpx.MockTransport(self.respond))
        with self.assertRaises(ValueError):
            transport.send(log, 0, FAKE, httpx.MockTransport(self.respond))
        self.assertEqual(len(self.calls), 1)

    def test_mock_live_namespaces_cannot_cross(self):
        with self.assertRaises(ValueError):
            runner.mock(self.exp, spec.LIVE, self.respond, self.approval)
        with self.assertRaises(ValueError):
            journal.Journal(self.folder, self.exp, self.approval, "recorded")
        with self.assertRaises(ValueError):
            runner.inspect(self.exp, self.folder, "recorded")
        self.assertFalse(self.folder.exists())

    def test_http_failures_and_redirect_stop_once(self):
        for status in (429, 500, 503, 307, 401):
            self.calls.clear()
            self.folder = self.root/str(status)
            def error(request):
                self.respond(request)
                return httpx.Response(status, headers={"Retry-After": "0", "Location": spec.URL},
                                      json={"error": {"message": FAKE}})
            with self.subTest(status=status):
                result = self.run_mock(error)
                self.assertEqual((len(self.calls), result["pending"]), (1, 11))
                row = result["requests"][0]
                self.assertEqual((row["state"], row["telemetry"]["http_status"]), ("http_error", status))
                self.assertNotIn(FAKE, json.dumps(result))
                self.assertNotIn(FAKE.encode(), (self.folder/"journal.sqlite3").read_bytes())
                with self.assertRaises(FileExistsError):
                    self.run_mock(error)
                self.assertEqual(len(self.calls), 1)

    def test_timeouts_and_connection_failures(self):
        for error in (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteError):
            self.calls.clear()
            self.folder = self.root/error.__name__
            def fail(request):
                self.respond(request)
                raise error(FAKE)
            result = self.run_mock(fail)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(result["completed"], 0)
            self.assertEqual(result["mock_attempts"], 1)
            self.assertEqual(result["pending"], 11)
            self.assertEqual(result["requests"][0]["attempt"], 1)
            self.assertNotIn(FAKE, json.dumps(result))

    def test_invalid_envelope_truncation_malformed_and_rejected_stop(self):
        for i, payload in enumerate(({}, envelope("[]", "MAX_TOKENS"), envelope("{"), envelope("[]"),
                                     envelope(FAKE), envelope('[{"criterion":1,"status":"gap"}]'))):
            self.calls.clear()
            self.folder = self.root/str(i)
            def bad(request):
                self.respond(request)
                return httpx.Response(200, json=payload)
            result = self.run_mock(bad)
            self.assertEqual((len(self.calls), result["pending"], result["completed"]), (1, 11, 0))
            self.assertIn(result["requests"][0]["state"], ("invalid", "rejected"))
            self.assertNotIn(FAKE, json.dumps(result))
            self.assertNotIn(FAKE.encode(), (self.folder/"journal.sqlite3").read_bytes())

    def test_interruption_before_send_stays_reserved(self):
        with patch.object(transport, "send", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_mock()
        result = self.read()
        self.assertEqual((result["mock_attempts"], result["requests"][0]["state"]), (0, "reserved"))
        self.assertEqual(result["scores"]["progress"]["ambiguous_or_interrupted"], 1)
        with self.assertRaises(FileExistsError):
            self.run_mock()
        self.assertFalse(self.calls)

    def test_interruption_after_handoff_preserves_previous_success(self):
        def interrupt(request):
            response = self.respond(request)
            if len(self.calls) == 2:
                raise KeyboardInterrupt()
            return response
        with self.assertRaises(KeyboardInterrupt):
            self.run_mock(interrupt)
        result = self.read()
        self.assertEqual((result["mock_attempts"], result["completed"], result["pending"]), (2, 1, 10))
        self.assertEqual(result["requests"][1]["state"], "dispatching")
        self.assertEqual(result["remaining_dispatch_permission"], 0)
        self.assertEqual(result["scores"]["progress"]["status"], "partial")
        with self.assertRaises(FileExistsError):
            self.run_mock(interrupt)
        self.assertEqual(len(self.calls), 2)

    def test_disk_failure_after_receive_remains_ambiguous(self):
        with patch.object(journal.Journal, "finish", side_effect=OSError(FAKE)), self.assertRaises(OSError):
            self.run_mock()
        result = self.read()
        self.assertEqual(result["requests"][0]["state"], "dispatching")
        self.assertEqual((result["mock_attempts"], result["completed"]), (1, 0))
        with self.assertRaises(FileExistsError):
            self.run_mock()
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn(FAKE, json.dumps(result))
