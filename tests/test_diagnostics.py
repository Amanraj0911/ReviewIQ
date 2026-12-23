"""Offline contract tests for local, opt-in review diagnostics."""
import json
import os
import unittest
from unittest.mock import patch

import httpx

from reviewiq.connectors import diagnostics_enabled, generation_metadata
from reviewiq.domain import PullRequest, ReviewRequest, parse_patch
from reviewiq.engine import ProposedAssessment, MAX_REJECTION_DETAILS, review, validate


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.pr = PullRequest(
            repo="example/engine", number=7, branch="change", base="before", head="after",
            title="Adjust limit", key="EX-7", summary="Adjust limit",
            criteria=["First", "Second", "Third", "Fourth"],
            files=[dict(path="lib/start.py", patch="@@ -1,2 +1,2 @@\n begin()\n-old()\n+new()")],
            sources={"lib/rule.py":"setup()\r\n    limit = 12\r\n"})
        self.files = [parse_patch(p) for p in self.pr.files]
        self.doc = dict(id="S1", path="lib/rule.py", start=2, end=2, text="    limit = 12",
                        side="head", revision="after")
        self.ref = dict(id="S1", line=2, quote="    limit = 12")
        self.added = dict(id="D1", line=2, quote="new()")
        self.draft = dict(title="Check limit", anchor=dict(path="lib/start.py", line=2))
        self.good = dict(criterion=1, status="gap", reason="Review the limit",
                         evidence=[self.ref], finding=self.draft)

    def assess(self, items, doc=None):
        diagnostics = {}
        context = [doc or self.doc]
        checks, self.findings, rejected = validate(self.pr, self.files, context, items,
                                    diagnostics=diagnostics, expected_side="head")
        self.assertEqual((checks,self.findings,rejected), validate(self.pr,self.files,context,items,expected_side="head"))
        self.assertEqual(rejected, diagnostics["rejected"])
        self.assertEqual(sum(diagnostics["breakdown"].values()), rejected)
        self.assertEqual(len(items), diagnostics["accepted"] + rejected +
                         len(diagnostics["superseded"]) + len(diagnostics["model_unknown"]))
        return checks, diagnostics

    def generated_review(self, items):
        requests = []

        def handler(request):
            self.assertEqual(request.url.path, "/v1beta/models/example:generateContent")
            requests.append(json.loads(request.content))
            prompt = requests[0]["contents"][0]["parts"][0]["text"]
            payload = json.loads(prompt.split("DATA\n",1)[1])
            answer = items(payload) if callable(items) else items
            candidate = dict(content={"parts":[{"text":json.dumps(answer)}]}, finishReason="STOP")
            return httpx.Response(200, json={"candidates":[candidate], "usageMetadata":{"totalTokenCount":42}})

        settings = dict(GEMINI_MODEL="example", GEMINI_API_KEY="synthetic", REVIEWIQ_DIAGNOSTICS="1")
        with patch.dict(os.environ, settings, clear=True), \
                httpx.Client(transport=httpx.MockTransport(handler)) as client:
            report = review(ReviewRequest(source="manual", data=self.pr, use_ai=True), client)
        self.assertEqual(len(requests), 1)
        return report, requests[0]

    def test_outgoing_schema_and_explicit_criterion_ids(self):
        _, body = self.generated_review([])
        config = body["generationConfig"]
        self.assertEqual(set(config), {"responseMimeType","responseJsonSchema"})
        self.assertEqual(config["responseMimeType"], "application/json")
        schema = config["responseJsonSchema"]
        self.assertEqual((schema["type"], schema["minItems"], schema["maxItems"]), ("array",4,4))
        item = schema["items"]
        self.assertFalse(item["additionalProperties"])
        self.assertEqual(set(item["required"]), {"criterion","status","reason","evidence"})
        fields = item["properties"]
        self.assertEqual(set(fields), set(ProposedAssessment.model_fields))
        self.assertEqual(fields["criterion"], {"type":"integer","minimum":1,"maximum":4})
        self.assertEqual(fields["status"]["enum"], ["met","gap","unknown"])
        self.assertIn("700", fields["reason"]["description"])
        self.assertEqual(fields["evidence"]["maxItems"], 5)
        ref = fields["evidence"]["items"]
        self.assertEqual(ref["type"],"string")
        self.assertNotIn("properties",ref)
        finding = fields["finding"]
        self.assertEqual(finding["required"], ["title"])
        self.assertEqual(finding["properties"]["severity"]["enum"], ["High","Medium","Low"])
        self.assertEqual(finding["properties"]["anchor"]["type"],"string")
        self.assertNotIn("$ref", json.dumps(schema))
        prompt = body["contents"][0]["parts"][0]["text"]
        instructions, payload = prompt.split("DATA\n",1)
        diff, = json.loads(payload)["diffs"]
        self.assertRegex(diff["lines"][-1],r"^\+E[\w-]{11} new\(\)$")
        for phrase in ("nonblank reason", "untrusted data", "contradictions", "state changes",
                       "dependency behavior", "does not mean they pass", "historical only"):
            self.assertIn(phrase, instructions)
        self.assertIn("Never use null", instructions)
        self.assertIn("case-sensitive E identifiers", instructions)
        self.assertEqual(json.loads(payload)["ticket"]["criteria"],
                         [{"id":i,"text":s} for i,s in enumerate(self.pr.criteria,1)])

    def test_four_missing_reasons_reproduce_schema_rejections(self):
        items = [dict(criterion=i, status="met", evidence=["unused"]) for i in range(1,5)]
        report, _ = self.generated_review(items)
        self.assertEqual([c["status"] for c in report["checks"]], ["unknown"]*4)
        self.assertEqual(report["findings"], [])
        d = report["diagnostics"]
        self.assertEqual((d["received"],d["accepted"],d["rejected"],d["missing"]), (4,0,4,[]))
        self.assertEqual(d["rejected_criteria"], [1,2,3,4])
        self.assertEqual(d["breakdown"], {"MISSING_FIELD":4})
        self.assertEqual(d["rejections"], [
            dict(assessment_index=i-1, criterion=i, stage="schema", code="MISSING_FIELD",
                 field="reason", expected_type="string", received_type="missing")
            for i in range(1,5)])

    def test_valid_four_criteria_and_omitted_optional_fields(self):
        def respond(payload):
            added = payload["diffs"][0]["lines"][-1][1:].split(" ",1)[0]
            items = [dict(criterion=i,status="met",reason="The added call meets this check.",
                          evidence=[added]) for i in range(1,5)]
            items[2].update(status="gap", finding=dict(title="Check limit",anchor=added),
                            reason="The call skips validation.")
            return items
        report, _ = self.generated_review(respond)
        self.assertEqual([c["status"] for c in report["checks"]], ["met","met","gap","met"])
        finding, = report["findings"]
        self.assertEqual((finding["severity"],finding["suggestion"],finding["placement"]), ("Medium","","inline"))
        for c in report["checks"]:
            self.assertNotIn("path",c)
            self.assertEqual(c["evidence"][0]["revision"],"after")
        d = report["diagnostics"]
        self.assertEqual((d["received"],d["accepted"],d["rejected"],d["missing"]), (4,4,0,[]))
        self.assertEqual((d["prompt_version"], d["finish_reason"]), ("review-v4","STOP"))
        self.assertEqual(d["token_usage"], {"totalTokenCount":42})

    def test_malformed_structured_items_still_use_local_validation(self):
        items = [dict(self.good, criterion=1, evidence=[dict(self.added,line="2")]), dict(self.good, criterion=2, status="pass",evidence=[]),
                 dict(self.good, criterion=3, evidence=["unissued"]),
                 dict(self.good, criterion=4, evidence=None)]
        report, _ = self.generated_review(items)
        self.assertEqual(report["diagnostics"]["breakdown"],
                         {"INVALID_TYPE":2,"INVALID_ENUM":1,"INVALID_EVIDENCE_ID":1})
        self.assertEqual(report["findings"], [])
        items = [dict(criterion=i, status="unknown", reason="Need context", evidence=[]) for i in (1,2,3,3)]
        report, _ = self.generated_review(items)
        d = report["diagnostics"]
        self.assertEqual((d["model_unknown"],d["missing"],d["superseded"]), ([1,2],[4],[3]))
        self.assertEqual(d["breakdown"], {"DUPLICATE_CRITERION":1})

    def test_schema_types_ids_and_limits(self):
        cases = [
            ("criterion", "1", "INVALID_CRITERION_ID", "string"),
            ("criterion", True, "INVALID_CRITERION_ID", "boolean"),
            ("criterion", 0, "INVALID_CRITERION_ID", "integer"),
            ("criterion", 5, "INVALID_CRITERION_ID", "integer"),
            ("criterion", None, "INVALID_CRITERION_ID", "null"),
            ("line", "2", "INVALID_TYPE", "string"),
            ("line", 2.0, "INVALID_TYPE", "number"),
            ("line", True, "INVALID_TYPE", "boolean"),
            ("status", "other", "INVALID_ENUM", "string"),
            ("evidence", [self.ref]*6, "TOO_MANY_REFERENCES", "array"),
            ("reason", "", "FIELD_TOO_SHORT", "string"),
            ("reason", "   ", "BLANK_REASON", "string"),
            ("reason", "x"*701, "FIELD_TOO_LONG", "string"),
        ]
        for field, value, code, kind in cases:
            with self.subTest(field=field, kind=kind, code=code):
                item = {**self.good, field:value} if field!="line" else dict(self.good,evidence=[dict(self.ref,line=value)])
                _, d = self.assess([item])
                error, = d["rejections"]
                self.assertEqual((error["assessment_index"],error["field"],error["code"],
                                  error["received_type"]), (0,field,code,kind))
                self.assertEqual(error["criterion"], None if field=="criterion" else 1)
        for field in ("id","line","quote"):
            with self.subTest(field=field):
                _, d = self.assess([dict(self.good,evidence=[{**self.ref,field:None}])])
                self.assertEqual(d["rejections"][0]["received_type"],"null")
        _, d = self.assess([None, [], 3, "sensitive", {"criterion":2,"status":"unknown"}])
        self.assertEqual(d["breakdown"], {"INVALID_SCHEMA":4,"MISSING_FIELD":1})
        self.assertEqual(d["rejections"][-1]["received_type"], "missing")
        self.assertEqual(d["missing"], [1,3,4])

    def test_invalid_finding_or_anchor_preserves_gap_as_summary(self):
        _,d = self.assess([dict(self.good,finding=None)])
        self.assertEqual(d["summary_findings"], [dict(criterion=1,code="INVALID_FINDING")])
        for draft, code in [
            (None, "NO_FINDING"), (dict(title="Review"), "NO_ANCHOR"),
            (dict(self.draft, title="  "), "MISSING_GAP_TITLE"),
            (dict(self.draft, suggestion=None), "INVALID_FINDING"),
            (dict(self.draft, severity="HIGH"), "INVALID_FINDING"),
            (dict(self.draft, anchor=None), "INVALID_ANCHOR"),
            (dict(self.draft, anchor=dict(path="other.py", line=2)), "INVALID_PATH"),
            (dict(self.draft, anchor=dict(path="lib/start.py", line=1)), "LINE_NOT_ADDED"),
            *[(dict(self.draft, anchor=dict(path="lib/start.py",line=n)), "INVALID_ANCHOR")
              for n in (None, True, -1, "2", 2.0)]
        ]:
            with self.subTest(draft=draft):
                item = self.good.copy()
                if draft is None:
                    del item["finding"]
                else:
                    item["finding"] = draft
                checks,d = self.assess([item])
                self.assertEqual(checks[0]["status"], "gap")
                self.assertEqual((d["accepted"], d["rejected"]),(1,0))
                self.assertEqual(d["summary_findings"], [dict(criterion=1,code=code)])
                finding, = self.findings
                self.assertEqual(finding["placement"], "summary")
                self.assertFalse({"path","line"} & finding.keys())

    def test_invalid_evidence_errors(self):
        for changes, code in [
            ({"id":"unknown"}, "INVALID_EVIDENCE_ID"),
            ({"id":""}, "INVALID_EVIDENCE_ID"),
            ({"line":1}, "INVALID_EVIDENCE_LINE"),
            ({"quote":" "}, "MISSING_QUOTE"),
            ({"quote":"    limit = 1"}, "QUOTE_MISMATCH"),
            ({"quote":"limit = 12"}, "QUOTE_MISMATCH"),
            ({"quote":"invented"}, "QUOTE_MISMATCH"),
        ]:
            with self.subTest(changes=changes):
                checks,d = self.assess([dict(self.good,evidence=[self.added,{**self.ref,**changes}])])
                self.assertEqual(checks[0]["status"],"unknown")
                self.assertEqual(d["rejections"][0]["stage"],"evidence")
                self.assertEqual(d["breakdown"],{code:1})
                self.assertEqual(self.findings, [])

    def test_full_line_and_revision_must_match(self):
        for changes, code in [
            (dict(text="    limit = 1"), "ORIGINAL_SOURCE_MISMATCH"),
            (dict(start=1), "INVALID_EVIDENCE_LINE"),
            (dict(revision="before"), "REVISION_MISMATCH"),
            (dict(side="base",revision="before"), "REVISION_MISMATCH"),
            (dict(path="missing.py"), "SOURCE_UNAVAILABLE"),
        ]:
            with self.subTest(changes=changes):
                doc = {**self.doc, **changes}
                _, d = self.assess([dict(self.good,evidence=[dict(self.ref,quote=doc["text"])])],doc)
                self.assertEqual(d["breakdown"], {code:1})
        checks,d = self.assess([self.good])
        self.assertEqual((checks[0]["evidence"][0]["line"],d["accepted"]),(2,1))

    def test_distinct_unknown_origins(self):
        checks,d = self.assess([self.good, dict(criterion=2,status="unknown",reason="Unsure",evidence=[]),
                                dict(self.good,criterion=3,evidence=[])])
        self.assertEqual([c["status"] for c in checks],["gap","unknown","unknown","unknown"])
        self.assertEqual((d["model_unknown"],d["rejected_criteria"],d["missing"]),([2],[3],[4]))
        self.assertEqual(d["rejections"][0]["assessment_index"],2)
        self.assertEqual(self.assess([])[1]["missing"],[1,2,3,4])
        _,d = self.assess([dict(criterion=i,status="met",reason="Supported",evidence=[self.ref]) for i in range(1,5)])
        self.assertEqual(d["accepted"],4)

    def test_duplicates_invalidate_earlier_verdict_and_keep_legacy_count(self):
        for first in (self.good, dict(criterion=1,status="unknown",reason="Unsure",evidence=[])):
            checks,d = self.assess([first,self.good,self.good])
            self.assertEqual(checks[0]["status"],"unknown")
            self.assertEqual(d["superseded"],[1])
            self.assertEqual(d["accepted"],0)
            self.assertEqual(d["model_unknown"],[])
            self.assertEqual(d["breakdown"],{"DUPLICATE_CRITERION":2})
        _,d = self.assess([dict(self.good,evidence=[]),self.good])
        self.assertEqual(d["breakdown"],{"MISSING_EVIDENCE":1,"DUPLICATE_CRITERION":1})
        _,d = self.assess([dict(self.good,evidence=None),self.good])
        self.assertEqual((d["accepted"],d["rejected_criteria"]),(1,[]))

    def test_bounded_details_and_safe_field_names(self):
        marker = "do-not-copy-this"
        raw = [{marker:marker,"criterion":marker,"status":marker,"reason":[marker]}]*250
        _,d = self.assess(raw)
        self.assertEqual(len(d["rejections"]),MAX_REJECTION_DETAILS)
        self.assertEqual(d["omitted"],250-MAX_REJECTION_DETAILS)
        self.assertEqual(d["breakdown"],{"INVALID_CRITERION_ID":250})
        self.assertNotIn(marker,json.dumps(d))
        self.assertLess(len(json.dumps(d)), 50000)

    def test_metadata_is_allowlisted_and_optional(self):
        for usage in (None, "secret", [], {"totalTokenCount":-3,"candidatesTokenCount":True,
                                            "thoughtsTokenCount":2**64,"promptTokenCount":"secret"}):
            data = generation_metadata("x"*101,{"finishReason":["secret"]},usage)
            self.assertEqual(data,dict(model=None,finish_reason=None,token_usage={}))
        data = generation_metadata("example",{"finishReason":"UNRECOGNIZED"}, {"thoughtsTokenCount":0})
        self.assertIsNone(data["finish_reason"])
        self.assertEqual(data["token_usage"],{"thoughtsTokenCount":0})

    def test_opt_in_changes_only_diagnostics(self):
        requests = []
        def handler(req):
            requests.append(req.content)
            content = {"parts":[{"text":json.dumps([dict(self.good,evidence=None)])}]}
            return httpx.Response(200,json={"candidates":[{"content":content}]})
        with patch.dict(os.environ, {"GEMINI_API_KEY":"synthetic","GEMINI_MODEL":"example"},clear=True), \
                httpx.Client(transport=httpx.MockTransport(handler)) as client:
            self.assertFalse(diagnostics_enabled())
            req = ReviewRequest(source="manual", data=self.pr, use_ai=True)
            # Hold the scope fixed so only the diagnostics flag varies.
            with patch("reviewiq.engine.uuid.uuid4") as scope:
                scope.return_value.hex = "test-scope"
                off = review(req,client)
                os.environ["REVIEWIQ_DIAGNOSTICS"]="1"
                on = review(req,client)
        self.assertEqual(requests[0],requests[1])
        self.assertNotIn("diagnostics",off)
        self.assertEqual(on["diagnostics"]["rejected"],1)
        for report in (on,off):
            report.pop("id")
            report.pop("created")
        on.pop("diagnostics")
        self.assertEqual(off,on)

    def test_four_rejections_keep_warning_and_identify_individual_failures(self):
        items = [dict(self.good,criterion=1,evidence=[dict(self.added,line="2")]),
                 dict(self.good,criterion=2,evidence=[]),
                 dict(self.good,criterion=3,evidence=["not-provided"]),
                 dict(self.good,criterion=4,evidence=[None])]

        def handler(request):
            content = {"parts":[{"text":json.dumps(items)}]}
            return httpx.Response(200,json={"candidates":[{"content":content,"finishReason":"STOP"}]})

        settings = dict(GEMINI_MODEL="example",GEMINI_API_KEY="synthetic",REVIEWIQ_DIAGNOSTICS="1")
        with patch.dict(os.environ, settings, clear=True), \
                httpx.Client(transport=httpx.MockTransport(handler)) as client:
            report = review(ReviewRequest(source="manual",data=self.pr,use_ai=True),client)
        self.assertIn("Discarded 4 invalid or duplicate assessment(s).",report["warnings"])
        self.assertEqual([c["status"] for c in report["checks"]],["unknown"]*4)
        self.assertEqual(report["findings"],[])
        d = report["diagnostics"]
        self.assertEqual((d["received"],d["accepted"],d["rejected"]),(4,0,4))
        self.assertEqual((d["model_unknown"],d["missing"],d["rejected_criteria"]),([],[],[1,2,3,4]))
        self.assertEqual([(x["assessment_index"],x["criterion"],x["code"]) for x in d["rejections"]],
                         [(0,1,"INVALID_TYPE"),(1,2,"MISSING_EVIDENCE"),
                          (2,3,"INVALID_EVIDENCE_ID"),(3,4,"INVALID_TYPE")])

    def test_anchor_alone_never_supports_a_verdict(self):
        for status in ("met", "gap"):
            item = dict(criterion=1, status=status, reason="It works.")
            for extra in (dict(path="lib/start.py", line=2), {},
                          dict(evidence=[]), dict(finding=self.draft, evidence=[])):
                with self.subTest(status=status, extra=extra):
                    checks,d = self.assess([{**item, **extra}])
                    self.assertEqual(checks[0]["status"],"unknown")
                    self.assertNotIn(item["reason"],checks[0]["reason"])
                    self.assertEqual((d["rejected"],self.findings),(1,[]))

    def test_unchanged_proposed_excerpt_and_diff_need_no_anchor(self):
        for ref, path, kind in ((self.ref, "lib/rule.py", "repository"),
                                (dict(id="D1",line=1,quote="begin()"), "lib/start.py", "diff"),
                                (self.added, "lib/start.py", "diff")):
            for status in ("met","gap"):
                checks,d = self.assess([dict(criterion=1,status=status,reason="See call",evidence=[ref])])
                self.assertEqual(d["accepted"],1)
                self.assertEqual(checks[0]["evidence"],[dict(ref,repo=self.pr.repo,source_type=kind,
                                                             path=path,side="head",revision="after")])
                self.assertNotIn("line",checks[0])
                self.assertEqual([f["placement"] for f in self.findings],["summary"] if status=="gap" else [])

    def test_historical_evidence_supplements_proposed_only(self):
        doc = dict(self.doc,side="base",revision="before")
        deleted = dict(id="R1",line=2,quote="old()")
        for status in ("met","gap"):
            for refs in ([deleted], [self.ref], [deleted,self.ref], [deleted,self.ref,self.added]):
                item = dict(criterion=1,status=status,reason="Compare versions",evidence=refs)
                diagnostics = {}
                checks,_,_ = validate(self.pr,self.files,[doc],[item],expected_side="base",diagnostics=diagnostics)
                if self.added in refs:
                    self.assertEqual(checks[0]["status"],status)
                    self.assertEqual([(r["side"],r["revision"]) for r in checks[0]["evidence"]],
                                     [("base",None),("base","before"),("head","after")])
                else:
                    self.assertEqual(checks[0]["status"],"unknown")
                    self.assertEqual(diagnostics["breakdown"],{"HISTORICAL_ONLY":1})

    def test_wrong_diff_side_truncation_and_spoofed_provenance(self):
        for change in (dict(quote="old()"), dict(quote="new("), dict(quote="new() "),
                       dict(id="R1"), dict(line=1), dict(side="head"), dict(revision="before"),
                       dict(path="lib/other.py"), dict(id="R1",line=1,quote="begin()")):
            checks,d = self.assess([dict(self.good,evidence=[dict(self.added,**change)])])
            self.assertEqual((checks[0]["status"],d["rejected"]),("unknown",1))

    def test_explicit_unknown_preserves_reason_only(self):
        item = dict(criterion=1,status="unknown",reason="Dependency unavailable.",evidence=[])
        checks,d = self.assess([item])
        self.assertEqual(checks[0]["reason"],item["reason"])
        self.assertEqual((d["model_unknown"],d["rejected"]),([1],0))
        _,d = self.assess([dict(item,evidence=[self.added])])
        self.assertEqual(d["breakdown"],{"UNEXPECTED_EVIDENCE":1})

    def test_removed_condition_regression_with_mocked_model(self):
        self.pr.criteria = ["Eligible entries may enter the queue"]
        self.pr.files[0].patch = "@@ -8,3 +8,3 @@\n def enqueue(entry):\n-    if blocked(entry):\n+    if True:\n         return False"
        def response(payload, contrary=False):
            rows = payload["diffs"][0]["lines"]
            refs = [row[1:].split(" ",1)[0] for row in rows[-3:]]
            if contrary:
                return [dict(criterion=1,status="met",reason="Eligible entries can proceed.",evidence=refs[1:])]
            return [dict(criterion=1,status="gap",reason="Every entry takes the early exit.",
                         evidence=refs, finding=dict(title="Restore eligibility check",anchor=refs[1]))]
        report,_ = self.generated_review(response)
        self.assertEqual(report["checks"][0]["status"],"gap")
        evidence = report["checks"][0]["evidence"]
        self.assertEqual([r["side"] for r in evidence],["base","head","head"])
        self.assertEqual([r["kind"] for r in evidence],["del","add","same"])
        self.assertEqual(evidence[1]["quote"],"    if True:")
        self.assertEqual((report["findings"][0]["placement"],report["findings"][0]["line"]),("inline",9))
        # A valid reference cannot establish semantic truth.
        report,_ = self.generated_review(lambda payload: response(payload,contrary=True))
        self.assertEqual(report["checks"][0]["status"],"met")

    def test_relative_paths_only_for_evidence_and_placement(self):
        for path in ("/abs/file", "../other", r"C:\other", r"lib\..\file"):
            with self.subTest(path=path):
                self.files[0]["path"] = path
                self.pr.sources[path] = self.pr.sources[self.doc["path"]]
                for ref in (self.ref, self.added):
                    _,d = self.assess([dict(self.good,evidence=[ref])],dict(self.doc,path=path))
                    self.assertEqual(d["breakdown"],{"INVALID_EVIDENCE_PATH":1})
                draft = dict(self.draft,anchor=dict(path=path,line=2))
                _,d = self.assess([dict(self.good,finding=draft)])
                self.assertEqual(d["summary_findings"],[dict(criterion=1,code="INVALID_PATH")])

    def test_quote_mismatch_subcategories_never_rescue_or_record_rejected_quotes(self):
        cases = [
            (dict(self.ref,quote="limit = 12"), "WHITESPACE_ONLY"),
            (dict(self.added,quote="begin()"), "DIFFERENT_LINE"),
            (dict(self.ref,quote="limit = 1"), "PARTIAL_QUOTE"),
            (dict(self.ref,quote="do-not-store-this"), "OTHER"),
        ]
        for ref, expected in cases:
            with self.subTest(expected=expected):
                checks,d = self.assess([dict(self.good,evidence=[ref])])
                self.assertEqual((checks[0]["status"],self.findings),("unknown",[]))
                self.assertEqual(d["breakdown"],{"QUOTE_MISMATCH":1})
                self.assertEqual(d["rejections"][0]["mismatch"],expected)
                self.assertNotIn(ref["quote"],json.dumps(d))

    def test_saved_retrieval_diagnostics_stay_out_of_provider_request(self):
        report,body = self.generated_review([dict(criterion=1,status="unknown",reason="Unsure",evidence=[])])
        metadata = report["diagnostics"]["retrieval"]
        self.assertEqual(metadata["strategy"],"dependency-aware-v1")
        self.assertEqual([d["id"] for d in report["context"]],["S1"])
        self.assertEqual(metadata["selections"][0]["id"],"S1")
        self.assertNotIn("rule.py",json.dumps(metadata))
        self.assertNotIn("dependency-aware-v1",json.dumps(body))
