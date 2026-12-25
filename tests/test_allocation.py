"""Synthetic, source-verified allocation and mock-only persistent service regressions."""
import json
import os
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from benchmark import allocation as bench, behavioral as fixtures, compression
from benchmark.correctness.suite import load
from reviewiq import allocation, behavioral, engine, persistent_prompt as prompt, review_context, store
from reviewiq.evidence_policy import EvidenceError
from reviewiq.knowledge import KnowledgeError
from reviewiq.persistent_review import PersistentRequest, PersistentReviewService
from reviewiq.preparation import PrepareRequest, PreparationService
from reviewiq.review_context import ContextBudget
from reviewiq.source_blocks import Boundaries, Span
from persistent_fixture import AI, GenerationRemote, answers
from test_behavioral import service_script
from test_compression import unpack
from test_embeddings import Fake
from test_preparation import Harness
from test_review_context import SOURCES, request


def adaptive(item, hits=None, **limits):
    return bench.assemble(item, allocation.ADAPTIVE, hits, ContextBudget(**limits))[0]


def selected(ctx, side, path):
    return {r["line"]: r["quote"] for r in ctx.report["evidence"] if r["side"] == side and r["path"] == path}


def with_files(files, criteria=("Check the operation.",)):
    return bench.example(files | {"edit.txt": "old"}, files | {"edit.txt": "new"}, criteria)


class StructureTests(unittest.TestCase):
    def spans(self, text, path="body.cs"):
        boundaries = Boundaries({"head": {path: text.split("\n")}})
        return boundaries.spans("head", path), boundaries.reasons

    def test_csharp_masks_literals_comments_and_tracks_nested_blocks(self):
        source = r'''bool Apply(int n)
{
    /* } { */
    char c = '}';
    string msg = "escaped \" }";
    string v = @"{{""}";
    // } {{
    if (n > 0) {
        switch (n) {
            case 2: return true;
            default: return false;
        }
    } else {
        return false;
    }
}'''
        spans, reasons = self.spans(source)
        self.assertEqual(reasons, {})
        self.assertIn(Span(1, 16, "method"), spans)
        self.assertIn(Span(9, 12, "branch"), spans)
        self.assertIn(Span(8, 15, "branch"), spans)
        self.assertNotIn(Span(8, 13, "branch"), spans)

    def test_braced_exception_chain_in_large_method(self):
        source = ("bool Update() {\n" + "    trace();\n"*50 +
                  "    try {\n        return Write();\n    } catch (Exception e) {\n"
                  "        return false;\n    } finally {\n        Close();\n    }\n}\n")
        ctx = adaptive(with_files({"update.cs": source}), [("update.cs", 55, 55)])
        self.assertEqual(set(selected(ctx, "head", "update.cs")), set(range(52, 59)))

    def test_uncertain_or_unsupported_boundaries_are_explicit(self):
        for source in ('if (a) {', 'x = $"value {f()}";', '/* {', 'var s = """{""";', '#if X'):
            spans, reasons = self.spans(source)
            self.assertEqual((spans, reasons["uncertain_syntax"]), ((), 1))
        self.assertEqual(self.spans("def bad(:", "x.py")[1]["uncertain_syntax"], 1)
        self.assertEqual(self.spans("a"*65536, "x.py")[1]["parse_limit"], 1)
        self.assertEqual(self.spans("echo hi", "x.sh")[1]["unsupported_language"], 1)

    def test_oversized_python_method_keeps_complete_enclosing_guard(self):
        source = "def transfer(order):\n" + "    trace(order)\n"*55 + (
            "    if order.valid:\n        if order.pending:\n            return False\n        charge(order)\n")
        ctx = adaptive(with_files({"op.py": source}), [("op.py", 59, 59)])
        for side in ("base", "head"):
            self.assertEqual(list(selected(ctx, side, "op.py")), [57, 58, 59, 60])
        self.assertGreater(ctx.report["allocation"]["boundaries"]["branch/full"], 0)

    def test_python_decorator_async_try_and_match(self):
        text = ("@task\nasync def update(x):\n    try:\n        match x:\n            case 1: return 2\n"
                "    except Exception:\n        return None")
        spans, _ = self.spans(text, "x.py")
        self.assertIn(Span(1, 7, "function"), spans)
        self.assertIn(Span(3, 7, "branch"), spans)
        self.assertIn(Span(4, 5, "branch"), spans)

    def test_bounded_window_does_not_claim_complete_implementation(self):
        text = "\n".join("statement " + str(i) for i in range(80))
        ctx = adaptive(with_files({"op.rb": text}), [("op.rb", 3, 60)])
        self.assertEqual(list(selected(ctx, "head", "op.rb")), [3, 4, 5, 6, 7])
        self.assertIn("unsupported_language", ctx.report["allocation"]["limits"])
        self.assertIn("SUPPORT_WINDOW_LIMIT", ctx.report["availability"]["reason_codes"])
        self.assertNotIn("BUDGET_EXHAUSTED", ctx.report["availability"]["reason_codes"])
        self.assertFalse(ctx.report["support_complete"])


class AllocationTests(unittest.TestCase):
    def test_coverage_audit_detects_swaps_despite_equal_totals(self):
        case = dict(policies={allocation.EXISTING: dict(labeled_coverage=[True, True, False, False]),
                              allocation.ADAPTIVE: dict(labeled_coverage=[True, False, True, False])})
        results = bench.coverage_audit(dict(dev={}, pressure={"sample": case}))
        self.assertEqual([(r["criterion"], r["category"]) for r in results["rows"]],
                         [(1, "both"), (2, "existing_only"), (3, "adaptive_only"), (4, "neither")])
        self.assertEqual(sum(results["counts"]["pressure"].values()), 4)

    def test_nearby_retrieved_import_preserved_without_following_it(self):
        source = load().select("dev", "req-029")["req-029"].review_input.sources["head"]
        item = with_files(source)
        ctx = adaptive(item, [("schedule.py", 1, 5)])
        self.assertIn("import lock", selected(ctx, "head", "schedule.py")[1])
        self.assertFalse(selected(ctx, "head", "rooms.py"))

    def test_renamed_shifted_methods_use_their_own_verified_intervals(self):
        item = bench.example({"old.py": "def start():\n    return False\n"},
                             {"new.py": "# moved\n\ndef start():\n    return True\n"},
                             ["Allow start."], {"new.py": "old.py"})
        ctx = adaptive(item, [])
        self.assertEqual(selected(ctx, "head", "new.py")[3], selected(ctx, "base", "old.py")[1])
        self.assertNotIn(1, selected(ctx, "head", "old.py"))
        self.assertIn("False", selected(ctx, "base", "old.py")[2])
        self.assertIn("True", selected(ctx, "head", "new.py")[4])

    def test_tight_budget_prioritizes_implementation_and_preserves_candidate_order(self):
        item = with_files({"op.py": "def op():\n    return 1\n", "test_op.py": "def test_op():\n    assert op()\n"})
        hits = [("test_op.py", 2, 2), ("op.py", 2, 2)]
        ctx = adaptive(item, hits, total=54)
        for side in ("base", "head"):
            self.assertEqual(set(selected(ctx, side, "op.py")), {1, 2})
            self.assertEqual(selected(ctx, side, "test_op.py"), {})
        for search in ctx.report["retrieval"]["searches"]:
            self.assertEqual([h["path"] for h in search["hits"]], ["test_op.py", "op.py"])
        roomy = adaptive(item, hits)
        self.assertEqual(set(selected(roomy, "head", "test_op.py")), {1, 2})

    def test_retry_successful_pending_duplicates_and_removed_call(self):
        item, offers, targets = bench.payment()
        before, calls, _ = bench.assemble(item, allocation.EXISTING, offers)
        ctx, again, _ = bench.assemble(item, allocation.ADAPTIVE, offers)
        self.assertEqual(calls, again)
        self.assertEqual(len(calls), 6)
        self.assertEqual([r for r in ctx.report["evidence"] if r["role"] == "changed"],
                         [r for r in before.report["evidence"] if r["role"] == "changed"])
        for side in ("base", "head"):
            for path, a, b in targets:
                self.assertEqual(set(selected(ctx, side, path)), set(range(a, b+1)))
            self.assertIn("payment.Pending", selected(ctx, side, "Ledger.cs")[3])
            self.assertIn("return false", selected(ctx, side, "Ledger.cs")[4])
            self.assertIn("payment.Failed", selected(ctx, side, "Policy.cs")[2])
            self.assertIn("!Begin", selected(ctx, side, "Service.cs")[2])
        self.assertIn("Policy.CanRetry", selected(ctx, "base", "Ledger.cs")[6])
        self.assertIn("return false", selected(ctx, "head", "Ledger.cs")[6])
        self.assertNotIn("Unrelated", json.dumps(ctx.report))
        self.assertEqual(ctx.report["allocation"]["pairing"]["complete_body_pairs"], 1)
        self.assertNotIn("payment", json.dumps(ctx.report["allocation"]).lower())
        self.assertEqual(len(ctx.report["allocation"]["coverage"]), 6)

    def test_equivalent_inline_and_early_return_replay(self):
        for key in ("req-001", "req-002"):
            ctx = adaptive(load().select("dev", key)[key].review_input)
            raw = fixtures.scripts(key, ctx)
            checks, findings, rejected = engine.validate_persistent(ctx, raw, with_behavior=True)
            self.assertEqual(rejected, 0)
            self.assertEqual(checks[1]["status"], "gap" if key == "req-001" else "met")
            self.assertEqual(bool(findings), key == "req-001")
            self.assertIn("worker.Run", selected(ctx, "head", "Queue.cs")[3])
            self.assertIn("!Start", selected(ctx, "head", "Queue.cs")[2])

    def test_overlapping_hits_reuse_with_distinct_revision_ids(self):
        item, offers, _ = bench.payment()
        ctx = adaptive(item, offers+[("Service.cs", 3, 6)])
        rows = ctx.report["evidence"]
        self.assertEqual(len(rows), len({(r["side"], r["path"], r["line"]) for r in rows}))
        self.assertGreater(ctx.report["allocation"]["reused_occurrences"], 0)
        refs = fixtures.refs(ctx)
        self.assertNotEqual(refs["base", "Service.cs", 5], refs["head", "Service.cs", 5])
        for search in ctx.report["retrieval"]["searches"]:
            ref = refs[search["side"], "Service.cs", 5]
            self.assertIn(ref, search["hits"][0]["refs"])
            self.assertIn(ref, search["hits"][3]["refs"])

    def test_large_fragment_competing_with_smaller_bodies(self):
        item, offers, targets = bench.competing()
        by_policy = bench.compare(item, offers, targets, repeats=2)["policies"]
        control, candidate = by_policy[allocation.EXISTING], by_policy[allocation.ADAPTIVE]
        self.assertLess(candidate["unique_lines"], control["unique_lines"])
        self.assertGreater(candidate["independent_blocks"]["complete"], control["independent_blocks"]["complete"])
        self.assertEqual(candidate["independent_blocks"]["complete"], 8)
        self.assertGreater(candidate["allocation"]["redistributed_bytes"], 0)
        self.assertGreater(candidate["allocation"]["limits"]["body_too_large"], 0)
        for policy in by_policy.values():
            self.assertEqual(len(policy["serialized"]), 4)
            self.assertTrue(all(r["admitted"] for r in policy["serialized"]))

    def test_tight_budget_gives_later_criteria_and_both_sides_a_turn(self):
        item = with_files({"one.py": "def early():\n    return long_operation()\n",
                           "two.py": "def late():\n    return 1\n"}, ["Early operation", "Late operation"])
        hits = {(i, s): [(path, 1, 2)] for i, path in enumerate(("one.py", "two.py"), 1)
                for s in ("base", "head")}
        ctx = adaptive(item, hits, total=8+4*14)
        self.assertTrue(all(r["citable"] for r in ctx.report["allocation"]["coverage"]))
        self.assertEqual(ctx.report["allocation"]["selected_by"]["fair_seed"], 4)
        self.assertLessEqual(ctx.report["budget"]["used"]["total"], 64)
        self.assertIn("BUDGET_EXHAUSTED", ctx.report["availability"]["reason_codes"])

    def test_borrow_idle_base_or_head_and_exact_raw_boundary(self):
        source = "def f():\n    return 42\n"
        item = with_files({"f.py": source})
        limit = 8+len(source.encode())
        for side, idle in (("base", "head"), ("head", "base")):
            hits = {(1, side): [("f.py", 2, 2)]}
            limits = {side: 1, idle: 100}
            ctx = adaptive(item, hits, total=limit, **limits)
            details = ctx.report["allocation"]
            self.assertEqual(details["remaining_bytes"], 0)
            self.assertEqual(details["borrowed_bytes"][side], len(source.encode())-1)
            self.assertEqual(list(selected(ctx, side, "f.py")), [1, 2])
            self.assertFalse(selected(ctx, idle, "f.py"))
            short = adaptive(item, hits, total=limit-1, **limits)
            self.assertLess(len(selected(short, side, "f.py")), 2)
            self.assertTrue(short.mandatory_complete)

    def test_spare_capacity_keeps_adjacent_context_when_pair_cannot_fit(self):
        base = "def task(x):\n    note(x)\n    value = x + 1\n    return value\n"
        head = base.replace("+ 1", "+ 2")
        item = bench.example({"a.py": base}, {"a.py": head}, ["Compute the value."])
        cap = len(base.encode())+len(head.encode())-len("def task(x):\n")
        ctx = adaptive(item, [], total=cap)
        for side in ("base", "head"):
            self.assertTrue({2, 3, 4} <= set(selected(ctx, side, "a.py")))
        detail = ctx.report["allocation"]
        self.assertEqual(detail["remaining_bytes"], 0)
        self.assertEqual(detail["selected_by"]["edit_neighbor"], 2)
        self.assertEqual(detail["blocks"]["partial"], 1)
        self.assertIn("SURROUNDING_TRUNCATED", ctx.report["availability"]["reason_codes"])

    def test_raw_changed_length_and_catalog_overflow_skip_search(self):
        for text, limits, reason in (("x", dict(changed=1), "changed"), ("x", dict(total=1), "total"),
                                     ("a"*3501, {}, "line_length"), ("x\n"*4096, {}, "catalog")):
            item = bench.example({}, {"new.py": text}, ["Check the change."])
            ctx, calls, _ = bench.assemble(item, allocation.ADAPTIVE, budget=ContextBudget(**limits))
            self.assertEqual(ctx.report["hunks"][0]["excluded_by"], reason)
            self.assertFalse(ctx.mandatory_complete)
            self.assertEqual((calls, ctx.report["evidence"]), ([], []))
            self.assertEqual(ctx.report["allocation"]["skipped"], "mandatory_budget")

    def test_rename_add_delete_unicode_tabs_and_non_citable_references(self):
        item = compression.edge_input()
        ctx = adaptive(item, [])
        prepared = fixtures.prepared(ctx, item.base)
        gen = prompt.build(prepared, evidence_format=prompt.GROUPED)
        data = unpack(json.loads(gen.prompt.split("\nDATA\n", 1)[1]))
        self.assertEqual(data["pull_request"]["previous_paths"], item.previous_paths)
        self.assertFalse(selected(ctx, "head", "obsolete.py"))
        self.assertFalse(selected(ctx, "base", "config.py"))
        self.assertIn("☃", selected(ctx, "head", "文書/notes.py")[2])
        self.assertEqual(selected(ctx, "head", "文書/notes.py")[3], " \t")
        self.assertNotIn(("head", "文書/notes.py", 3), fixtures.refs(gen.visible))
        pair = ctx.report["allocation"]["pairing"]
        self.assertEqual((pair["no_base_source"], pair["no_head_source"]), (1, 1))
        self.assertEqual(gen.visible.resolve("E0123456789A")[1], "INVALID_EVIDENCE_ID")

    def test_forged_or_omitted_ids_cannot_support_findings(self):
        item, offers, _ = bench.payment()
        control, _, _ = bench.assemble(item, allocation.EXISTING, offers)
        ctx = adaptive(item, offers, total=80)
        hidden = next(ref for ref in control.catalog.entries if ref not in ctx.catalog.entries)
        for ref in (hidden, "E0123456789A"):
            diag = {}
            raw = [dict(criterion=1, status="met", reason="Unsupported.", evidence=[ref])]
            checks, issues, n = engine.validate_persistent(ctx, raw, diagnostics=diag)
            self.assertEqual((checks[0]["status"], issues, n), ("unknown", [], 1))
            self.assertEqual(diag["breakdown"], {"INVALID_EVIDENCE_ID": 1})

    def test_missing_or_unsealed_snapshots_fail_before_retrieval(self):
        with (patch("reviewiq.review_context.transaction") as transaction,
              patch("reviewiq.context_retrieval._search") as search):
            kb = transaction.return_value.__enter__.return_value
            kb.repository.return_value = dict(id=3, external_id=91, provider="github", owner="fictional", name="billing")
            for rev in (None, dict(status="indexing")):
                kb.revision.return_value = rev
                with self.assertRaises(EvidenceError) as caught:
                    review_context.assemble(request(), object(), Fake(), allocation_policy=allocation.ADAPTIVE)
                self.assertEqual(caught.exception.code, "SNAPSHOT_UNAVAILABLE")
            search.assert_not_called()

    def test_incomplete_embedding_coverage_not_repaired_by_expansion(self):
        error = KnowledgeError("Incomplete embedding coverage for this revision, strategy and model.")
        with (patch("reviewiq.review_context._snapshots", return_value=SOURCES),
              patch("reviewiq.context_retrieval._search", side_effect=error) as search):
            ctx = review_context.assemble(request(), None, Fake(), allocation_policy=allocation.ADAPTIVE)
        self.assertEqual(search.call_count, 2)
        self.assertTrue(ctx.mandatory_complete)
        self.assertFalse(ctx.report["support_complete"])
        self.assertIn("INCOMPLETE_COVERAGE", ctx.report["availability"]["reason_codes"])
        self.assertFalse(selected(ctx, "head", "Rules.cs"))


class SeedRecoveryTests(unittest.TestCase):
    def assemble(self, specs, capacity=100):
        # Each tuple names one criterion/side hit. Cost includes the LF on both lines.
        files, hits = {}, {}
        for i, (side, path, header, line) in enumerate(specs, 1):
            files[path] = "def f():".ljust(header-1) + "\n" + "    return 1".ljust(line-1) + "\n"
            hits[i, side] = [(path, 2, 2)]
        item = bench.example(files | {"edit.txt": "a"*77}, files | {"edit.txt": "b"*77},
                             [f"Check operation {i}" for i in range(len(specs))])
        ctx, calls, _ = bench.assemble(item, allocation.ADAPTIVE, hits, ContextBudget(total=156+capacity))
        diag = ctx.report["allocation"]
        self.assertTrue(ctx.mandatory_complete)
        self.assertEqual(diag["mandatory_bytes"], 156)
        self.assertEqual(len(calls), 2*len(specs))
        self.assertLessEqual(diag["used_bytes"]["total"], 156+capacity)
        self.assertEqual(diag["remaining_bytes"], capacity-sum(
            len(r["quote"].encode())+1 for r in ctx.report["evidence"] if r["role"] != "changed"))
        offers = [s for s in diag["coverage"] if s["candidate_lines"]]
        for (side, path, _, _), row in zip(specs, offers, strict=True):
            self.assertEqual(row["citable"], int(2 in selected(ctx, side, path)))
        return ctx, [s["citable"] for s in offers]

    def test_both_orders_recover_skipped_seed(self):
        specs = [("head", "exp.py", 80, 60), ("head", "cheap.py", 90, 20)]
        for order in (specs, specs[::-1]):
            with self.subTest(first=order[0][1]):
                ctx, counts = self.assemble(order)
                self.assertEqual(counts, [1, 1])
                self.assertEqual(ctx.report["allocation"]["remaining_bytes"], 20)

    def test_three_criteria_asymmetric_sides_at_exact_limit(self):
        from itertools import permutations
        specs = [("head", "a.py", 80, 60), ("base", "b.py", 90, 24), ("head", "c.py", 100, 16)]
        for order in permutations(specs):
            with self.subTest(order=order):
                ctx, counts = self.assemble(order)
                self.assertEqual(counts, [1, 1, 1])
                self.assertEqual(ctx.report["allocation"]["remaining_bytes"], 0)

    def test_shared_hit_is_charged_once_and_cannot_cross_revisions(self):
        shared = ("head", "shared.py", 80, 60)
        ctx, counts = self.assemble([shared, shared, ("base", "other.py", 90, 20)])
        self.assertEqual(counts, [1, 1, 1])
        self.assertEqual(ctx.report["allocation"]["remaining_bytes"], 20)
        self.assertEqual(selected(ctx, "base", "shared.py"), {})
        self.assertEqual(len(selected(ctx, "head", "shared.py")), 1)

    def test_unaffordable_combination_prefers_lower_cost_then_stable_path(self):
        for cost in (50, 60):
            specs = [("head", "z.py", 80, 60), ("head", "a.py", 90, cost)]
            for order in (specs, specs[::-1]):
                with self.subTest(cost=cost, first=order[0][1]):
                    ctx, counts = self.assemble(order, capacity=70)
                    self.assertEqual(sum(counts), 1)
                    self.assertEqual(set(selected(ctx, "head", "a.py")), {2})

    def test_seed_precedes_whole_expansion_that_would_starve_another_hit(self):
        # The cheap body fits a fair block share but would leave only 55 for the other hit.
        specs = [("head", "exp.py", 80, 60), ("head", "cheap.py", 25, 20)]
        for order in (specs, specs[::-1]):
            ctx, counts = self.assemble(order)
            self.assertEqual(counts, [1, 1])
            self.assertEqual(set(selected(ctx, "head", "cheap.py")), {2})

    def test_blank_hit_does_not_get_credit_for_nonblank_neighbors(self):
        item = with_files({"blank.py": "def f():\n    \n    return 42\n"})
        ctx = adaptive(item, [("blank.py", 2, 2)])
        self.assertTrue(selected(ctx, "head", "blank.py")[3].strip())
        self.assertFalse(any(r["citable"] for r in ctx.report["allocation"]["coverage"]))

    def test_roomy_pair_keeps_its_existing_neighborhood_role(self):
        base = "def f(x):\n    audit(x)\n    return x\n"
        head = "def f(x):\n    return x\n"
        item = bench.example({"f.py": base}, {"f.py": head}, ["Check the return."])
        ctx = adaptive(item, {(1, "head"): [("f.py", 2, 2)]})
        self.assertEqual(ctx.report["allocation"]["selected_by"], {"paired_edit": 1})
        self.assertEqual(ctx.report["budget"]["used"]["head"], 0)
        self.assertTrue(all(r["role"] == "surrounding" for r in ctx.report["evidence"] if r["side"] == "head"))

    def test_affordable_first_rank_keeps_priority_without_costing_another_seed(self):
        files = {path: "def f():".ljust(90) + "\n" + "    return 1".ljust(size-1) + "\n"
                 for path, size in (("first.py", 30), ("other.py", 20), ("second.py", 60))}
        item = with_files(files, ["Check first.", "Check second."])
        hits = {(1, "head"): [("first.py", 2, 2), ("other.py", 2, 2)], (2, "head"): [("second.py", 2, 2)]}
        for capacity, chosen in ((100, "first.py"), (80, "other.py")):
            ctx = adaptive(item, hits, total=8+capacity)
            self.assertEqual(set(selected(ctx, "head", chosen)), {2})
            self.assertEqual(set(selected(ctx, "head", "second.py")), {2})


class BodyCorrespondenceTests(unittest.TestCase):
    def compare(self, base, head, count, path="code.py", old=None):
        rename = {path: old} if old else {}
        item = bench.example({old or path: base}, {path: head}, ["Review this change."], rename)
        ctx = adaptive(item, [])
        control, _, _ = bench.assemble(item, allocation.EXISTING, [])
        self.assertTrue(ctx.mandatory_complete)
        self.assertEqual([r for r in ctx.report["evidence"] if r["role"] == "changed"],
                         [r for r in control.report["evidence"] if r["role"] == "changed"])
        pair = ctx.report["allocation"]["pairing"]
        self.assertEqual((pair["body_pairs"], pair["complete_body_pairs"]), (count, count))
        if not count:
            self.assertGreater(pair.get("uncertain_correspondence", 0), 0)
        return ctx

    def test_added_and_deleted_neighbor_on_either_side(self):
        original = "def unrelated():\n    return 17\n"
        extra = "def added():\n    return 25\n"
        for new in (extra+"\n"+original, original+"\n"+extra):
            for before, after in ((original, new), (new, original)):
                with self.subTest(before=before, after=after):
                    self.compare(before, after, 0)

    def test_csharp_added_and_deleted_neighbor(self):
        original = "int Unrelated() {\n    return 17;\n}\n"
        extra = "int Added() {\n    return 25;\n}\n"
        for before, after in ((original, extra+original), (original+extra, original)):
            with self.subTest(before=before):
                self.compare(before, after, 0, "gate.cs")

    def test_two_modified_methods_in_one_hunk_are_separate_pairs(self):
        for path, old in (("gate.cs", "int A() {\n    return 1;\n}\nint B() {\n    return 2;\n}\n"),
                          ("gate.py", "def first():\n    return 1\n\ndef second():\n    return 2\n")):
            with self.subTest(path=path):
                ctx = self.compare(old, old.replace("1", "3").replace("2", "4"), 2, path)
                self.assertEqual(len(ctx.report["hunks"]), 1)

    def test_guard_addition_and_removal_inside_existing_body(self):
        for path, base, guard in (("gate.py", "def pay(x):\n    return charge(x)\n",
                                   "    if not x:\n        return False\n"),
                                  ("gate.cs", "bool Pay(int x) {\n    return Charge(x);\n}\n",
                                   "    if (x == 0) {\n        return false;\n    }\n")):
            head = base.replace("    return", guard+"    return")
            for before, after in ((base, head), (head, base)):
                with self.subTest(path=path, before=before):
                    self.compare(before, after, 1, path)

    def test_verified_rename_with_shift_and_signature_change(self):
        base = "def pay(x):\n    return charge(x)\n"
        head = "# moved\n\ndef pay(x, retry=False):\n    return charge(x)\n"
        ctx = self.compare(base, head, 1, "next.py", "old.py")
        self.assertEqual(selected(ctx, "base", "old.py")[2], selected(ctx, "head", "next.py")[4])
        base = "bool Pay(int x) {\n    return Charge(x);\n}\n"
        self.compare(base, base.replace("int x", "long x"), 1, "gate.cs")

    def test_same_name_without_unchanged_anchor_and_different_names_are_uncertain(self):
        self.compare("def pay(a):\n    return a\n", "def pay(b):\n    return 1\n", 0)
        self.compare("def old(a):\n    return a\n", "def new(a):\n    return a\n", 0)
        self.compare("int Pay(int x) {\n    return x;\n}\n", "int Pay(long y) {\n    return 1;\n}\n",
                     0, "gate.cs")

    def test_ambiguous_or_unparsed_boundaries_keep_independent_evidence(self):
        for path, text in (("file.py", "def unfinished(:\n    return 1\n"),
                           ("file.cs", 'int Value() {\n    Log($"{x}");\n    return 1;\n}\n'),
                           ("file.rb", "def check\n  return 1\nend\n")):
            with self.subTest(path=path):
                self.compare(text, text.replace("1", "2"), 0, path)

    def test_multiple_hunks_in_one_function_propose_a_single_pair(self):
        base = "def run():\n    first(1)\n" + "    step()\n"*10 + "    last(2)\n"
        ctx = self.compare(base, base.replace("1", "3").replace("2", "4"), 1)
        self.assertEqual(len(ctx.report["hunks"]), 2)


class ServiceTests(Harness):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, AI))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
        self.remote = GenerationRemote()
        self.service = PreparationService(client_factory=self.remote.service().client_factory,
                                          allocation_policy=allocation.ADAPTIVE)
        self.request = PersistentRequest(number=7, use_ai=True)

    def test_default_and_internal_only(self):
        self.assertEqual(self.remote.service().allocation_policy, "existing-v1")
        for model in (PrepareRequest, PersistentRequest):
            with self.assertRaises(ValidationError):
                model(number=7, allocation_policy=allocation.ADAPTIVE)
        for bad in (None, False, "adaptive", "anything"):
            with self.assertRaises(ValueError):
                PreparationService(allocation_policy=bad)
        self.assertEqual(self.remote.calls, [])

    def test_all_eight_configurations_one_dispatch_and_immutable_reload(self):
        reports = []
        for policy in bench.POLICIES:
            service = PreparationService(client_factory=self.service.client_factory, allocation_policy=policy)
            for version in compression.VERSIONS:
                respond = service_script if version == behavioral.VERSION else answers
                self.remote.answer = lambda data: respond(unpack(data))
                for fmt in compression.FORMATS:
                    backend = PersistentReviewService(service, prompt_version=version, evidence_format=fmt)
                    report = backend.review(self.request)
                    reports.append(report)
                    diag = report["diagnostics"]
                    self.assertEqual(diag.get("allocation", {}).get("policy", allocation.EXISTING), policy)
                    self.assertEqual(self.search.call_count, 6*len(reports))
                    self.assertEqual(len(self.remote.payloads), len(reports))
                    self.assertEqual(diag["prompt_budget"]["request_bytes"], self.remote.request_sizes[-1])
                    self.assertEqual((report["retrieval"], report["top_k"]), ("semantic", 5))
                    self.assertEqual(report["findings"][0]["placement"], "inline")
                    self.assertEqual([c["status"] for c in report["checks"]], ["met", "gap", "unknown"])
                    self.assertNotIn("allocation_policy", self.remote.data[-1])
        for report in reports:
            self.assertEqual(store.lookup(report["id"]), report)

    def test_grouped_exact_admission_and_safe_refusal(self):
        prep = self.run_service()
        self.remote.answer = lambda data: answers(unpack(data))
        backend = PersistentReviewService(self.service, evidence_format=prompt.GROUPED)
        size = prompt.build(prep, evidence_format=prompt.GROUPED).size
        units = size["request_bytes"]+8192
        with patch.object(self.service, "prepare", return_value=prep):
            with patch.dict(os.environ, REVIEWIQ_PERSISTENT_BUDGET=str(units-1)):
                rejected = backend.review(self.request)
            self.assertEqual(rejected["generation"]["reason"], "PROMPT_BUDGET_EXCEEDED")
            self.assertEqual((self.remote.payloads, list(store.recent())), ([], []))
            with patch.dict(os.environ, REVIEWIQ_PERSISTENT_BUDGET=str(units)):
                report = backend.review(self.request)
        self.assertEqual(self.remote.request_sizes, [units-8192])
        self.assertEqual(self.search.call_count, 6)
        self.assertEqual(report["diagnostics"]["allocation"], rejected["diagnostics"]["allocation"])
