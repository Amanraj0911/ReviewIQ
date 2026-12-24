"""Offline controlled evaluation regressions. All model output here is scripted or archived."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark import behavioral as scripts
from benchmark.controlled import __main__ as cli, evaluation, plans, preflight as pf, safety, selection
from benchmark.correctness import history, observations, scoring
from reviewiq import connectors, persistent_prompt


class ControlledTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inventory = pf.Inventory()
        cls.builds, cls.report = pf.preflight(cls.inventory)
        cls.manifest = cls.report["manifest_sha256"]
        cls.bundle = evaluation.mock(cls.builds, cls.manifest)
        cls.scores = evaluation.rescore(cls.inventory, cls.builds, cls.manifest, cls.bundle)
        cls.plans = plans.plans(cls.builds, cls.manifest)

    def _mock_plan(self, name):
        return evaluation.mock(self.builds, self.manifest, plan=name)

    def _score_plan(self, name, data, prices=None):
        return evaluation.rescore(self.inventory, self.builds, self.manifest, data, prices, plan=name)

    def test_actual_plan_inventories(self):
        for name, n, dev, extra, criteria in (("minimum", 12, "AE", "ABCE", 6),
                                             ("balanced", 96, "ABEF", "ABCDEFGH", 27),
                                             ("full", 120, "ABCDEFGH", "ABCDEFGH", 27)):
            with self.subTest(plan=name):
                data = self._mock_plan(name)
                self.assertEqual(set(data["responses"]), {r["request_sha256"] for r in self.plans[name]["requests"]})
                report = self._score_plan(name, data)
                self.assertEqual(report, self._score_plan(name, json.loads(json.dumps(data))))
                self.assertEqual(report["progress"]["completed"], n)
                self.assertTrue(report["progress"]["complete"])
                self.assertEqual(set(report["dev"]), set(dev))
                self.assertEqual(set(report["supplemental"]), set(extra))
                self.assertEqual(report["dev"]["A"]["micro"]["counts"]["criteria"], criteria)
                self.assertEqual(report["development_controls"]["oracle"]["counts"]["criteria"], criteria)
                self.assertEqual(len(report["paired"]["dev"]["AE"]["criteria"]), criteria)
                self.assertIsNone(report["development_shortlist"])

    def test_partial_plan_reports_fixed_denominators(self):
        for name, n, total in (("minimum", 12, 6), ("balanced", 96, 27)):
            with self.subTest(plan=name):
                data = self._mock_plan(name)
                del data["responses"][self.builds["req-001"]["A"].record["request_sha256"]]
                report = self._score_plan(name, data)
                progress = report["progress"]
                self.assertEqual((progress["completed"], progress["pending"]), (n-1, 1))
                self.assertFalse(progress["complete"])
                self.assertEqual(progress["remaining_authorized_capacity"], 0)
                self.assertIsNone(report["development_shortlist"])
                self.assertEqual(report["dev"]["A"]["micro"]["counts"]["criteria"], total)
                self.assertEqual(report["dev"]["A"]["validation"]["req-001"]["outcome"], "pending")
                self.assertEqual(len(report["paired"]["dev"]["AE"]["criteria"]), total-2)
                self.assertEqual(report["dev"]["A"]["micro"]["metrics"]["end_to_end_recall"]["denominator"],
                                 2 if name == "minimum" else 10)

    def test_controlled_f1_hand_calculation(self):
        micro = self.scores["dev"]["A"]["micro"]
        self.assertEqual(micro["metrics"]["resolved_f1"], scoring.fraction(6, 6))
        self.assertEqual(micro["metrics"]["end_to_end_defect_f1"], scoring.fraction(6, 13))
        ctrl = self.scores["development_controls"]
        self.assertIsNone(ctrl["unverified"]["metrics"]["resolved_f1"]["value"])
        self.assertEqual(ctrl["unverified"]["metrics"]["end_to_end_defect_f1"], scoring.fraction(0, 10))
        self.assertEqual(ctrl["gap"]["metrics"]["end_to_end_defect_f1"], scoring.fraction(20, 32))
        self.assertEqual(ctrl["gap"]["metrics"]["end_to_end_f1"], scoring.fraction(20, 37))
        self.assertIsNone(self.scores["dev"]["A"]["cases"]["req-002"]["metrics"]["end_to_end_defect_f1"]["value"])

    def test_import_subset_and_incremental_budget(self):
        prices = plans.Prices("1", "2")
        original = self._mock_plan("minimum")
        for name, old, additional in (("balanced", 12, 84), ("full", 96, 24)):
            before = deepcopy(original)
            imported = evaluation.import_completed(self.inventory, self.builds, self.manifest, name,
                                                   original, pf.digest(original))
            self.assertEqual(original, before)
            self.assertFalse(imported["responses"])
            report = self._score_plan(name, imported, prices)
            self.assertEqual(report["progress"]["reused"], old)
            self.assertEqual(report["progress"]["pending"], additional)
            self.assertEqual(report["progress"]["new_transmissions"], 0)
            self.assertEqual(report["progress"]["new_authorized_attempts"], 0)
            self.assertFalse(report["progress"]["complete"])
            self.assertEqual(report["costs"]["incremental"]["requests"], additional)
            self.assertEqual(report["costs"]["cumulative"]["requests"], old+additional)
            self.assertEqual(Decimal(report["costs"]["cumulative"]["estimated_usd"]),
                             Decimal(report["costs"]["incremental"]["estimated_usd"]) +
                             Decimal(report["costs"]["reused"]["estimated_usd"]))
            self.assertIsNone(report["costs"]["cumulative"]["billed_usd"])
            fresh = self._mock_plan(name)
            imported["responses"] = {sha: fresh["responses"][sha] for sha in report["pending_requests"]}
            result = self._score_plan(name, imported, prices)
            self.assertTrue(result["progress"]["complete"])
            self.assertEqual(result["progress"]["total_historical_attempts"], 0)
            self.assertEqual(result["dev"], self._score_plan(name, fresh, prices)["dev"])
            original = imported

    def test_journal_extension_keeps_parent_limits(self):
        with tempfile.TemporaryDirectory() as root:
            old = safety.Caps(12, 12, 13, 8)
            parent = safety.Simulation(Path(root)/"minimum", self.plans["minimum"], old)
            for sha, *_ in parent.queue:
                self.assertEqual(parent.step("first", sha), "received")
            saved = parent.path.read_bytes()
            args = Path(root)/"balanced", self.plans["balanced"]
            with self.assertRaises(ValueError):
                safety.Simulation(*args, replace(old, total=96), prior=parent)
            ext = safety.Simulation(*args, replace(old, authorized=84), prior=parent)
            self.assertEqual(len(ext.queue), 84)
            self.assertEqual(ext.step("first", ext.queue[0][0]), "per_run")
            self.assertEqual(ext.step("second", ext.queue[0][0]), "received")
            self.assertEqual(ext.step("second", ext.queue[1][0]), "total")
            self.assertEqual(ext.status()["cumulative_transmissions"], 13)
            self.assertEqual(parent.path.read_bytes(), saved)

    def test_explicit_plan_rejects_drift_outside_requests_and_swaps(self):
        data = self._mock_plan("minimum")
        for field in ("manifest_sha256", "plan_sha256", "registry_sha256", "protocol_sha256", "provenance_sha256"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self._score_plan("minimum", data | {field: "changed"})
        with self.assertRaises(ValueError):
            self._score_plan("balanced", data)
        with self.assertRaises(ValueError):
            self._score_plan("minimum", data | {"source": "recorded"})
        sha, second = list(data["responses"])[:2]
        outside = self._mock_plan("balanced")["responses"]
        unplanned = next(key for key in outside if key not in data["responses"])
        for key, row in ((unplanned, outside[unplanned]), ("bad", data["responses"][sha]),
                         (sha, data["responses"][sha] | {"case": "req-002"}),
                         (sha, data["responses"][second])):
            with self.assertRaises(ValueError):
                self._score_plan("minimum", data | {"responses": data["responses"] | {key: row}})
        for field in ("head_revision", "model", "schema_sha256", "visible_evidence_sha256", "config_sha256"):
            with patch.dict(self.builds["req-001"]["A"].record, {field: "drift"}), self.assertRaises(ValueError):
                self._score_plan("minimum", data)

    def test_missing_invalid_timeout_and_interruptions_are_explicit(self):
        data = self._mock_plan("minimum")
        sha = self.builds["req-001"]["A"].record["request_sha256"]
        for outcome, field in (("missing", "missing"), ("received", "invalid_responses"),
                               ("provider_failure", "failed_attempts"), ("timeout", "ambiguous_or_interrupted"),
                               ("interrupt_before", "ambiguous_or_interrupted"),
                               ("interrupt_after", "ambiguous_or_interrupted")):
            with self.subTest(outcome=outcome):
                data["responses"][sha].update(outcome=outcome, text="{" if outcome == "received" else None)
                report = self._score_plan("minimum", data)
                p = report["progress"]
                self.assertEqual((p["completed"], p["pending"], p[field]), (11, 0, 1))
                self.assertEqual(p["status"], "partial")
                n = report["dev"]["A"]["micro"]["counts"]
                self.assertEqual((n["unresolved_defects"], n["fn"], n["safe_abstention"]), (1, 0, 1))
                self.assertEqual(n["provider_failures"], int(outcome in ("timeout", "provider_failure")))
                with self.assertRaises(ValueError):
                    evaluation.import_completed(self.inventory, self.builds, self.manifest, "balanced",
                                                data, pf.digest(data))

    def test_all_provider_failures_have_zero_end_to_end_f1(self):
        data = self._mock_plan("minimum")
        for row in data["responses"].values():
            row.update(outcome="http_error", http_status=503, text=None)
        report = self._score_plan("minimum", data)
        self.assertEqual(report["progress"]["failed_attempts"], 12)
        self.assertFalse(report["paired"]["dev"])
        micro = report["dev"]["A"]["micro"]
        self.assertEqual(micro["counts"]["safe_abstention"], 0)
        self.assertEqual(micro["counts"]["unresolved_defects"], 2)
        self.assertIsNone(micro["metrics"]["resolved_f1"]["value"])
        self.assertEqual(micro["metrics"]["end_to_end_defect_f1"], scoring.fraction(0, 2))

    def test_reuse_requires_compatible_parent_and_no_duplicate_child(self):
        previous = self._mock_plan("minimum")
        pin = pf.digest(previous)
        args = self.inventory, self.builds, self.manifest, "balanced"
        with self.assertRaises(ValueError):
            evaluation.import_completed(*args, previous, "bad")
        for field in ("protocol_sha256", "manifest_sha256", "registry_sha256", "plan_sha256"):
            wrong = previous | {field: "different"}
            with self.assertRaises(ValueError):
                evaluation.import_completed(*args, wrong, pf.digest(wrong))
        child = evaluation.import_completed(*args, previous, pin)
        sha = next(iter(previous["responses"]))
        child["responses"][sha] = previous["responses"][sha]
        with self.assertRaises(ValueError):
            self._score_plan("balanced", child)
        child["responses"].clear()
        child["parent"]["responses"][sha]["text"] = "[]"
        self.assertEqual(pf.digest(previous), pin)
        with self.assertRaises(ValueError):
            self._score_plan("balanced", child)
        with self.assertRaises(ValueError):
            evaluation.import_completed(*args, child, pf.digest(child))
        previous["responses"].pop(sha)
        with self.assertRaises(ValueError):
            evaluation.import_completed(*args, previous, pf.digest(previous))

    def test_alias_absence_never_creates_two_attempts(self):
        data = self._mock_plan("full")
        sha = self.builds["req-003"]["A"].record["request_sha256"]
        data["responses"].pop(sha)
        report = self._score_plan("full", data)
        self.assertEqual(report["progress"]["pending"], 1)
        self.assertEqual(report["progress"]["shared_observations"], 39)
        self.assertEqual(report["paired"]["dev"]["AC"]["paired_cases"], 15)
        self.assertEqual(report["paired"]["dev"]["AC"]["distinct_request_pairs"], 6)
        for arm in "AC":
            self.assertEqual(report["dev"][arm]["validation"]["req-003"]["outcome"], "pending")

    def test_shortlist_only_receives_fully_completed_development_arms(self):
        # Script the recorded path without any provider or actual transmission.
        for name in ("minimum", "balanced"):
            data = self._mock_plan(name)
            data.update(evaluation._binding(self.plans[name], "recorded"))
            with patch.object(evaluation, "shortlist", return_value=None) as rank:
                self._score_plan(name, data)
                if name == "minimum":
                    rank.assert_not_called()
                else:
                    self.assertEqual(set(rank.call_args.args[0]), set("ABEF"))
            data["responses"].pop(self.builds["supp-01"]["A"].record["request_sha256"])
            with patch.object(evaluation, "shortlist", side_effect=AssertionError):
                self.assertIsNone(self._score_plan(name, data)["development_shortlist"])

    def test_reused_journal_caps_costs_and_failed_resume(self):
        prices = plans.Prices("1", "2")
        min_plan = self.plans["minimum"]
        next_plan = self.plans["balanced"]
        reservation = str(prices.cost(min_plan["request_bytes"], min_plan["output_upper_bound"]))
        caps = safety.Caps(12, 120, 120, 8, prices=prices)
        for reason, prior_caps, new_cap in (
                ("authorization", caps, 0), ("per_case", replace(caps, per_case=4), 84),
                ("max_usd", replace(caps, max_usd=reservation), 84)):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as root:
                first = safety.Simulation(Path(root)/"first", min_plan, prior_caps)
                for sha, *_ in first.queue:
                    self.assertEqual(first.step("original", sha), "received")
                next_caps = replace(prior_caps, authorized=new_cap)
                args = Path(root)/"second", next_plan, next_caps
                child = safety.Simulation(*args, prior=first)
                for sha, *_ in child.queue:
                    state = child.step("new", sha)
                    if state != "received":
                        break
                self.assertEqual(state, reason)
                resumed = safety.Simulation(*args, resume=True, prior=first)
                self.assertEqual(resumed.step("new", sha), reason)
                self.assertEqual(resumed.status()["reused"], 12)
                self.assertGreaterEqual(Decimal(resumed.status()["cumulative_reserved_usd"]), Decimal(reservation))
                with self.assertRaises(ValueError):
                    safety.Simulation(*args, resume=True)
                with self.assertRaises(FileExistsError):
                    safety.Simulation(Path(root)/"fork", next_plan, next_caps, prior=first)

    def test_interrupted_journal_cannot_be_extended(self):
        for state in (*safety.FAILURES, "interrupt_before", "interrupt_after"):
            sim = self.journal()
            sim.step("one", sim.queue[0][0], state)
            with self.assertRaises(ValueError):
                safety.Simulation(sim.path.parent.parent/"child", self.plans["balanced"], sim.caps, prior=sim)

    def test_offline_import_and_plan_replay(self):
        with (patch.object(connectors, "generate", side_effect=AssertionError) as provider,
              patch("socket.socket.connect", side_effect=AssertionError)):
            audit = cli.audit(self.inventory, self.builds, self.manifest, None)
            provider.assert_not_called()
        self.assertEqual(audit["external_attempts"], 0)
        self.assertEqual(audit["stages"]["full"]["additional_H_cases"],
                         ["req-001", "req-002", "req-005", "req-006", "req-007", "req-010"])

    def test_serialized_body_and_markdown(self):
        data = self._mock_plan("minimum")
        build = self.builds["req-001"]["A"]
        other = replace(build.generation, prompt=build.generation.prompt+" ")
        with patch.object(build, "generation", other), self.assertRaises(ValueError):
            self._score_plan("minimum", data)
        data["responses"].clear()
        report = self._score_plan("minimum", data)
        md = cli.reports.markdown({"rescore": report})
        self.assertIn("Resolved F1", md)
        self.assertIn("End-to-end defect F1", md)
        self.assertIn("partial", md)
        self.assertEqual(report["unique_observations"], 0)
        self.assertEqual(report["progress"]["pending"], 12)
        self.assertEqual(report["dev"]["A"]["micro"]["counts"]["unresolved_defects"], 2)

    def test_complete_three_stage_simulation(self):
        with tempfile.TemporaryDirectory() as root:
            prior = None
            for name, increment, total in (("minimum", 12, 12), ("balanced", 84, 96), ("full", 24, 120)):
                caps = safety.Caps(increment, 120, 120, 8, prices=plans.Prices("1", "2"))
                plan = self.plans[name]
                sim = safety.Simulation(Path(root)/name, plan, caps, prior=prior)
                for sha, *_ in sim.queue:
                    self.assertEqual(sim.step(name, sha), "received")
                status = sim.status()
                self.assertTrue(status["complete"])
                self.assertEqual(status["simulated_transmissions"], increment)
                self.assertEqual(status["cumulative_transmissions"], total)
                self.assertEqual(status["remaining_authorized_capacity"], 0)
                self.assertEqual(status["external_attempts"], 0)
                self.assertEqual(Decimal(status["cumulative_reserved_usd"]),
                                 caps.prices.cost(plan["request_bytes"], plan["output_upper_bound"]))
                prior = sim

    def test_recorded_provenance_counts_attempts_once(self):
        # Fabricated telemetry exercises the recorded-data reader only.
        parent = self._mock_plan("minimum")
        parent.update(evaluation._binding(self.plans["minimum"], "recorded"))
        for row in parent["responses"].values():
            row["billed_usd"] = "0.01"
        child = evaluation.import_completed(self.inventory, self.builds, self.manifest, "balanced",
                                            parent, pf.digest(parent))
        for sha, row in self._mock_plan("balanced")["responses"].items():
            if sha not in parent["responses"]:
                child["responses"][sha] = row | {"billed_usd": "0.01"}
        result = self._score_plan("balanced", child)
        p = result["progress"]
        self.assertEqual((p["imported_historical_attempts"], p["new_transmissions"],
                          p["total_historical_attempts"]), (12, 84, 96))
        self.assertEqual(p["new_authorized_attempts"], 0)
        self.assertEqual(result["external_attempts"], 0)
        self.assertEqual(result["costs"]["incremental"]["billed_usd"], "0.84")
        self.assertEqual(result["costs"]["cumulative"]["billed_usd"], "0.96")

    def test_registry_exact_dimensions(self):
        registry = pf.registry()
        self.assertEqual(registry["control"], "A")
        self.assertEqual(persistent_prompt.VERSION, "review-v5-persistent")
        self.assertEqual(len({v["config_sha256"] for v in registry["arms"].values()}), 8)
        for i, (name, arm) in enumerate(pf.ARMS.items()):
            self.assertEqual(name, "ABCDEFGH"[i])
            self.assertEqual(arm.version, "review-v6-behavioral" if i & 4 else "review-v5-persistent")
            self.assertEqual(arm.format, "grouped-v1" if i & 1 else "rows-v1")
            self.assertEqual(arm.policy, "adaptive-v1" if i & 2 else "existing-v1")

    def test_frozen_identity_and_development_boundary(self):
        self.assertEqual(self.inventory.dev.fingerprint, pf.FROZEN)
        self.assertEqual(self.inventory.metadata["splits"], {
            "dev": dict(cases=16, criteria=27, met=12, gap=10, unverified=5),
            "heldout": dict(cases=16, criteria=28, met=14, gap=9, unverified=5)})
        self.assertEqual(set(self.builds), self.inventory.dev.cases.keys() | self.inventory.supplement.cases.keys())
        with patch.object(pf.fixtures, "assemble") as assemble:
            for key in ("heldout", "req-015", "unknown"):
                with self.assertRaises(ValueError):
                    pf.prepare(self.inventory, key)
            assemble.assert_not_called()
        with patch.object(pf, "FROZEN", "changed"), self.assertRaises(ValueError):
            pf.Inventory()

    def test_labels_cannot_reach_request(self):
        other = deepcopy(self.inventory)
        for case in (other.dev.cases["req-001"], other.supplement.cases["supp-04"]):
            truth = case.labels.requirements[0]
            truth.explanation = truth.behavior = "HIDDEN ANNOTATION"
            truth.verdict = "unverified"
            truth.alternatives.clear()
        for key in ("req-001", "supp-04"):
            for name, build in pf.prepare(other, key).items():
                self.assertEqual(build.generation.prompt, self.builds[key][name].generation.prompt)
                self.assertEqual(build.generation.schema, self.builds[key][name].generation.schema)
                self.assertNotIn("HIDDEN ANNOTATION", build.generation.prompt)
                self.assertNotIn(key, build.generation.prompt)

    def test_exact_rebuild_without_provider(self):
        with patch.object(connectors, "generate", side_effect=AssertionError), patch(
                "socket.socket.connect", side_effect=AssertionError):
            _, second = pf.preflight(pf.Inventory())
        self.assertEqual(self.manifest, second["manifest_sha256"])
        self.assertEqual(self.manifest, "6512683abee536b27a7f57c1b95569f622aa913739ff0b2d2bd2704107d9bc70")
        self.assertEqual([x["request_sha256"] for x in second["records"]],
                         [x["request_sha256"] for x in self.report["records"]])

    def test_all_admitted_and_paired(self):
        rows = self.report["records"]
        self.assertEqual(sum(r["population"] == "dev" for r in rows), 128)
        self.assertEqual(len(rows), 160)
        for row in rows:
            self.assertTrue(row["admitted"] and row["mandatory_complete"] and row["mandatory"])
            self.assertEqual(row["base"]+row["head"], row["rows"])
            self.assertEqual(row["estimated_units"], row["request_bytes"]+8192)
            self.assertEqual(row["remaining"], 131072-row["estimated_units"])
            self.assertEqual((row["strategy"], row["retrieval_source"], row["top_k"]), ("semantic", "scripted", 5))
            self.assertIsNone(row["actual_input_tokens"])
            pf.verify_pair(self.builds[row["case"]]["A"].record, row)
        for k in ("candidates_sha256", "mandatory_sha256", "head_revision", "repository_id"):
            with self.assertRaisesRegex(ValueError, k):
                pf.verify_pair(rows[0], rows[1] | {k: "changed"})

    def test_pair_dimensions_and_aliases(self):
        diff = pf.compare(self.builds)
        self.assertEqual(len(diff["duplicates"]), 40)
        frozen = diff["summary"]["dev"]
        for pair in ("AC", "BD", "EG", "FH"):
            self.assertEqual(frozen[pair]["identical"], 10)
            self.assertEqual(frozen[pair]["classification_and_refs_only"], 6)
            self.assertEqual(frozen[pair]["coordinates"], 0)
            self.assertEqual(diff["summary"]["supplemental"][pair]["coordinates"], 4)
        self.assertEqual(frozen["AB"]["visible_evidence"], 16)
        self.assertEqual(frozen["AE"]["visible_evidence"], 0)
        self.assertEqual(frozen["AE"]["schema"], 16)
        self.assertEqual(frozen["AB"]["schema"], 0)
        covered = pf.availability(self.inventory, self.builds)
        self.assertEqual(set(covered["dev"]["covered"].values()), {27})
        self.assertEqual(covered["supplemental"]["covered"]["A"], 2)
        self.assertEqual(covered["supplemental"]["covered"]["C"], 9)

    def test_plan_sizes_and_deduplication(self):
        for name, expected in (("minimum", 12), ("balanced", 96), ("full", 120)):
            plan = self.plans[name]
            self.assertEqual(plan["proposed_attempt_limit"], expected)
            self.assertEqual(plan["authorized_external_attempts"], 0)
            self.assertEqual(plan["output_upper_bound"], 8192*expected)
            self.assertEqual(len({r["request_sha256"] for r in plan["requests"]}), expected)
            self.assertEqual(sum(len(r["arms"]) for r in plan["requests"]), plan["slots"])
            self.assertEqual(plan["estimated_input_tokens"], sum((r["request_bytes"]+3)//4 for r in plan["requests"]))
            self.assertIsNone(plan["estimated_usd"])
        self.assertEqual(self.plans["full"]["slots"], 160)

    def test_scorer_and_zero_findings(self):
        ctrl = self.scores["development_controls"]
        self.assertEqual(ctrl["met"]["counts"]["fn"], 10)
        self.assertEqual(ctrl["gap"]["counts"]["fp"], 12)
        self.assertEqual(ctrl["unverified"]["counts"]["safe_abstention"], 5)
        self.assertEqual(ctrl["unverified"]["metrics"]["end_to_end_recall"]["value"], 0)
        self.assertEqual(ctrl["oracle"]["metrics"]["accuracy"]["value"], 1)
        for arm in self.scores["dev"].values():
            n = arm["micro"]["counts"]
            self.assertEqual((n["resolved"], n["tp"], n["tn"], n["unresolved_defects"]), (6, 3, 3, 7))
            self.assertEqual((n["safe_abstention"], n["unnecessary_abstentions"]), (5, 16))
            self.assertEqual(arm["cases"]["req-002"]["findings"], 0)
            self.assertEqual(arm["cases"]["req-002"]["counts"]["tn"], 2)
            self.assertEqual(arm["micro"]["metrics"]["end_to_end_recall"]["value"], 0.3)
            self.assertIsNone(arm["micro"]["metrics"]["behavioral_support"]["value"])

    def _answer(self, name="A", raw="[]", **overrides):
        build = self.builds["req-001"][name]
        response = evaluation.Response(**(dict(case="req-001", outcome="received", text=raw) | overrides))
        return evaluation.validate(build, response)

    def test_malformed_and_missing(self):
        for raw in ("{}", "{", "[NaN]", '[{"a":1,"a":1}]', '[1e999]'):
            obs, audit = self._answer(raw=raw)
            self.assertEqual((obs.generation, audit["outcome"]), ("generation_failure", "invalid"))
            self.assertFalse(obs.assessments)
        self.assertEqual([a.outcome for a in self._answer()[0].assessments], ["missing", "missing"])

    def test_invalid_citation_is_a_rejection(self):
        raw = [dict(criterion=1, status="met", reason="Completed.", evidence=["untrusted"])]
        obs, audit = self._answer(raw=json.dumps(raw))
        self.assertEqual([a.outcome for a in obs.assessments], ["rejected", "missing"])
        self.assertEqual((audit["submitted"], audit["submitted_resolved"]), (1, 0))
        self.assertEqual(audit["breakdown"], {"INVALID_EVIDENCE_ID": 1})

    def test_wrong_approvals_false_alarms_and_contradictions(self):
        rows = scripts.scripts("req-001", self.builds["req-001"]["A"].generation.visible)
        for key, index, verdict in (("wrong_met", 1, "met"), ("wrong_gap", 0, "gap"), ("false_match", 1, "met")):
            answers = scripts.challenges(rows)[key]
            wrong, _ = self._answer(raw=json.dumps(scripts.adapt(answers, False)))
            self.assertEqual(wrong.assessments[index].outcome, verdict)
            self.assertNotEqual(self.inventory.dev.cases["req-001"].labels.requirements[index].verdict, verdict)
            guarded, audit = self._answer("E", json.dumps(answers))
            self.assertEqual(guarded.assessments[index].outcome, "rejected")
            if key == "false_match":
                self.assertEqual(audit["breakdown"]["BEHAVIOR_CONTRADICTION"], 1)

    def test_support_requires_independent_bound_judgment(self):
        rows = scripts.scripts("req-001", self.builds["req-001"]["E"].generation.visible)
        wrong, audit = self._answer("E", json.dumps(scripts.challenges(rows)["invented_facts"]))
        self.assertEqual(audit["submitted"], audit["submitted_resolved"])
        self.assertEqual(wrong.assessments[1].outcome, "met")
        dataset = self.inventory.dev
        pin = observations.assessment_digest(dataset, "req-001", wrong.assessments[1])
        wrong.judgments.append(observations.Judgment(criterion=2, assessment_sha256=pin, support="contradicted"))
        run = observations.Run(schema_version="observations-v1", dataset=dataset.version,
                               fingerprint=dataset.fingerprint, split="dev", case="req-001",
                               configuration={}, strategy="recorded", cases={"req-001": wrong})
        report = scoring.evaluate(dataset, run)["micro"]
        self.assertEqual(report["counts"]["fn"], 1)
        self.assertEqual(report["metrics"]["behavioral_support"]["value"], 0)
        wrong.assessments[1].reason_sha256 = "1"*64
        with self.assertRaises(ValueError):
            scoring.evaluate(dataset, run)

    def test_replay_parity_and_manifest_binding(self):
        self.assertEqual(len(self.bundle["responses"]), 120)
        self.assertIsNone(self.scores["development_shortlist"])
        again = evaluation.rescore(self.inventory, self.builds, self.manifest, json.loads(json.dumps(self.bundle)))
        self.assertEqual(again, self.scores)
        for change in (dict(manifest_sha256="changed"), dict(responses={})):
            with self.assertRaises(ValueError):
                evaluation.rescore(self.inventory, self.builds, self.manifest, self.bundle | change)

    def test_paired_scores_mark_shared_observations(self):
        dev = self.scores["paired"]["dev"]
        self.assertEqual(len(dev), 12)
        self.assertEqual(len(dev["AC"]["criteria"]), 27)
        self.assertEqual(len({r["case"] for r in dev["AC"]["criteria"] if r["shared_observation"]}), 10)
        self.assertFalse(any(r["different_lines"] for r in dev["AC"]["criteria"]))
        self.assertFalse(any(r["shared_observation"] for r in dev["AE"]["criteria"]))
        self.assertTrue(all(r["different_lines"] for r in self.scores["paired"]["supplemental"]["AC"]["criteria"]))

    def test_optional_telemetry_requires_complete_reports(self):
        data = deepcopy(self.bundle)
        for row in data["responses"].values():
            row.update(input_tokens=100, output_tokens=10, latency_ms=2.5, billed_usd="0.003")
        first = self.builds["req-001"]["A"].record["request_sha256"]
        del data["responses"][first]["billed_usd"], data["responses"][first]["latency_ms"]
        scores = evaluation.rescore(self.inventory, self.builds, self.manifest, data, plans.Prices("1", "2"))
        self.assertIsNone(scores["dev"]["A"]["billed_usd"])
        self.assertIsNone(scores["dev"]["A"]["telemetry"]["latency_ms"])
        self.assertEqual(scores["dev"]["B"]["billed_usd"], "0.048")
        self.assertEqual(scores["dev"]["B"]["telemetry"]["latency_ms"], 40)
        self.assertEqual(Decimal(scores["dev"]["B"]["estimated_usd"]), Decimal("0.00192"))

    def test_delivery_invalid_and_abstention_are_separate(self):
        data = deepcopy(self.bundle)
        for key, outcome in (("req-013", "timeout"), ("req-009", "http_error"), ("req-001", "received")):
            sha = self.builds[key]["A"].record["request_sha256"]
            data["responses"][sha] = dict(case=key, outcome=outcome, text="broken" if outcome == "received" else None)
        result = evaluation.rescore(self.inventory, self.builds, self.manifest, data)["dev"]["A"]
        n = result["micro"]["counts"]
        self.assertEqual((n["provider_failures"], n["generation_failures"], n["safe_abstention"]), (2, 1, 4))
        self.assertEqual(result["micro"]["metrics"]["provider_delivery"]["numerator"], 14)
        self.assertEqual((n["tp"], n["unresolved_defects"]), (1, 9))

    def test_cli_has_no_live_mode_or_socket_access(self):
        for event in ("socket.__new__", "socket.connect", "socket.getaddrinfo", "socket.sendto"):
            with self.assertRaises(RuntimeError):
                cli.offline(event, ())
        with patch("sys.argv", ["controlled", "live"]), patch("sys.stderr"), self.assertRaises(SystemExit):
            cli.arguments()

    @unittest.skipUnless((history.ROOT/"test-results/phase3h5b-attempt2/report.json").is_file(),
                         "Local archive is optional")
    def test_archived_sandbox_integrity(self):
        replay = evaluation.history_replay()
        self.assertEqual(set(replay["request_sha256"]), set("ABEF"))
        self.assertEqual(replay["allocation"]["missing"], 150)
        self.assertEqual(replay["scores"]["failure"]["micro"]["counts"]["provider_failures"], 1)
        counts = replay["scores"]["v5"]["micro"]["counts"]
        self.assertEqual((counts["valid"], counts["fn"], counts["tp"], counts["support_contradicted"]),
                         (16, 1, 0, 1))

    def test_selection_needs_adjudication_and_material_improvement(self):
        self.assertIsNone(selection.shortlist(self.scores["dev"]))

        def report(fn, tp):
            # Hypothetical fully annotated counts to test the rule, never a measured result.
            n = dict(cases=16, received=16, fully_delivered=16, criteria=27, expected_gap=10,
                     expected_met=12, expected_unverified=5, tp=tp, fn=fn, fp=0, unresolved_defects=10-tp-fn,
                     unnecessary_abstentions=10-tp-fn, decisive=12+tp+fn, judged=12+tp+fn,
                     submitted=30, submitted_resolved=30, valid=30, citations=30,
                     rejected_proposals=0, unsupported_met=0, unsupported_gap=0)
            m = {k: dict(value=1) for k in ("evidence_completeness", "behavioral_support", "citation_relevance")}
            return dict(micro=dict(counts=n, metrics=m), telemetry=dict(input_tokens=100, output_tokens=50, latency_ms=5))

        base = report(2, 7)
        better = report(1, 8)
        # The strict FN gate excludes recovery-only and efficiency-only alternatives.
        self.assertIsNone(selection.shortlist({"A": report(0, 7), "B": report(0, 10)}))
        self.assertIsNone(selection.shortlist({"A": base, "B": report(2, 8)}))
        cheap = report(2, 7)
        cheap["telemetry"]["input_tokens"] = 1
        self.assertIsNone(selection.shortlist({"A": base, "B": cheap}))
        self.assertIsNone(selection.shortlist({"A": base, "B": report(0, 7)}))
        self.assertIsNone(selection.shortlist({"A": base, "B": base}))
        self.assertIsNone(selection.shortlist({"A": base, "B": report(0, 0)}))
        self.assertIsNone(selection.shortlist({"A": base, "B": report(1, 7)}))
        for change in (dict(received=15), dict(judged=0), dict(valid=29), dict(fp=1),
                       dict(support_contradicted=1), dict(submitted_resolved=29), dict(unsupported_gap=1)):
            alternative = deepcopy(better)
            alternative["micro"]["counts"].update(change)
            self.assertIsNone(selection.shortlist({"A": base, "H": alternative}))
        self.assertEqual(selection.shortlist({"A": base, "H": better, "B": better}), "B")
        cheaper = deepcopy(better)
        cheaper["telemetry"]["input_tokens"] = 80
        self.assertEqual(selection.shortlist({"A": base, "H": cheaper, "B": better}), "H")

    def journal(self, **edits):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        caps = replace(safety.Caps(5, 5, 5, 2), **edits)
        return safety.Simulation(Path(tmp.name)/"new", self.plans["minimum"], caps)

    def test_default_denies_and_locks_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            old = Path(root)/"old"
            old.mkdir()
            for lock in ("attempt.lock", "submission.lock"):
                (old/lock).write_bytes(b"consumed")
            with self.assertRaises(FileExistsError):
                safety.Simulation(old, self.plans["minimum"])
            sim = safety.Simulation(Path(root)/"new", self.plans["minimum"])
            self.assertEqual(sim.step("run", sim.queue[0][0]), "authorization")
            self.assertEqual(sim.status()["committed_slots"], 0)
            for lock in ("attempt.lock", "submission.lock"):
                self.assertEqual((old/lock).read_bytes(), b"consumed")

    def test_independent_caps(self):
        for field, reason in (("authorized", "authorization"), ("total", "total"), ("per_case", "per_case"),
                              ("per_run", "per_run")):
            sim = self.journal(**{field: 1})
            self.assertEqual(sim.step("one", sim.queue[0][0]), "received")
            self.assertEqual(sim.step("one", sim.queue[1][0]), reason)
            self.assertEqual(sim.status()["committed_slots"], 1)
        for field in ("request_bytes", "output_tokens"):
            sim = self.journal(**{field: 1})
            self.assertEqual(sim.step("one", sim.queue[0][0]), field)
            self.assertEqual(sim.status()["committed_slots"], 0)
        with self.assertRaises(ValueError):
            safety.Caps(authorized=-1)

    def test_interruption_never_retries(self):
        for outcome, sent in (("interrupt_before", 0), ("interrupt_after", 1)):
            sim = self.journal()
            sim.step("one", sim.queue[0][0], outcome)
            resumed = safety.Simulation(sim.path.parent, self.plans["minimum"], sim.caps, resume=True)
            self.assertEqual(resumed.step("two", sim.queue[0][0]), "unresolved")
            self.assertEqual(resumed.step("two", sim.queue[1][0]), "unresolved")
            status = resumed.status()
            self.assertTrue(status["pending"])
            self.assertEqual((status["committed_slots"], status["simulated_transmissions"]), (1, sent))

    def test_exact_resume_and_duplicate_prevention(self):
        sim = self.journal(per_run=1, total=2)
        sim.step("one", sim.queue[0][0])
        args = sim.path.parent, self.plans["minimum"]
        with self.assertRaises(ValueError):
            safety.Simulation(*args, replace(sim.caps, total=3), resume=True)
        with self.assertRaises(ValueError):
            safety.Simulation(sim.path.parent, self.plans["full"], sim.caps, resume=True)
        resumed = safety.Simulation(*args, sim.caps, resume=True)
        self.assertEqual(resumed.step("one", sim.queue[1][0]), "per_run")
        with self.assertRaises(ValueError):
            resumed.step("two", sim.queue[0][0])
        with self.assertRaises(ValueError):
            resumed.step("two", sim.queue[2][0])
        self.assertEqual(resumed.step("two", sim.queue[1][0]), "received")
        self.assertEqual(sim.step("three", sim.queue[2][0]), "total")

    def test_failures_and_early_stop(self):
        for outcome in safety.FAILURES:
            sim = self.journal()
            self.assertEqual(sim.step("one", sim.queue[0][0], outcome), outcome)
            self.assertEqual(sim.step("two", sim.queue[1][0]), outcome)
            status = sim.status()
            self.assertEqual((status["simulated_transmissions"], status["simulated_successes"]), (1, 0))
            self.assertEqual(status["external_attempts"], 0)
        sim = self.journal()
        sim.stop()
        self.assertEqual(sim.step("one", sim.queue[0][0]), "manual")
        self.assertEqual(sim.status()["committed_slots"], 0)

    def test_estimate_and_monetary_cap(self):
        rates = plans.Prices("1", "2")  # Arbitrary test units.
        self.assertEqual(rates.cost(1000, 500), Decimal("0.002"))
        for rate in ("NaN", "1e9", "-1", "0.0000000001"):
            with self.assertRaises(ValueError):
                safety.Caps(prices=plans.Prices(rate, "0"))
        with self.assertRaises(ValueError):
            safety.Caps(max_usd="1")
        first = self.plans["minimum"]["requests"][0]
        exact = str(rates.cost(first["request_bytes"], 8192))
        sim = self.journal(prices=rates, max_usd=exact)
        self.assertEqual(sim.step("one", sim.queue[0][0]), "received")
        self.assertEqual(sim.step("one", sim.queue[1][0]), "max_usd")
        self.assertEqual(sim.status()["reserved_usd"], exact)
        self.assertIsNone(sim.status()["actual_usd"])
