"""Offline tests for review-scoped evidence selection and resolution."""
import json
import os
import unittest
from unittest.mock import patch

import httpx

from reviewiq.domain import PullRequest, ReviewRequest, parse_patch
from reviewiq.engine import review, validate
from reviewiq.evidence import MAX_CATALOG_LINES, build_catalog
from reviewiq.index import MAX_CHARS, MAX_EXCERPTS, MAX_LINES


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.pr = PullRequest(
            repo="example/widgets", repository_id=73, number=4, title="Queue entry",
            key="EX-4", summary="Enqueue", branch="change", head="next", base="previous",
            criteria=["Eligible entries can proceed"],
            files=[dict(path="worker.py",patch="@@ -1,3 +1,3 @@\n def run():\n-    if blocked():\n+    if True:\n         exit()")],
            sources={"worker.py":"def run():\r\n    if True:\r\n        exit()\r\n",
                     "rule.py":"  allow()  \n  allow()  \n\n"})
        self.files = [parse_patch(p) for p in self.pr.files]
        self.context = [
            dict(id="S1",path="worker.py",start=1,end=3,text="def run():\n    if True:\n        exit()",
                 side="head",revision="next"),
            dict(id="S2",path="rule.py",start=1,end=2,text="  allow()  \n  allow()  ",side="head",revision="next"),
            dict(id="S3",path="rule.py",start=2,end=3,text="  allow()  \n",side="head",revision="next")]
        self.catalog = self.build()
        self.add = self.lookup("add",2)
        self.old = self.lookup("del",2)
        self.same = self.lookup("same",1)
        self.rule = self.lookup("excerpt",2)

    def build(self, scope="review-a"):
        return build_catalog(self.pr,self.files,self.context,review_id=scope,expected_side="head")

    def lookup(self, kind, line):
        ref, = [key for key,item in self.catalog.entries.items() if item.kind==kind and item.line==line]
        return ref

    def assess(self, ids, status="met", finding=None, catalog=None):
        raw = dict(criterion=1,status=status,reason="Inspect control flow",evidence=ids)
        if finding is not None:
            raw["finding"] = finding
        self.diagnostics = {}
        checks,self.findings,count = validate(self.pr,self.files,self.context,[raw],expected_side="head",
                                              catalog=catalog or self.catalog,diagnostics=self.diagnostics)
        self.assertEqual(count,self.diagnostics["rejected"])
        return checks[0]

    def test_deterministic_catalog_overlap_and_repeated_lines(self):
        self.assertEqual(self.build(),self.catalog)
        self.assertEqual(len(self.catalog.entries),6)
        self.assertNotEqual(self.lookup("excerpt",1),self.rule)
        self.assertEqual(self.catalog.excerpts[0]["lines"][1].split(" ",1)[0],self.add)
        self.assertEqual(self.catalog.excerpts[1]["lines"][1],self.catalog.excerpts[2]["lines"][0])
        self.assertTrue(self.catalog.excerpts[2]["lines"][1].startswith(". "))
        self.assertNotEqual(self.add,self.old)
        with self.assertRaises(TypeError):
            self.catalog.entries["forged"] = self.catalog.entries[self.add]

    def test_same_coordinates_on_different_sides_are_distinct(self):
        self.pr.base = ""
        doc = dict(self.context[0],side="base",revision=None)
        catalog = build_catalog(self.pr,self.files,[doc],review_id="another",expected_side="base")
        self.assertEqual(len(catalog.entries),7)
        self.assertNotEqual(catalog.diffs[0]["lines"][2][1:].split()[0],catalog.excerpts[0]["lines"][1].split()[0])

    def test_canonical_resolution_and_valid_independent_anchor(self):
        result = self.assess([self.old,self.rule,self.same],"gap",dict(title="Restore guard",anchor=self.add))
        self.assertEqual(result["status"],"gap")
        old,rule,same = result["evidence"]
        self.assertEqual([x["kind"] for x in (old,rule,same)],["del","excerpt","same"])
        self.assertEqual((old["side"],old["revision"],old["quote"]),("base",None,"    if blocked():"))
        self.assertEqual(rule,dict(ref_id=self.rule,repo=self.pr.repo,repository_id=73,path="rule.py",line=2,
                                   quote="  allow()  ",side="head",revision="next",source_type="repository",
                                   kind="excerpt",id="S2"))
        self.assertEqual((same["line"],same["side"],same["revision"]),(1,"head","next"))
        finding, = self.findings
        self.assertEqual((finding["anchor_id"],finding["path"],finding["line"]),(self.add,"worker.py",2))
        self.assertNotIn(self.add,json.dumps(self.diagnostics))

    def test_scope_isolation_even_for_identical_inputs(self):
        other = self.build("review-b")
        self.assertTrue(self.catalog.entries.keys().isdisjoint(other.entries))
        self.assertEqual(self.assess([self.add],catalog=other)["status"],"unknown")
        self.assertEqual(self.diagnostics["breakdown"],{"INVALID_EVIDENCE_ID":1})
        self.pr.repository_id += 1
        self.assertEqual(self.assess([self.add])["status"],"unknown")
        self.assertEqual(self.diagnostics["breakdown"],{"SOURCE_MISMATCH":1})

    def test_fabricated_malformed_duplicate_and_legacy_inputs_fail_closed(self):
        for ids,code in [
            (["E00000000000"],"INVALID_EVIDENCE_ID"), ([""],"INVALID_EVIDENCE_ID"),
            ([self.add+" "],"INVALID_EVIDENCE_ID"),([self.add,self.rule+"bad"],"INVALID_EVIDENCE_ID"),
            ([self.add,self.add],"DUPLICATE_EVIDENCE_ID"), (["S1"],"INVALID_EVIDENCE_ID"),
            ([dict(id="D1",line=2,quote="    if True:")],"INVALID_TYPE"),
            ([True],"INVALID_TYPE"), ([None],"INVALID_TYPE"), ([self.rule]*6,"TOO_MANY_REFERENCES")
        ]:
            with self.subTest(code=code,ids=ids):
                result = self.assess(ids,"gap",dict(title="Fix",anchor=self.add))
                self.assertEqual((result["status"],result["evidence"],self.findings),("unknown",[],[]))
                self.assertEqual(self.diagnostics["breakdown"],{code:1})

    def test_historical_only_and_missing_proposed_evidence(self):
        for status in ("met","gap"):
            for ids,code in [([],"MISSING_EVIDENCE"),([self.old],"HISTORICAL_ONLY")]:
                self.assertEqual(self.assess(ids,status)["status"],"unknown")
                self.assertEqual(self.diagnostics["breakdown"],{code:1})
            self.assertEqual(self.assess([self.same],status)["status"],status)
        self.assertEqual(self.assess([],"unknown")["status"],"unknown")
        self.assertEqual(self.diagnostics["model_unknown"],[1])

    def test_invalid_placement_preserves_gap_without_coordinates(self):
        for anchor,code in [(self.old,"LINE_NOT_ADDED"),(self.same,"LINE_NOT_ADDED"),
                            (self.rule,"LINE_NOT_ADDED"),("invalid","INVALID_ANCHOR"),
                            (dict(path="worker.py",line=2),"INVALID_ANCHOR"),(None,"NO_ANCHOR")]:
            draft = dict(title="Check this")
            if anchor is not None:
                draft["anchor"] = anchor
            self.assertEqual(self.assess([self.rule],"gap",draft)["status"],"gap")
            summary, = self.findings
            self.assertEqual(summary["placement"],"summary")
            self.assertFalse({"path","line","anchor_id"} & summary.keys())
            self.assertEqual(self.diagnostics["summary_findings"],[dict(criterion=1,code=code)])
            self.assertEqual(self.diagnostics["rejected"],0)

    def test_revalidate_revision_side_and_original_source_after_issuance(self):
        doc = self.context[1]
        for key,value in (("revision","past"),("side","base")):
            with patch.dict(doc,{key:value}):
                with self.assertRaisesRegex(ValueError,"REVISION_MISMATCH"):
                    self.build()
                self.assertEqual(self.assess([self.rule])["status"],"unknown")
                self.assertEqual(self.diagnostics["breakdown"],{"REVISION_MISMATCH":1})
        self.pr.head = "moved"
        self.assertEqual(self.assess([self.add])["status"],"unknown")
        self.assertEqual(self.diagnostics["breakdown"],{"REVISION_MISMATCH":1})
        self.pr.head = "next"
        for value,code in [("changed\nallow()","ORIGINAL_SOURCE_MISMATCH"),(None,"SOURCE_UNAVAILABLE")]:
            if value is None:
                del self.pr.sources["rule.py"]
            else:
                self.pr.sources["rule.py"] = value
            with self.assertRaisesRegex(ValueError,code):
                self.build()
            self.assertEqual(self.assess([self.rule])["status"],"unknown")
            self.assertEqual(self.diagnostics["breakdown"],{code:1})

    def test_conflicts_and_id_collisions_fail_before_generation(self):
        with patch("reviewiq.evidence.reference_id",return_value="same"):
            with self.assertRaisesRegex(ValueError,"AMBIGUOUS_EVIDENCE"):
                self.build()
        with patch.dict(self.context[2],id="S1"):
            with self.assertRaisesRegex(ValueError,"AMBIGUOUS_EVIDENCE"):
                self.build()
        self.files[0]["rows"][3]["text"] = "different"
        with self.assertRaisesRegex(ValueError,"SOURCE_MISMATCH"):
            self.build()
        self.assertEqual(self.assess([self.add])["status"],"unknown")
        self.assertEqual(self.diagnostics["breakdown"],{"ORIGINAL_SOURCE_MISMATCH":1})

    def test_conflicting_proposed_representations_fail_before_prompt(self):
        self.pr.sources["worker.py"] = self.context[0]["text"].replace("True","False")
        self.context[0]["text"] = self.pr.sources["worker.py"]
        with self.assertRaisesRegex(ValueError,"AMBIGUOUS_EVIDENCE"):
            self.build()

    def test_oversized_diff_and_blank_lines_cannot_be_cited(self):
        self.pr.files[0].patch = "@@ -0,0 +1,3 @@\n+"+"z"*(MAX_CHARS+1)+"\n+   \n+  ready()  "
        self.files = [parse_patch(self.pr.files[0])]
        self.context = []
        catalog = self.build()
        line, = catalog.entries.values()
        self.assertEqual((line.line,line.quote),(3,"  ready()  "))
        for row in catalog.diffs[0]["lines"][1:3]:
            self.assertTrue(row.startswith("+. "))

    def test_context_budgets_and_catalog_cap(self):
        with patch.object(self,"context",[self.context[0]]*(MAX_EXCERPTS+1)):
            with self.assertRaisesRegex(ValueError,"budget"):
                self.build()
        for text in ("x"*(MAX_CHARS+1),"x\n"*MAX_LINES+"x"):
            with patch.dict(self.context[0],text=text,end=text.count("\n")+1):
                with self.assertRaisesRegex(ValueError,"budget"):
                    self.build()
        self.context = []
        for count in (MAX_CATALOG_LINES-1,MAX_CATALOG_LINES):
            self.pr.files[0].patch = f"@@ -0,0 +1,{count} @@\n"+"+x\n"*count
            self.files = [parse_patch(p) for p in self.pr.files]
            if count < MAX_CATALOG_LINES:
                self.assertEqual(len(self.build().entries),count)
            else:
                with patch("reviewiq.engine.generate",side_effect=AssertionError("unexpected generation")):
                    with self.assertRaisesRegex(ValueError,"catalog exceeds"):
                        review(ReviewRequest(source="manual",data=self.pr,use_ai=True,use_context=False),None)

    def test_outgoing_http_payload_has_only_issued_ids_and_canonical_lines(self):
        def handler(req):
            body = json.loads(req.content)
            prompt = body["contents"][0]["parts"][0]["text"]
            data = json.loads(prompt.split("DATA\n",1)[1])
            emitted = {}
            for group in data["diffs"]+data["source_excerpts"]:
                for row in group["lines"]:
                    if row.startswith("@@"):
                        continue
                    ref,text = row.lstrip("+-=").split(" ",1)
                    if ref != ".":
                        self.assertEqual(self.catalog.entries[ref].quote,text)
                        emitted[ref] = text
            self.assertEqual(set(emitted),set(self.catalog.entries))
            output = [dict(criterion=1,status="gap",reason="Unconditional exit",evidence=[self.rule,self.add],
                           finding=dict(title="Restore check",anchor=self.add))]
            return httpx.Response(200,json={"candidates":[{"content":{"parts":[{"text":json.dumps(output)}]}}]})

        env = dict(GEMINI_MODEL="example",GEMINI_API_KEY="synthetic",REVIEWIQ_DIAGNOSTICS="1")
        with patch.dict(os.environ,env,clear=True), patch("reviewiq.engine.uuid.uuid4") as scope, \
                patch("reviewiq.engine.github_pr",return_value=self.pr), \
                patch("reviewiq.engine.retrieve",return_value=self.context), \
                httpx.Client(transport=httpx.MockTransport(handler)) as client:
            scope.return_value.hex = self.catalog.review_id
            report = review(ReviewRequest(source="github",number=4,use_ai=True),client)
        self.assertEqual(report["diagnostics"]["catalog_size"],6)
        self.assertEqual(report["diagnostics"]["accepted"],1)
        self.assertEqual(report["checks"][0]["evidence"][0]["quote"],"  allow()  ")
        self.assertEqual(report["findings"][0]["line"],2)
