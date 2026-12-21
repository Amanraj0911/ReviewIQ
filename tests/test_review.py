import base64
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from reviewiq.app import app
from reviewiq.domain import Patch, ReviewRequest, parse_patch
from reviewiq.engine import review, sample, validate
from reviewiq.connectors import github_pr, plain
from reviewiq.index import retrieve, windows
from reviewiq import store


class LocalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"REVIEWIQ_DATA":temp.name,"EMBEDDING_MODEL_DIR":""})
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_demo(self):
        response = self.client.get("/api/demo").json()
        finding, = response["findings"]
        self.assertEqual((finding["line"], finding["criterion"], finding["source_line"]), (40,2,5))
        self.assertEqual(len(response["context"]),3)
        self.assertEqual(self.client.get("/api/reviews").json(),[])

    def test_fix(self):
        result = self.client.post("/api/reviews",json={"source":"fixed"}).json()
        self.assertEqual([c["status"] for c in result["checks"]],["met"]*3)
        self.assertEqual(result["findings"],[])

    def test_context_ablation(self):
        r = review(ReviewRequest(use_context=False),None)
        self.assertEqual(r["checks"][1]["status"],"unknown")
        self.assertEqual(r["context"],[])

    def test_history_and_import(self):
        example = self.client.get("/api/example").json()
        result = self.client.post("/api/reviews",json={"source":"manual","data":example}).json()
        self.assertEqual(result["engine"],"Evidence only")
        self.assertTrue(all(c["status"]=="unknown" for c in result["checks"]))
        item, = self.client.get("/api/reviews").json()
        self.assertEqual(self.client.get("/api/reviews/"+item["id"]).json(), result)
        self.assertEqual(self.client.get("/api/reviews/missing").status_code,404)

    def test_bad_input(self):
        self.assertEqual(self.client.post("/api/reviews",json={"source":"manual"}).status_code,422)
        self.assertEqual(self.client.post("/api/reviews",json={"source":"github","number":-3}).status_code,422)
        with self.assertRaises(ValueError):
            parse_patch(Patch(path="a",patch="@@ -0,0 +1,2 @@\n+only one"))

    def test_wrong_origin(self):
        r=self.client.post("/api/reviews",headers={"origin":"https://bad.invalid"},json={})
        self.assertEqual(r.status_code,403)

    def test_multi_hunk(self):
        r = parse_patch(Patch(path="a",patch="@@ -3 +3 @@\n-old\n+new\n@@ -8,0 +9 @@\n+more"))
        self.assertEqual([l["new"] for l in r["rows"]],[None,None,3,None,9])

    def test_validation(self):
        r = review(ReviewRequest(),None)
        good = r["findings"][0]
        for data in ([good,good],[dict(good,line=39)],[dict(good,quote="invented")],
                     [dict(good,evidence="S999")],[dict(good,path="fake.cs")],
                     [dict(good,criterion=95)],[dict(good,status="met",line=800)], [{}]):
            checks,rejected = validate(sample(), r["files"], r["context"], data)
            self.assertGreater(rejected,0)
            self.assertTrue(all(c["status"]=="unknown" for c in checks))

    def test_overlapping_or_unordered_ranges_on_either_side(self):
        for header in ("@@ -5 +8 @@", "@@ -8 +5 @@", "@@ -4 +4 @@", "@@ -0 +7 @@"):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "coordinates"):
                parse_patch(Patch(path="a", patch="@@ -5 +5 @@\n a\n"+header+"\n b"))
        adjacent = "@@ -0,0 +1 @@\n+a\n@@ -1 +1,0 @@\n-b\n@@ -2 +2 @@\n c"
        self.assertEqual(parse_patch(Patch(path="a", patch=adjacent))["rows"][-1]["new"], 2)

    def test_whole_line_citation_at_excerpt_limit(self):
        pr = sample()
        path = "src/Payments/RetryPolicy.cs"
        prefix = "return payment"
        pr.sources = {path: "x"*(3499-len(prefix))+"\n"+prefix+".CanRetry();\n"+"y"*3501+"\nlast"}
        docs = list(windows(pr.sources))
        self.assertIn((4, "last"), [(d["start"], d["text"]) for d in docs])
        self.assertTrue(all(len(d["text"]) <= 3500 for d in docs))
        self.assertTrue(all(prefix not in d["text"].split("\n") for d in docs))
        files = [parse_patch(p) for p in pr.files]
        raw = dict(criterion=2, status="gap", title="Review retry", reason="Check guard",
                   path=files[0]["path"], line=40, evidence="S1", quote=prefix)
        doc = dict(id="S1", path=path, start=2, text=prefix)
        checks, rejected = validate(pr, files, [doc], [raw])
        self.assertEqual((checks[1]["status"], rejected), ("unknown", 1))
        full = prefix+".CanRetry();"
        checks, rejected = validate(pr, files, [dict(doc, text=full)], [dict(raw, quote=full)])
        self.assertEqual((checks[1]["source_line"], rejected), (2, 0))

    def test_demo_matrix_and_historical_sources(self):
        for source in ("demo", "fixed"):
            for enabled in (True, False):
                r = review(ReviewRequest(source=source, use_context=enabled), None)
                expected = ("gap" if source=="demo" else "met") if enabled else "unknown"
                self.assertEqual([c["status"] for c in r["checks"]], ["met", expected, "met"])
                self.assertTrue(all(s["side"]=="base" and s["revision"] is None for s in r["context"]))
        pr = sample()
        pr.base = "historical"
        self.assertTrue(all(s["revision"]=="historical" for s in retrieve(pr)))

    def test_retrieval(self):
        docs = retrieve(sample(),limit=1)
        self.assertTrue(docs[0]["path"].endswith("PaymentStore.cs"))
        self.assertEqual(retrieve(sample()),retrieve(sample()))

    def test_jira_doc(self):
        self.assertEqual(plain({"type":"paragraph","content":[{"type":"text","text":"One"},
                          {"type":"hardBreak"},{"type":"text","text":"Two"}]}),"One\nTwo\n")

    def test_resources(self):
        for route in ["/","/assets/app.js","/assets/icons.js","/assets/style.css"]:
            self.assertEqual(self.client.get(route).status_code,200)
        self.assertEqual(self.client.get("/assets/../.env").status_code,404)

    def external(self, changed=False, missing=False, repo="acme/demo", repo_id=17, head="old"):
        env = patch.dict(os.environ,dict(GITHUB_REPO=repo,GITHUB_TOKEN="gh-secret",
             JIRA_SITE="sample.atlassian.net",JIRA_EMAIL="test@example.org",JIRA_TOKEN="jira-secret",
             GEMINI_MODEL="example",GEMINI_API_KEY="gem-secret"))
        env.start()
        self.addCleanup(env.stop)
        self.meta_calls=0
        self.blob_calls=0

        def handler(req):
            path=req.url.path
            def respond(obj):
                return httpx.Response(200,json=obj)
            if req.url.host=="sample.atlassian.net":
                self.assertTrue(req.headers["Authorization"].startswith("Basic "))
                self.assertTrue(path.endswith("/PAY-1234"))
                return respond({"fields":{"summary":"Retry failed payments",
                    "description":"Acceptance Criteria:\n- Allow failed payments to be retried"}})
            if req.url.host=="generativelanguage.googleapis.com":
                self.assertNotIn("Authorization",req.headers)
                self.assertEqual(req.headers["x-goog-api-key"],"gem-secret")
                self.assertIn("RetryPolicy.cs",req.content.decode())
                answer = [dict(criterion=1,status="gap",title="No retry",reason="Guard rejects failed records",
                               path="Payment.cs",line=1,evidence="S1",quote="return payment.Status == Status.Failed;")]
                return respond({"candidates":[{"content":{"parts":[{"text":json.dumps(answer)}]}}]})
            self.assertEqual(req.url.host,"api.github.com")
            self.assertEqual(req.headers["Authorization"],"Bearer gh-secret")
            if path.endswith("/pulls/3"):
                self.meta_calls+=1
                return respond(dict(changed_files=1,title="PAY-1234 Retry failed payments",
                     base=dict(ref="main",sha="abc",repo={"id":repo_id}),head=dict(ref="test",
                     sha="new" if changed and self.meta_calls>1 else head)))
            if path.endswith("/files"):
                return respond([dict(filename="Payment.cs", additions=1, deletions=0,
                    patch=None if missing else "@@ -0,0 +1 @@\n+if (existing != null)")])
            if "trees/" in path:
                self.assertEqual(path, f"/repos/{repo}/git/trees/{head}")
                return respond(dict(tree=[dict(mode="100644",path="RetryPolicy.cs",size=99,sha="def"),
                    dict(mode="100644",path=".env",size=4,sha="secret")]))
            if "blobs/def" in path:
                self.blob_calls+=1
                return respond(dict(content=base64.b64encode(b"return payment.Status == Status.Failed;").decode()))
            self.fail(str(req.url))
        client=httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        return client

    def test_full_mocked_flow_and_cache(self):
        client=self.external()
        for _ in range(2):
            r=review(ReviewRequest(source="github",number=3,use_ai=True),client)
            self.assertEqual(r["findings"][0]["source_line"],1)
            self.assertEqual((r["context"][0]["side"], r["context"][0]["revision"]), ("head", "old"))
            self.assertTrue(any("Partial proposed-code" in w for w in r["warnings"]))
            self.assertEqual(r["criteria"], ["Allow failed payments to be retried"])
            self.assertNotIn("gh-secret",json.dumps(r))
            self.assertEqual(r["indexed"],1)
        self.assertEqual(self.blob_calls,1)

    def test_latest_uses_saved_identity_and_preserves_report(self):
        def import_pr(repo, repo_id):
            transport = self.external(repo=repo, repo_id=repo_id)
            with patch("reviewiq.app.httpx.Client", return_value=transport):
                return self.client.post("/api/reviews", json={"source":"github", "number":3}).json()

        first = import_pr("acme/demo", 17)
        second = import_pr("acme/other", 18)
        self.assertEqual(first["number"], second["number"])
        latest = f"/api/reviews/{first['id']}/latest"
        with patch("reviewiq.app.httpx.Client", side_effect=AssertionError("unexpected network client")):
            self.assertEqual(self.client.post(latest, json={}).status_code, 409)
        replaced = self.external(repo_id=99)
        with patch("reviewiq.app.httpx.Client", return_value=replaced):
            self.assertEqual(self.client.post(latest, json={}).status_code, 409)
        correct = self.external(head="later")
        with patch("reviewiq.app.httpx.Client", return_value=correct):
            response = self.client.post(latest, json={})
        self.assertEqual(response.status_code, 200, response.text)
        fresh = response.json()
        self.assertEqual((fresh["repo"], fresh["number"], fresh["head"]), ("acme/demo", 3, "later"))
        self.assertNotEqual(first["id"], fresh["id"])
        self.assertEqual(self.client.get("/api/reviews/"+first["id"]).json(), first)
        self.assertEqual(len(self.client.get("/api/reviews").json()), 3)

    def test_legacy_and_non_github_reports_are_view_only_for_latest(self):
        saved = self.client.post("/api/reviews", json={}).json()
        self.assertEqual(self.client.post("/api/reviews/"+saved["id"]+"/latest", json={}).status_code, 409)
        legacy = dict(saved, source="github", id="older")
        legacy.pop("repository_id")
        store.remember(legacy)
        self.assertEqual(self.client.get("/api/reviews/older").json(), legacy)
        self.assertEqual(self.client.post("/api/reviews/older/latest", json={}).status_code, 409)
        self.assertEqual(self.client.post("/api/reviews/missing/latest", json={}).status_code, 404)

    def test_changed_head(self):
        with self.assertRaisesRegex(ValueError,"changed during"):
            github_pr(self.external(changed=True),3)

    def test_missing_diff(self):
        with self.assertRaisesRegex(ValueError,"Incomplete"):
            github_pr(self.external(missing=True),3)


if __name__=="__main__":
    unittest.main()
