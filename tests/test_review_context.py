"""Offline two-sided context tests. No PostgreSQL, external providers or model."""
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from reviewiq import engine, store
from reviewiq.context_retrieval import Retrieval
from reviewiq.domain import PullRequest
from reviewiq.embeddings import EmbeddingError
from reviewiq.index import source_lines
from reviewiq.knowledge import KnowledgeError
from reviewiq.postgres import DatabaseUnavailable
from reviewiq.review_context import ContextBudget, assemble
from test_embeddings import Fake

BASE, HEAD = "a"*40, "b"*40
CRITERION = "Failed payments must remain eligible for an explicit retry."
POLICY = """static class RetryRules {
    public static bool CanRetry(State last) => last == State.Failed;
}"""
OLD = """class Ledger {
    bool Begin(State last) {
        if (!RetryRules.CanRetry(last)) {
            return false;
        }
        return true;
    }
}"""
NEW = """class Ledger {
    bool Begin(State last) {
        return false;
    }
}"""
PATCH = """@@ -2,6 +2,3 @@
     bool Begin(State last) {
-        if (!RetryRules.CanRetry(last)) {
-            return false;
-        }
-        return true;
+        return false;
     }"""
SOURCES = {"base": {"Ledger.cs": OLD, "Rules.cs": POLICY},
           "head": {"Ledger.cs": NEW, "Rules.cs": POLICY}}


def request(files=None, **kwargs):
    values = dict(repo="fictional/billing", repository_id=91, number=7, title="Revise gate",
                  branch="gate", key="PAY-7", summary="Retry declines", criteria=[CRITERION],
                  base=BASE, head=HEAD, files=[dict(path=k, patch=v)
                                              for k, v in (files or {"Ledger.cs": PATCH}).items()])
    return PullRequest(**(values | kwargs))


def answer(config, provider, pr, sha, text, options, seed):
    provider.encode([text])
    model = provider.identity
    return dict(repository=dict(provider="github", external_id=91, owner="fictional", name="billing"),
                sha=sha, strategy=options.chunking.strategy(model.tokenizer),
                model=dict(name=model.name, version=model.revision, dimensions=model.dimensions),
                results=[dict(path="Rules.cs", start_line=1, end_line=3, text=POLICY, rank=1,
                              similarity=.8, fused_score=.02)])


def assessment(refs, status="met"):
    return [dict(criterion=1, status=status, reason="Fixture only", evidence=refs)]


class AssemblyTests(unittest.TestCase):
    def build(self, pr=None, sources=SOURCES, search=answer, provider=None, **options):
        with patch("reviewiq.review_context._snapshots", return_value=sources), \
                patch("reviewiq.context_retrieval._search", side_effect=search):
            return assemble(pr or request(), object(), provider or Fake(), **options)

    def test_removed_call_and_support_are_independent(self):
        provider = Fake()
        ctx = self.build(request(sources={"Rules.cs": "not trusted"}), provider=provider)
        self.assertEqual(provider.calls, 1)
        data = ctx.report
        self.assertTrue(data["complete"])
        changes = [r for r in data["evidence"] if r["role"] == "changed"]
        self.assertEqual(len(changes), 5)
        self.assertEqual((changes[0]["kind"], changes[0]["revision"], changes[0]["line"]),
                         ("del", BASE, 3))
        self.assertIn("CanRetry", changes[0]["quote"])
        self.assertEqual((changes[-1]["kind"], changes[-1]["revision"], changes[-1]["line"]),
                         ("add", HEAD, 3))
        self.assertEqual(changes[-1]["quote"].strip(), "return false;")
        for search in data["retrieval"]["searches"]:
            hit, = search["hits"]
            self.assertEqual((hit["path"], hit["score"], hit["rank"]), ("Rules.cs", .8, 1))
            self.assertEqual(ctx.catalog.entries[hit["refs"][1]].revision, search["revision"])
        self.assertTrue(any(e["role"] == "surrounding" for e in data["evidence"]))
        self.assertNotIn("not trusted", engine.prompt_for(ctx.pr, ctx.catalog))
        refs = [e["ref_id"] for e in data["evidence"]]
        self.assertEqual(len(ctx.catalog.entries), len(refs))
        self.assertEqual(set(ctx.catalog.entries), set(refs))
        json.dumps(data, allow_nan=False)

    def test_historical_only_foreign_and_inline_references(self):
        ctx = self.build()
        old, new = [next(ref for ref, line in ctx.catalog.entries.items() if line.kind == k)
                    for k in ("del", "add")]
        historical = ctx.report["retrieval"]["searches"][0]["hits"][0]["refs"][1]
        with self.assertRaises(TypeError):
            ctx.catalog.entries[old] = ctx.catalog.entries[new]
        for refs in ([old], [historical], [old, historical], [new, new]):
            checks, _, rejected = engine.validate_persistent(ctx, assessment(refs))
            self.assertEqual((checks[0]["status"], rejected), ("unknown", 1))
        self.assertEqual(engine.validate_persistent(self.build(), assessment([new]))[2], 1)
        raw = assessment([old, new], "gap")
        raw[0]["finding"] = dict(title="Inspect gate", anchor=new)
        checks, findings, rejected = engine.validate_persistent(ctx, raw)
        self.assertEqual(rejected, 0)
        self.assertEqual([r["revision"] for r in checks[0]["evidence"]], [BASE, HEAD])
        self.assertEqual((findings[0]["placement"], findings[0]["line"]), ("inline", 3))

    def test_add_delete_multiple_hunks_and_rename(self):
        sources = dict(base={"before": "old", "gone": "removed", "many": "a\nb\nc"},
                       head={"after": "new", "added": "fresh", "many": "x\nb\ny"})
        files = {"after": "@@ -1 +1 @@\n-old\n+new", "gone": "@@ -1 +0,0 @@\n-removed",
                 "added": "@@ -0,0 +1 @@\n+fresh",
                 "many": "@@ -1 +1 @@\n-a\n+x\n@@ -3 +3 @@\n-c\n+y"}
        data = self.build(request(files), sources, search=EmbeddingError(),
                          previous_paths={"after": "before"}).report
        self.assertTrue(data["changes_complete"])
        self.assertEqual(len(data["hunks"]), 5)
        self.assertEqual(data["hunks"][1]["new_count"], 0)
        self.assertEqual(data["hunks"][2]["old_count"], 0)
        self.assertEqual([(e["path"], e["side"]) for e in data["evidence"][:4]],
                         [("before", "base"), ("after", "head"), ("gone", "base"), ("added", "head")])
        self.assertFalse(any(e["path"] == "gone" and e["side"] == "head" for e in data["evidence"]))
        with self.assertRaises(KnowledgeError):
            self.build(request(files), sources)

    def test_deletion_in_middle_does_not_fabricate_head(self):
        sources = dict(base={"f": "a\r\nremoved\r\nb\r\n"}, head={"f": "a\nb\n"})
        ctx = self.build(request({"f": "@@ -2 +1,0 @@\n-removed"}), sources,
                         search=EmbeddingError(), budget=ContextBudget(radius=0))
        line, = ctx.catalog.entries.values()
        self.assertEqual((line.line, line.side, line.kind), (2, "base", "del"))
        with self.assertRaises(KnowledgeError):
            self.build(request({"f": "@@ -2 +2,0 @@\n-removed"}), sources)

    def test_diff_and_snapshot_disagreement(self):
        for bad in (PATCH.replace("CanRetry", "Allowed"), PATCH.replace("+        return false;", "+true;"),
                    PATCH.replace("Begin", "Begun"), PATCH.replace("-2,6", "-90,6")):
            with self.assertRaises(KnowledgeError):
                self.build(request({"Ledger.cs": bad}))
        for broken in ({}, {"Ledger.cs": NEW + "\nextra"}, {"Ledger.cs": NEW.replace("Ledger", "Other")}):
            with self.assertRaises(KnowledgeError):
                self.build(sources=SOURCES | {"head": broken})
        other = self.build(sources=SOURCES | {"head": SOURCES["head"] | {"unlisted": "x"}})
        self.assertFalse(other.report["complete"])
        self.assertEqual(other.report["unrepresented_paths"], ["unlisted"])

    def test_budgets_are_atomic_and_byte_counted(self):
        for limits in (ContextBudget(changed=1), ContextBudget(total=0)):
            search = MagicMock()
            data = self.build(search=search, budget=limits).report
            search.assert_not_called()
            self.assertEqual(data["evidence"], [])
            self.assertTrue(data["hunks"][0]["excluded_by"])
            self.assertFalse(data["complete"])
        limits = ContextBudget(base=0, surrounding=0)
        report = self.build(budget=limits).report
        self.assertTrue(report["changes_complete"])
        self.assertFalse(report["support_complete"])
        self.assertFalse(report["surrounding_complete"])
        self.assertEqual(report["budget"]["used"]["base"], 0)
        self.assertGreater(report["budget"]["used"]["head"], 0)
        tiny = self.build(request({"p": "@@ -0,0 +1 @@\n+é"}), dict(base={}, head={"p": "é"}),
                          search=EmbeddingError(), budget=ContextBudget(total=3)).report
        self.assertEqual(tiny["budget"]["used"]["total"], 3)
        for invalid in (dict(radius=21), dict(total=-1), dict(head=True)):
            with self.assertRaises(ValueError):
                ContextBudget(**invalid)

    def test_partial_hunk_budget_is_not_a_complete_review(self):
        pr = request({"f": "@@ -1 +1 @@\n-a\n+x\n@@ -3 +3 @@\n-c\n+y"})
        ctx = self.build(pr, dict(base={"f": "a\nb\nc"}, head={"f": "x\nb\ny"}),
                         budget=ContextBudget(changed=4))
        self.assertEqual([h["excluded_by"] for h in ctx.report["hunks"]], [None, "changed"])
        self.assertEqual([e["quote"] for e in ctx.report["evidence"]], ["a", "x"])
        self.assertFalse(ctx.report["complete"])
        with self.assertRaisesRegex(ValueError, "Incomplete mandatory"):
            engine.validate_persistent(ctx, [])

    def test_deduplicate_within_revision_and_cache_identical_queries(self):
        pr = request(criteria=[CRITERION, CRITERION])
        provider = Fake()
        first = self.build(pr, provider=provider, review_id="fixed")
        self.assertEqual(provider.calls, 1)
        self.assertEqual(first.report, self.build(pr, review_id="fixed").report)
        self.assertEqual(first.report["deduplicated_support_lines"], dict(base=3, head=3))
        queries = first.report["retrieval"]["searches"]
        refs = [s["hits"][0]["refs"] for s in queries]
        self.assertEqual(refs[:2], refs[2:])
        self.assertTrue(set(refs[0]).isdisjoint(refs[1]))

    def test_overlapping_hits_round_robin_and_shared_changed_coordinates(self):
        def ranked(*args):
            result = answer(*args)
            source = OLD if args[3] == BASE else NEW
            result["results"].append(dict(path="Ledger.cs", start_line=2, end_line=4,
                text="\n".join(source_lines(source)[1:4]), rank=2, similarity=.5))
            return result
        report = self.build(search=ranked).report
        for r in report["retrieval"]["searches"]:
            self.assertEqual(len(r["hits"][1]["refs"]), 3)
        coords = [(e["revision"], e["path"], e["line"]) for e in report["evidence"]]
        self.assertEqual(len(coords), len(set(coords)))
        def short(*args):
            result = answer(*args)
            n = 1 if args[4] == "first" else 3
            result["results"][0].update(start_line=n, end_line=3,
                                        text="\n".join(source_lines(POLICY)[n-1:]))
            return result
        limit = len(source_lines(POLICY)[0])+3
        ctx = self.build(request(criteria=["first", "second"]), search=short,
                         budget=ContextBudget(base=limit, head=limit))
        for r in ctx.report["retrieval"]["searches"]:
            self.assertTrue(r["hits"][0]["refs"])

    def test_support_failure_does_not_remove_changes(self):
        def empty(*args):
            return answer(*args) | dict(results=[])
        for search, status in ((empty, "empty"), (EmbeddingError(), "encoding_failed"),
                               (DatabaseUnavailable(), "database_unavailable"),
                               (KnowledgeError("No compatible registered embedding model."), "model_incompatible")):
            report = self.build(search=search).report
            self.assertTrue(report["changes_complete"])
            self.assertFalse(report["support_complete"])
            self.assertEqual([s["status"] for s in report["retrieval"]["searches"]], [status]*2)
        class Missing:
            @property
            def identity(self):
                raise EmbeddingError("ignored provider detail")
        report = self.build(provider=Missing()).report
        self.assertEqual(report["retrieval"]["error"], "provider_unavailable")
        self.assertTrue(report["changes_complete"])

    def test_bad_hits_and_identity_rejected(self):
        for change in (dict(sha="c"*40), dict(repository={"external_id": 99}), dict(strategy="other")):
            with self.assertRaises(KnowledgeError):
                self.build(search=lambda *args: answer(*args) | change)
        def corrupted(*args):
            result = answer(*args)
            result["results"][0]["text"] = "partial"
            return result
        with self.assertRaises(KnowledgeError):
            self.build(search=corrupted)
        for kwargs in (dict(head=BASE), dict(head="abc"), dict(repository_id=None)):
            with self.assertRaises(KnowledgeError):
                self.build(request(**kwargs))
        with self.assertRaises(DatabaseUnavailable):
            assemble(request(), None, Fake())
        for kwargs in (dict(top_k=0), dict(strategy="other"), dict(seeded=True)):
            with self.assertRaises(ValueError):
                Retrieval(**kwargs)

    def test_saved_reports_are_untouched(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, REVIEWIQ_DATA=directory):
            old = dict(id="before", context=[dict(text="old format")], findings=[])
            store.remember(old)
            self.build()
            self.assertEqual(store.lookup("before"), old)
