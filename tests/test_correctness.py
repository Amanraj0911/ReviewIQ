"""Independent arithmetic and integrity checks for the offline requirement benchmark."""
from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import hashlib
from io import StringIO
import itertools
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark.correctness import history
from benchmark.correctness.__main__ import main
from benchmark.correctness.observations import (
    Citation, Configuration, Judgment, Observation, Prediction, Run, assessment_digest, baseline,
)
from benchmark.correctness.report import inventory, markdown
from benchmark.correctness.scoring import compare, evaluate
from benchmark.correctness.suite import ROOT, VERSION, load, read, validate


def micro(report):
    return {k: v["value"] for k, v in report["micro"]["metrics"].items()}


def observed(suite, key, *statuses):
    predictions = [Prediction(criterion=i, status=s) for i, s in enumerate(statuses, 1) if s]
    return Run(schema_version="observations-v1", dataset=VERSION, fingerprint=suite.fingerprint,
               split="all", case=key, strategy="recorded", configuration=Configuration(),
               cases={key: Observation(generation="received", assessments=predictions, findings=0)})


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.inputs = read(ROOT / "inputs.json")
        self.labels = read(ROOT / "labels.json")

    def test_frozen_inventory_and_presentation_order(self):
        suite = load()
        self.assertEqual(suite.fingerprint, "2f5bc8b57a47b9d79a18e6a540755050bc5ab8baf4f2d77220f482492ee32fe4")
        self.labels["req-001"]["requirements"].reverse()
        rev = validate(dict(reversed(self.inputs.items())), self.labels)
        self.assertEqual(rev.fingerprint, suite.fingerprint)
        self.assertEqual(list(rev.cases), sorted(self.inputs))
        self.assertEqual(inventory(suite)["groups"]["all"]["classes"], dict(met=26, gap=19, unverified=10))
        self.labels["req-002"]["requirements"][0]["explanation"] += " Reviewed."
        self.assertNotEqual(validate(self.inputs, self.labels).fingerprint, suite.fingerprint)

    def test_splits_and_no_label_fields(self):
        suite = load()
        dev = suite.select("dev")
        heldout = suite.select("heldout")
        for rows in (dev, heldout):
            self.assertEqual(Counter(c.labels.language for c in rows.values()), {"C#": 8, "Python": 8})
            for c in rows.values():
                visible = c.review_input.model_dump_json()
                for field in ("verdict", "requirements", "alternatives", "explanation", "split", "family"):
                    self.assertNotIn(f'"{field}"', visible)
                for t in c.labels.requirements:
                    self.assertTrue(all(sum(len(s.points()) for s in group) <= 5 for group in t.alternatives))
        for attr in ("family", "repository_id", "domain"):
            self.assertFalse({getattr(c.labels, attr) for c in dev.values()} &
                             {getattr(c.labels, attr) for c in heldout.values()})
        with self.assertRaises(ValueError):
            suite.select("heldout", "req-001")

    def test_overlap_by_family_and_by_renamed_duplicate(self):
        self.labels["req-002"]["split"] = "heldout"
        with self.assertRaisesRegex(ValueError, "overlap"):
            validate(self.inputs, self.labels)
        self.labels["req-002"].update(family="another", repository_id=8200)
        self.inputs["req-002"]["repository_id"] = 8200
        self.inputs["req-033"] = deepcopy(self.inputs["req-002"])
        self.labels["req-033"] = deepcopy(self.labels["req-002"])
        self.labels["req-033"].update(split="dev", family="other", repository_id=8201)
        self.inputs["req-033"]["repository_id"] = 8201
        with self.assertRaisesRegex(ValueError, "overlap"):
            validate(self.inputs, self.labels)

    def test_bad_criterion_and_missing_or_invalid_truth(self):
        entry = self.labels["req-001"]
        for change in ({"criterion": 2}, {"verdict": "pass"}, {"alternatives": []},
                       {"alternatives": [[]]}, {"behavior": ""}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                labels = deepcopy(self.labels)
                labels["req-001"]["requirements"][0].update(change)
                validate(self.inputs, labels)
        entry["requirements"].pop()
        with self.assertRaises(ValueError):
            validate(self.inputs, self.labels)
        del self.labels["req-001"]
        with self.assertRaises(ValueError):
            validate(self.inputs, self.labels)

    def test_duplicate_input_ids_and_json_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "bad.json"
            p.write_text('{"req-001": {}, "req-001": {}}')
            with self.assertRaises(ValueError):
                read(p)
        self.inputs["req-001"]["criteria"][0]["criterion"] = 2
        with self.assertRaises(ValueError):
            validate(self.inputs, self.labels)

    def test_provenance_patch_and_range_validation(self):
        item, gold = self.inputs["req-001"], self.labels["req-001"]
        span = gold["requirements"][0]["alternatives"][0][0]
        for field, change in ((span, {"end": 99}), (span, {"start": 0}), (span, {"path": "ghost.cs"}),
                              (span, {"side": "old"}), (gold, {"head": item["base"]}),
                              (item, {"base": "0" * 64}), (item["files"][0], {"patch": "@@ -1 +1 @@\n-x\n+y"}),
                              (item, {"files": []}), (item, {"previous_paths": {"Queue.cs": "bad.cs"}})):
            with self.subTest(change=change), patch.dict(field, change), self.assertRaises(ValueError):
                validate(self.inputs, self.labels)
        self.assertIn("LegacyCredit.cs", load().cases["req-017"].lines["base"])
        self.assertNotIn("Consume.cs", load().cases["req-025"].lines["head"])

    def test_leakage_guard(self):
        item = self.inputs["req-001"]
        for extra in ({"expected": "met"}, {"title": "AC1 = Met"}, {"limitations": ["Verdict: gap"]},
                      {"title": self.labels["req-001"]["requirements"][0]["explanation"]}):
            with self.subTest(extra=extra), patch.dict(item, extra), self.assertRaises(ValueError):
                validate(self.inputs, self.labels)

    def test_paired_rejection_and_equivalent_calls(self):
        cases = load().cases
        row = cases["req-001"]
        self.assertEqual([t.verdict for t in row.labels.requirements], ["met", "gap"])
        self.assertEqual(row.lines["head"]["Queue.cs"][5], cases["req-013"].lines["head"]["Queue.cs"][1])
        self.assertEqual(cases["req-013"].labels.requirements[0].verdict, "unverified")
        for key, expected in (("req-021", "gap"), ("req-022", "met")):
            c = cases[key]
            self.assertNotIn("Validate", "".join(c.lines["head"]["Dispatch.cs"]))
            self.assertIn("Validate", c.lines["head"]["Rules.cs"][0])
            self.assertEqual(c.labels.requirements[0].verdict, expected)


class ScoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite = load()

    def test_historical_controls(self):
        for arm, counts, rates, refs in (("v4", [1, 2, 1, 0], [.75, .5, 1, 2/3], 15),
                                        ("v5", [0, 3, 0, 1], [.75, None, 0, 0], 16)):
            report = evaluate(history.suite(), history.recorded(arm))
            n, m = report["micro"]["counts"], micro(report)
            self.assertEqual([n[k] for k in ("tp", "tn", "fp", "fn")], counts)
            self.assertEqual([m[k] for k in ("accuracy", "precision", "recall", "f1")], rates)
            self.assertEqual((n["valid"], n["citations"], n["correct"]), (refs, refs, 3))
        item = report["cases"][history.KEY]
        self.assertEqual(item["findings"], 0)
        ac3 = item["criteria"][2]
        self.assertEqual((ac3["outcome"], ac3["correct"], ac3["support"]), ("fn", False, "contradicted"))

    def test_server_failure_is_not_four_wrong_predictions(self):
        report = evaluate(history.suite(), history.recorded("failure"))
        counts, rates = report["micro"]["counts"], micro(report)
        self.assertEqual((counts["fn"], counts["defect_provider_failure"], counts["unresolved"]), (0, 1, 4))
        self.assertEqual(rates["provider_failure_rate"], 1)
        for k in ("model_accuracy", "resolved_accuracy", "recall", "precision", "f1", "citation_validity"):
            self.assertIsNone(rates[k])
        for k in ("accuracy", "delivery_coverage", "assessment_coverage", "end_to_end_recall"):
            self.assertEqual(rates[k], 0)

    def test_hand_calculated_baselines_and_macro(self):
        self.check_baselines("dev", 16, 27, 12, 10, 5)

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_ALL_SPLITS") == "1", "includes held-out baseline scoring")
    def test_all_split_baselines(self):
        self.check_baselines("all", 32, 55, 26, 19, 10)

    def check_baselines(self, split, cases, total, met, gaps, unknown):
        for arm, expected in (
            ("met", (met/total, None, 0, 0, 0)),
            ("gap", (gaps/total, gaps/(met+gaps), 1, 2*gaps/(met+2*gaps), 1)),
            ("unverified", (unknown/total, None, None, None, 0)),
            ("oracle", (1, 1, 1, 1, 1)),
        ):
            report = evaluate(self.suite, baseline(self.suite, arm, split))
            rates = micro(report)
            self.assertEqual(tuple(rates[k] for k in ("accuracy", "precision", "recall", "f1",
                                                     "end_to_end_recall")), expected)
            self.assertIsNone(rates["provider_failure_rate"])
            self.assertEqual(sum(c["counts"]["criteria"] for c in report["categories"].values()), total)
        report = evaluate(self.suite, baseline(self.suite, "gap", split))
        self.assertEqual(micro(report)["end_to_end_precision"], gaps/total)
        self.assertEqual(report["macro"]["accuracy"]["cases"], cases)
        self.assertNotEqual(report["macro"]["accuracy"]["value"], gaps/total)
        self.assertEqual(report["categories"]["quantity"]["counts"]["fp"], 2)

    def test_unverified_and_rejection_are_distinct(self):
        for status in ("unknown", "unverified", None, "rejected", "invalid"):
            run = observed(self.suite, "req-005", "gap", status)
            report = evaluate(self.suite, run)
            counts, rates = report["micro"]["counts"], micro(report)
            self.assertEqual((rates["recall"], rates["end_to_end_recall"]), (1, .5))
            self.assertEqual((rates["resolved_accuracy"], rates["accuracy"]), (1, .5))
            self.assertEqual((rates["f1"], rates["end_to_end_f1"]), (1, 2/3))
            self.assertEqual((counts["fn"], counts["unresolved_defects"]), (0, 1))
            self.assertEqual(counts["defect_unverified"], int(status in ("unknown", "unverified")))
        run = observed(self.suite, "req-005", "rejected")
        counts = evaluate(self.suite, run)["micro"]["counts"]
        self.assertEqual((counts["defect_rejected"], counts["defect_missing"]), (1, 1))

    def test_no_actual_positives_and_insufficient_evidence(self):
        report = evaluate(self.suite, observed(self.suite, "req-002", "met", "met"))
        for name in ("precision", "recall", "end_to_end_recall", "f1", "false_negative_rate"):
            self.assertIsNone(micro(report)[name])
        r = evaluate(self.suite, observed(self.suite, "req-014", "unknown"))
        self.assertEqual(micro(r)["insufficient_identification"], .5)
        self.assertEqual(micro(r)["delivery_coverage"], .5)
        self.assertEqual(micro(r)["assessment_coverage"], 0)
        self.assertEqual(micro(r)["accuracy"], .5)
        self.assertEqual(micro(r)["model_accuracy"], 1)
        self.assertIsNone(micro(r)["resolved_accuracy"])

    def test_failure_exclusions(self):
        run = observed(self.suite, "req-001")
        row = run.cases["req-001"]
        for state in ("generation_failure", "skipped", "missing"):
            row.generation = state
            result = evaluate(self.suite, run)
            self.assertEqual(result["micro"]["counts"]["defect_" + state], 1)
            self.assertEqual(micro(result)["generation_failure_rate"], 1 if state == "generation_failure" else None)
        row.assessments.append(Prediction(criterion=1, status="gap"))
        with self.assertRaises(ValueError):
            evaluate(self.suite, run)

    def test_production_unknown_fallbacks_do_not_earn_credit(self):
        for origin in ("rejected", "missing", "model_unknown"):
            run = observed(self.suite, "req-013")
            run.cases["req-013"].assessments = [Prediction(criterion=1, status="unknown", origin=origin)]
            report = evaluate(self.suite, run)
            self.assertEqual(micro(report)["accuracy"], int(origin == "model_unknown"))
            self.assertEqual(micro(report)["delivery_coverage"], int(origin == "model_unknown"))
        with self.assertRaises(ValueError):
            Prediction(criterion=1, status="gap", origin="missing")

    def test_recorded_mixed_reliability_and_token_coverage(self):
        run = baseline(self.suite, "met", "dev")
        run.strategy = "recorded"
        run.configuration = Configuration(prompt="fixture", top_k=5)
        run.cases["req-001"] = Observation(generation="provider_failure", http_status=503)
        run.cases["req-002"] = Observation(generation="skipped")
        run.cases["req-003"].input_tokens = 80
        result = evaluate(self.suite, run)
        self.assertEqual(micro(result)["provider_failure_rate"], 1/15)
        self.assertEqual(micro(result)["delivery_coverage"], 23/27)
        self.assertEqual(result["micro"]["counts"]["input_tokens_reports"], 1)
        self.assertEqual(result["cases"]["req-003"]["telemetry"]["input_tokens"], 80)

    def test_invalid_observations(self):
        for number in (1, 3):
            run = observed(self.suite, "req-001", "gap")
            run.cases["req-001"].assessments.append(Prediction(criterion=number, status="met"))
            with self.assertRaises(ValueError):
                evaluate(self.suite, run)
        for fields in (dict(criterion=True, status="met"), dict(criterion=1, status="maybe")):
            with self.assertRaises(ValueError):
                Prediction(**fields)
        for key in ("case", "fingerprint", "dataset"):
            run = observed(self.suite, "req-001", "met")
            setattr(run, key, "bad")
            with self.assertRaises(ValueError):
                evaluate(self.suite, run)
        run = baseline(self.suite, "oracle", "dev")
        del run.cases["req-001"]
        with self.assertRaises(ValueError):
            evaluate(self.suite, run)

    def test_exhaustive_two_criterion_outcomes(self):
        for verdicts in itertools.product(("gap", "met", "unknown", None, "invalid", "rejected"), repeat=2):
            report = evaluate(self.suite, observed(self.suite, "req-001", *verdicts))
            rates = micro(report)
            self.assertEqual(rates["accuracy"], ((verdicts[0] == "met") + (verdicts[1] == "gap")) / 2)
            self.assertEqual(rates["end_to_end_recall"], int(verdicts[1] == "gap"))
            self.assertTrue(all(v is None or 0 <= v <= 1 for v in rates.values()))

    def test_location_sets_and_human_support_are_independent(self):
        # A development example with a second synthetic alternative, local to this test.
        key = "req-009"
        self.suite = deepcopy(self.suite)
        item = self.suite.cases[key]
        truth = item.labels.requirements[0]
        span = truth.alternatives[0][0]
        truth.alternatives.append([span.model_copy(update={"start": 3})])
        for alternative in truth.alternatives:
            run = observed(self.suite, key, "met")
            row = run.cases[key]
            answer = row.assessments[0]
            answer.citations = []
            for span in alternative:
                for side, path, line in sorted(span.points()):
                    text = item.lines[side][path][line-1]
                    answer.citations.append(Citation(repository_id=item.labels.repository_id, side=side,
                        revision=getattr(item.labels, side), path=path, line=line,
                        quote_sha256=hashlib.sha256(text.encode()).hexdigest()))
            rates = micro(evaluate(self.suite, run))
            for metric in ("citation_validity", "citation_relevance", "evidence_completeness"):
                self.assertEqual(rates[metric], 1)
            self.assertIsNone(rates["behavioral_support"])
            self.assertEqual(rates["accuracy"], 0)
            answer.reason_sha256 = hashlib.sha256(b"Unsupported assertion").hexdigest()
            row.judgments.append(Judgment(criterion=1, assessment_sha256=assessment_digest(self.suite, key, answer),
                                          support="contradicted"))
            self.assertEqual(micro(evaluate(self.suite, run))["behavioral_support"], 0)
            answer.status = "gap"
            with self.assertRaises(ValueError):
                evaluate(self.suite, run)
            row.judgments = []
            answer.citations = [answer.citations[0]] * 3
            self.assertEqual(micro(evaluate(self.suite, run))["evidence_completeness"], 0)
            for change in ({"repository_id": 123}, {"revision": "other"}, {"line": 0},
                           {"line": 100}, {"quote_sha256": "wrong"}, {"path": "missing"}):
                old = answer.citations
                answer.citations = [old[0].model_copy(update=change)]
                self.assertEqual(micro(evaluate(self.suite, run))["citation_validity"], 0)
                answer.citations = old

    def test_irrelevant_valid_reference(self):
        row = self.suite.cases["req-001"]
        run = observed(self.suite, "req-001", "met")
        quote = row.lines["head"]["Rule.cs"][1]
        run.cases["req-001"].assessments[0].citations = [
            Citation(repository_id=row.labels.repository_id, side="head", revision=row.labels.head,
                     path="Rule.cs", line=2, quote_sha256=hashlib.sha256(quote.encode()).hexdigest())]
        m = micro(evaluate(self.suite, run))
        self.assertEqual((m["citation_validity"], m["citation_relevance"], m["evidence_completeness"]), (1, 0, 0))

    def test_order_and_mismatched_comparisons(self):
        left = baseline(self.suite, "met", "dev")
        report = evaluate(self.suite, left)
        left.cases = dict(reversed(left.cases.items()))
        for row in left.cases.values():
            row.assessments.reverse()
        self.assertEqual(evaluate(self.suite, left), report)
        other = evaluate(self.suite, baseline(self.suite, "gap", "dev", "req-001"))
        for incompatible in (other, dict(report, fingerprint="other"), dict(report, scoring="other")):
            with self.assertRaises(ValueError):
                compare(report, incompatible)
        v4, v5 = (evaluate(history.suite(), history.recorded(arm)) for arm in ("v4", "v5"))
        pair = compare(v4, v5)
        self.assertEqual([p["change"] for p in pair["criteria"]], [0, 1, -1, 0])
        self.assertEqual(pair["delta"]["accuracy"], 0)
        self.assertEqual(pair["delta"]["recall"], -1)
        self.assertIsNone(pair["delta"]["precision"])
        self.assertIn("1 regressed", markdown(pair))


class CLITests(unittest.TestCase):
    def test_inspect_inputs_and_answers_are_separate(self):
        with redirect_stdout(StringIO()) as source:
            main(["inspect", "req-001"])
        with redirect_stdout(StringIO()) as labels:
            main(["inspect", "req-001", "--answers"])
        self.assertEqual(json.loads(source.getvalue()), read(ROOT/"inputs.json")["req-001"])
        self.assertEqual(json.loads(labels.getvalue()), read(ROOT/"labels.json")["req-001"])

    def test_clean_checkout_replay_and_comparison(self):
        with (tempfile.TemporaryDirectory() as directory, redirect_stdout(StringIO()),
              redirect_stderr(StringIO()), patch("socket.socket.connect", side_effect=AssertionError),
              patch("benchmark.correctness.history._saved", side_effect=AssertionError),
              patch("benchmark.correctness.__main__.OUTPUT", Path(directory))):
            root = Path(directory)
            self.assertEqual(main(["validate", "--split", "dev", "--json"]), 0)
            for name in ("v4", "v5", "failure"):
                out = root / name
                main(["history", name, "--out", str(out)])
                replay = root / (name + "-again")
                main(["score", str(out / "observations.json"), "--out", str(replay)])
                for f in ("observations.json", "summary.json", "summary.md"):
                    self.assertEqual((out/f).read_bytes(), (replay/f).read_bytes())
            main(["compare", str(root/"v4/observations.json"), str(root/"v5/observations.json"),
                  "--out", str(root/"pair")])
            self.assertEqual(read(root/"pair/summary.json")["improved"], 1)
            with self.assertRaises(SystemExit):
                main(["history", "v5", "--out", str(out)])
            with self.assertRaises(SystemExit):
                main(["validate", "--out", str(root.parent/"outside")])

    def test_recorded_cli_with_no_answers(self):
        run = observed(load(), "req-001")
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(StringIO()) as buf:
            path = Path(directory) / "answers.json"
            path.write_text(json.dumps(run.model_dump()))
            main(["score", str(path), "--json"])
            report = json.loads(buf.getvalue())
            self.assertEqual(report["micro"]["counts"]["actual_missing"], 2)
            self.assertEqual(micro(report)["accuracy"], 0)
