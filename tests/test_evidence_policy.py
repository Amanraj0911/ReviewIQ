"""Offline policy checks with synthetic snapshots, ranked results and model responses."""
from dataclasses import replace
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from reviewiq import engine, store
from reviewiq.embeddings import EmbeddingError
from reviewiq.evidence import reference_id
from reviewiq.knowledge import KnowledgeError
from reviewiq.postgres import DatabaseUnavailable
from reviewiq.review_context import ContextBudget, Retrieval, assemble
import test_review_context as fixture
from test_review_context import BASE, HEAD, PATCH, SOURCES, answer, assessment, request


def empty(*args):
    return answer(*args) | dict(results=[])


def changed(ctx, kind="add"):
    return next(ref for ref, line in ctx.catalog.entries.items() if line.kind == kind)


def validate(ctx, raw, **kwargs):
    diagnostics = {}
    checks, findings, rejected = engine.validate_persistent(ctx, raw, diagnostics=diagnostics, **kwargs)
    return [c["status"] for c in checks], findings, rejected, diagnostics


class EvidencePolicyTests(unittest.TestCase):
    build = fixture.AssemblyTests.build

    def test_empty_is_success_without_support_and_never_implies_gap(self):
        ctx = self.build(search=empty)
        states, findings, rejected, diag = validate(ctx, [])
        self.assertEqual((states, findings, rejected), (["unknown"], [], 0))
        criterion, = diag["availability"]["criteria"]
        self.assertEqual((criterion["scope"], criterion["head"]["status"]), ("degraded", "empty"))
        self.assertEqual(criterion["head"]["reason_codes"], ["NO_MATCHES"])
        self.assertTrue(criterion["mandatory_complete"])
        self.assertEqual(diag["outcomes"][0]["origin"], "missing")
        states, findings, rejected, diag = validate(ctx, assessment([], "gap"))
        self.assertEqual((states, findings, rejected), (["unknown"], [], 1))
        self.assertEqual(diag["outcomes"][0]["rejection_codes"], ["MISSING_EVIDENCE"])
        self.assertEqual(validate(ctx, assessment([changed(ctx)], "gap"))[0], ["gap"])

    def test_irrelevant_high_and_negative_scores_never_vote(self):
        for score in (1.0, 0.0, -0.8):
            def search(*args):
                result = answer(*args)
                result["results"][0]["similarity"] = score
                return result
            ctx = self.build(request(criteria=["Export a tide chart."]), search=search)
            states, _, _, diag = validate(ctx, [])
            self.assertEqual(states, ["unknown"])
            head = diag["availability"]["criteria"][0]["head"]
            self.assertEqual(head["scores"], [dict(rank=1, score=score)])
            self.assertIn("CANDIDATES_UNASSESSED", head["reason_codes"])
            self.assertEqual(validate(ctx, assessment([], "met"))[:3], (["unknown"], [], 1))

    def test_removed_call_survives_search_miss_and_base_cannot_establish_met(self):
        ctx = self.build()
        self.assertEqual({h["path"] for s in ctx.report["retrieval"]["searches"] for h in s["hits"]},
                         {"Rules.cs"})
        self.assertIn("CanRetry", ctx.catalog.entries[changed(ctx, "del")].quote)
        states, _, _, diag = validate(ctx, assessment([changed(ctx, "del")]))
        self.assertEqual((states, diag["breakdown"]), (["unknown"], {"HISTORICAL_ONLY": 1}))
        self.assertEqual(diag["availability"]["mandatory_selected"], 5)
        self.assertIn("HEAD_AVAILABLE", diag["availability"]["reason_codes"])

    def test_provider_unavailable_keeps_citable_inline_addition(self):
        class Unavailable:
            @property
            def identity(self):
                raise EmbeddingError("private failure detail")
        ctx = self.build(provider=Unavailable())
        new = changed(ctx)
        raw = assessment([changed(ctx, "del"), new], "gap")
        raw[0]["finding"] = dict(title="Check retry", anchor=new)
        states, findings, rejected, diag = validate(ctx, raw)
        self.assertEqual((states, findings[0]["placement"], rejected), (["gap"], "inline", 0))
        data = diag["availability"]
        self.assertEqual(data["scope"], "degraded")
        self.assertTrue(data["mandatory_complete"])
        self.assertIn("PROVIDER_UNAVAILABLE", data["reason_codes"])
        self.assertIn("SUPPORT_UNAVAILABLE", data["reason_codes"])
        self.assertNotIn("private failure detail", json.dumps(diag))

    def test_incomplete_mandatory_blocks_even_a_verified_head_line(self):
        pr = request({"f": "@@ -1 +1 @@\n-a\n+x\n@@ -3 +3 @@\n-c\n+y"}, criteria=["A", "B", "C"])
        ctx = self.build(pr, dict(base={"f": "a\nb\nc"}, head={"f": "x\nb\ny"}),
                         budget=ContextBudget(changed=4))
        data = ctx.report["availability"]
        self.assertEqual((data["scope"], data["mandatory_selected"], data["mandatory_omitted_by_budget"]),
                         ("incomplete", 2, 2))
        self.assertEqual(data["affected"], [dict(reason="BUDGET_EXHAUSTED", limit="changed",
                         file_number=1, hunk=2, coordinates=(("base", "f", 3), ("head", "f", 3)))])
        self.assertEqual(data["criteria"][0]["head"]["status"], "not_run")
        with self.assertRaisesRegex(ValueError, "Incomplete mandatory"):
            validate(ctx, [])
        raw = assessment([changed(ctx)]) + [assessment([changed(ctx)], "gap")[0] | dict(criterion=2),
                                            assessment([], "unknown")[0] | dict(criterion=3)]
        states, findings, rejected, diag = validate(ctx, raw, on_incomplete="unknown")
        self.assertEqual((states, findings, rejected), (["unknown"]*3, [], 2))
        self.assertEqual(diag["breakdown"], {"MANDATORY_INCOMPLETE": 2})
        self.assertEqual(diag["model_unknown"], [3])
        with self.assertRaises(ValueError):
            validate(ctx, raw, on_incomplete="ignore")

    def test_unrepresented_path_blocks_the_whole_scope(self):
        ctx = self.build(sources=SOURCES | {"head": SOURCES["head"] | {"other": "more"}})
        data = ctx.report["availability"]
        self.assertEqual(data["affected"], [dict(path="other", reason="UNREPRESENTED_CHANGES")])
        self.assertFalse(ctx.report["complete"])
        self.assertEqual(validate(ctx, assessment([changed(ctx)]), on_incomplete="unknown")[2], 1)

    def test_invalid_coordinates_and_database_failures_are_explained_before_reraise(self):
        diagnostics = {}
        with self.assertRaises(KnowledgeError):
            self.build(request({"Ledger.cs": PATCH.replace("-2,6", "-90,6")}), diagnostics=diagnostics)
        data = diagnostics["availability"]
        self.assertEqual(data["scope"], "incomplete")
        location, = data["affected"]
        self.assertEqual((location["reason"], location["old_start"]), ("INVALID_PROVENANCE", 90))
        with self.assertRaises(DatabaseUnavailable):
            assemble(request(), None, None, diagnostics=diagnostics)
        self.assertIn("DATABASE_UNAVAILABLE", diagnostics["availability"]["reason_codes"])

    def test_foreign_review_unknown_id_and_wrong_source_metadata(self):
        ctx = self.build()
        for ref in ("unknown", changed(self.build())):
            self.assertEqual(validate(ctx, assessment([ref]))[3]["breakdown"], {"INVALID_EVIDENCE_ID": 1})
        line = ctx.catalog.entries[changed(ctx)]
        for code, altered in (("INVALID_SOURCE_ROLE", replace(line, source_type="repository")),
                              ("REVISION_MISMATCH", replace(line, revision=BASE)),
                              ("SOURCE_MISMATCH", replace(line, repository_id=72))):
            ref = reference_id(ctx.catalog.review_id, altered)
            corrupt = replace(ctx, catalog=replace(ctx.catalog, entries={ref: altered}))
            self.assertEqual(validate(corrupt, assessment([ref]))[3]["breakdown"], {code: 1})

    def test_invalid_support_distinguishes_discarded_failed_and_unattempted_searches(self):
        def mismatch(*args):
            result = answer(*args)
            if args[3] == HEAD:
                result["sha"] = BASE
            return result
        diag = {}
        with self.assertRaises(KnowledgeError):
            self.build(request(criteria=["First", "Second"]), search=mismatch, diagnostics=diag)
        data = diag["availability"]
        first, second = data["criteria"]
        self.assertEqual(data["scope"], "incomplete")
        self.assertEqual(data["affected"], [dict(reason="INVALID_PROVENANCE", criterion=1,
                                                 side="head", revision=HEAD)])
        self.assertEqual(first["base"]["candidate_count"], 1)
        self.assertEqual(first["base"]["selected_evidence"], 0)
        self.assertIn("SUPPORT_DISCARDED", first["base"]["reason_codes"])
        self.assertEqual(first["head"]["status"], "invalid_provenance")
        self.assertEqual(second["base"]["status"], "not_run")
        self.assertNotIn("CanRetry", json.dumps(diag))

    def test_mixed_support_and_outcome_origins(self):
        pr = request(criteria=["No hits", "Partial index", "Offline", "Available"])

        def search(*args):
            _, _, _, sha, text, *_ = args
            if text == "No hits":
                return empty(*args)
            if text == "Partial index" and sha == HEAD:
                raise KnowledgeError("Incomplete embedding coverage for this revision, strategy and model.")
            if text == "Offline":
                raise DatabaseUnavailable()
            return answer(*args)

        ctx = self.build(pr, search=search)
        raw = [assessment([], "unknown")[0], assessment([], "gap")[0] | dict(criterion=2),
               assessment([changed(ctx)])[0] | dict(criterion=3)]
        states, _, _, diag = validate(ctx, raw)
        self.assertEqual(states, ["unknown", "unknown", "met", "unknown"])
        self.assertEqual([o["origin"] for o in diag["outcomes"]],
                         ["model_unknown", "rejected", "accepted", "missing"])
        criteria = diag["availability"]["criteria"]
        self.assertEqual([c["scope"] for c in criteria], ["degraded"]*3 + ["complete"])
        self.assertEqual([c["head"]["status"] for c in criteria],
                         ["empty", "incomplete_coverage", "database_unavailable", "ok"])
        self.assertIn("INCOMPLETE_COVERAGE", criteria[1]["reason_codes"])
        self.assertEqual(criteria[1]["base"]["status"], "ok")
        self.assertEqual(diag["availability"]["scope"], "degraded")
        self.assertEqual((diag["model_unknown"], diag["rejected_criteria"], diag["missing"]), ([1], [2], [4]))

    def test_sharing_reuses_lines_and_allows_references_across_criteria(self):
        ctx = self.build(request(criteria=["First", "Second"]))
        heads = [c["head"] for c in ctx.report["availability"]["criteria"]]
        self.assertEqual([h["selected_evidence"] for h in heads], [3, 3])
        self.assertEqual([h["reused_lines"] for h in heads], [0, 3])
        ref = ctx.report["retrieval"]["searches"][1]["hits"][0]["refs"][1]
        raw = assessment([ref])
        self.assertEqual(validate(ctx, raw + [raw[0] | dict(criterion=2)])[0], ["met", "met"])
        self.assertEqual(validate(ctx, assessment([ref, ref]))[3]["breakdown"], {"DUPLICATE_EVIDENCE_ID": 1})

    def test_deterministic_redacted_branch_scores_and_budget_omissions(self):
        def hybrid(*args):
            result = answer(*args)
            result["results"][0]["branches"] = dict(lexical=dict(score=7.5, matches=["hidden"]),
                                                      semantic=dict(score=-0.25))
            return result
        options = dict(search=hybrid, retrieval=Retrieval(strategy="hybrid", top_k=3),
                       budget=ContextBudget(base=0, surrounding=0))
        first, second = [validate(self.build(**options), assessment([], "unknown"))[3] for _ in range(2)]
        self.assertEqual(first, second)
        data = first["availability"]
        self.assertIn("SURROUNDING_TRUNCATED", data["reason_codes"])
        criterion, = data["criteria"]
        self.assertEqual((criterion["strategy"], criterion["top_k"]), ("hybrid", 3))
        base = criterion["base"]
        self.assertEqual(base["scores"], [dict(rank=1, score=.02, lexical=7.5, semantic=-.25)])
        self.assertEqual((base["omitted_lines"], base["exclusions"]), (3, {"base": 3}))
        self.assertEqual((base["candidate_count"], base["selected_candidates"], base["selected_evidence"]),
                         (1, 0, 0))
        self.assertIn("BUDGET_EXHAUSTED", base["reason_codes"])
        self.assertIn("NO_CITABLE_SUPPORT", base["reason_codes"])
        for value in ("hidden", "CanRetry", fixture.CRITERION, "Fixture only"):
            self.assertNotIn(value, json.dumps(first, allow_nan=False))

    def test_pure_deletion_does_not_invent_head_evidence(self):
        ctx = self.build(request({"f": "@@ -1 +0,0 @@\n-removed"}), dict(base={"f": "removed"}, head={}),
                         search=empty)
        data = ctx.report["availability"]
        self.assertEqual((data["mandatory_complete"], data["verified_base"], data["verified_head"]), (True, 1, 0))
        self.assertIn("HISTORICAL_ONLY", data["reason_codes"])
        for status in ("met", "gap"):
            states, findings, rejected, diag = validate(ctx, assessment([changed(ctx, "del")], status))
            self.assertEqual((states, findings, rejected), (["unknown"], [], 1))
            self.assertEqual(diag["breakdown"], {"HISTORICAL_ONLY": 1})

    def test_rejections_survive_detail_cap_and_duplicate_verdict(self):
        ctx = self.build()
        raw = assessment([changed(ctx)])
        _, _, rejected, diag = validate(ctx, raw*2)
        self.assertEqual((diag["outcomes"][0]["origin"], rejected), ("rejected", 1))
        self.assertEqual(diag["outcomes"][0]["rejection_codes"], ["DUPLICATE_CRITERION"])
        invalid = [dict(criterion=0)] * engine.MAX_REJECTION_DETAILS + assessment(["foreign"])
        diag = validate(ctx, invalid)[3]
        self.assertEqual(diag["omitted"], 1)
        self.assertEqual(diag["outcomes"][0]["rejection_codes"], ["INVALID_EVIDENCE_ID"])

    def test_historical_report_roundtrip_does_not_require_new_diagnostics(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, REVIEWIQ_DATA=directory):
            report = dict(id="historical", diagnostics=dict(missing=[1]), checks=[dict(status="unknown")])
            store.remember(report)
            validate(self.build(), [])
            self.assertEqual(store.lookup("historical"), report)
