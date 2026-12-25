"""Synthetic, offline regression cases for dependency-aware context selection."""
import json
import os
import unittest
from unittest.mock import patch

from reviewiq.connectors import snapshot
from reviewiq.domain import PullRequest, parse_patch
from reviewiq.evidence import build_catalog
from reviewiq.engine import prompt_for, validate
from reviewiq.index import query_signals, retrieve, source_lines


def request(files, sources, criteria=None):
    return PullRequest(repo="sample/project", number=8, title="Change", key="EX-8", branch="feature",
                       summary="Queue admission", description="Retain backpressure",
                       base="past", head="proposed", criteria=criteria or ["Allow eligible entries"],
                       files=[dict(path=p, patch=text) for p, text in files.items()], sources=sources)


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, EMBEDDING_MODEL_DIR="")
        env.start()
        self.addCleanup(env.stop)
        self.change = {"queue.py":"@@ -1,3 +1,3 @@ def enqueue(entry):\n def enqueue(entry):\n"
                                    "-    if can_admit(entry):\n+    if False:\n         append(entry)"}
        self.sources = {
            "queue.py":"def enqueue(entry):\n    if False:\n        append(entry)",
            "limits.py":"def can_admit(entry):\n    return entry.enabled",
            "worker.py":"def dispatch(msg):\n    enqueue(msg)",
            "tests/test_queue.py":"\n".join(f"def test_eligible_entries_{i}(): pass" for i in range(200)),
            "noise.py":"# queues for readers",
        }
        self.pr = request(self.change, self.sources)

    def select(self, pr=None, limit=5):
        self.diagnostics, self.warnings = {}, []
        docs = retrieve(pr or self.pr, limit, side="head", warnings=self.warnings,
                        diagnostics=self.diagnostics)
        self.selections = self.diagnostics["retrieval"]["selections"]
        self.assertEqual([s["id"] for s in self.selections], [d["id"] for d in docs])
        self.assertEqual(self.diagnostics["retrieval"]["characters"], sum(len(d["text"]) for d in docs))
        return docs

    def test_removed_definition_and_caller_survive_repetitive_tests(self):
        docs = self.select()
        by_path = {d["path"]:s["reasons"] for d,s in zip(docs,self.selections)}
        self.assertIn("changed_source", by_path["queue.py"])
        self.assertIn("removed_call_definition", by_path["limits.py"])
        self.assertIn("likely_caller", by_path["worker.py"])
        self.assertEqual(sum(d["path"]=="tests/test_queue.py" for d in docs), 1)
        self.assertFalse(self.warnings)
        self.assertEqual({d["path"] for d in self.select(limit=3)}, {"queue.py","limits.py","worker.py"})

    def test_javascript_caller_from_enclosing_signature_without_header(self):
        lines = ["// padding"]*36 + ["export function reserve(item) {", "  if (item) {",
                                   "    return false;", "  }", "}"] + ["// tail"]*80
        pr = request({"engine.js":"@@ -39 +39 @@\n-    return allowed(item);\n+    return false;"},
                     {"engine.js":"\n".join(lines), "api.js":"function handler(req) {\n  return reserve(req);\n}",
                      "rules.js":"export const allowed = (x) => x.enabled;"})
        docs = self.select(pr)
        reasons = {d["path"]:s["reasons"] for d,s in zip(docs,self.selections)}
        self.assertIn("likely_caller", reasons["api.js"])
        self.assertIn("removed_call_definition", reasons["rules.js"])
        self.assertEqual(docs[0]["path"],"engine.js")
        self.assertIn("function reserve", docs[0]["text"])
        self.assertIn("if (item)", docs[0]["text"])
        self.assertLessEqual(docs[0]["start"],39)
        self.assertGreaterEqual(docs[0]["end"],39)

    def test_query_uses_all_inputs_except_diff_metadata(self):
        pr = request({"handlers/dispatch.py":"@@ -700,2 +700,2 @@ def unique_header(payload):\n"
                                             " surrounding()\n-old_guard()\n+new_guard()"}, {})
        query = query_signals(pr, [parse_patch(f) for f in pr.files])
        for token in ("Queue admission","backpressure","eligible entries","dispatch.py",
                      "surrounding","old_guard","new_guard","unique_header"):
            self.assertIn(token, query.text)
        self.assertFalse("700" in query.text or "@@" in query.text)
        self.assertEqual(query.removed_calls, {"old_guard"})
        self.assertIn("unique_header", query.methods)

    def test_per_criterion_candidates_and_deterministic_ties(self):
        sources = {f"module{i}.py":"# scheduling priority "*10+str(i) for i in range(7)}
        sources["limit.py"] = "# throttling"
        pr = request(self.change, sources, ["scheduling priority","throttling"])
        first = self.select(pr,2)
        self.assertIn("limit.py",[d["path"] for d in first])
        self.assertEqual({i for s in self.selections for i in s["criteria"]},{1,2})
        diagnostics = self.diagnostics
        pr.sources = dict(reversed(list(pr.sources.items())))
        self.assertEqual(self.select(pr,2),first)
        self.assertEqual(self.diagnostics,diagnostics)

    def test_multiple_changes_exhaust_budget_and_warn(self):
        files = {f"file{i}.py":"@@ -1 +1 @@\n-old()\n+updated()" for i in range(7)}
        pr = request(files,{path:"updated()" for path in files})
        docs = self.select(pr,99)
        self.assertEqual(len(docs),5)
        self.assertEqual(len({d["path"] for d in docs}),5)
        self.assertTrue(any("incomplete for 2" in w for w in self.warnings))
        self.assertEqual(self.select(pr,0),[])
        self.assertEqual(self.select(pr,-1),[])

    def test_multiple_hunks_and_files_share_changed_budget(self):
        files = {"large.py":"@@ -1 +1 @@\n-old()\n+first()\n@@ -96 +96 @@\n-old()\n+last()",
                 "small.py":"@@ -1 +1 @@\n-old()\n+middle()"}
        pr = request(files,{"large.py":"first()\n"+"padding\n"*94+"last()", "small.py":"middle()"})
        self.assertEqual(len({d["path"] for d in self.select(pr,2)}),2)
        self.assertTrue(self.warnings)
        self.assertEqual(len(self.select(pr,3)),3)
        self.assertFalse(self.warnings)

    def test_deletion_only_boundary_and_missing_file(self):
        for header, expected in [("@@ -60 +59,0 @@",60),("@@ -91 +90,0 @@",90)]:
            pr = request({"module.py":header+"\n-can_admit(entry)"},
                         {"module.py":"\n".join(f"row_{i}" for i in range(1,91)),
                          "limits.py":self.sources["limits.py"]})
            docs = self.select(pr)
            self.assertEqual(docs[0]["path"],"module.py")
            self.assertIn(f"row_{expected}",docs[0]["text"])
            self.assertIn("removed_call_definition",self.selections[1]["reasons"])
            self.assertFalse(self.warnings)
        pr = request({"removed.py":"@@ -1 +0,0 @@\n-can_admit(entry)"},{"limits.py":self.sources["limits.py"]})
        self.assertEqual([d["path"] for d in self.select(pr)],["limits.py"])
        self.assertTrue(any("unavailable" in w for w in self.warnings))
        pr.sources = {}
        self.assertEqual(self.select(pr),[])
        self.assertTrue(self.warnings)

    def test_excerpts_are_complete_nonoverlapping_and_bounded(self):
        body = "\n".join("admission "+str(i)+"x"*62 for i in range(290))
        pr = request({"large.py":"@@ -1 +1 @@\n-prev\n+"+body.splitlines()[0]},
                     {"large.py":body, "dup1.py":"admission", "dup2.py":"admission"})
        docs = self.select(pr)
        self.assertEqual(len(docs),5)
        self.assertEqual(len({d["text"] for d in docs}),len(docs))
        for i,d in enumerate(docs):
            self.assertLessEqual(d["end"]-d["start"]+1,48)
            self.assertLessEqual(len(d["text"]),3500)
            self.assertEqual(d["text"],"\n".join(source_lines(pr.sources[d["path"]])[d["start"]-1:d["end"]]))
            for prior in docs[:i]:
                if d["path"] == prior["path"]:
                    self.assertTrue(d["start"]>prior["end"] or prior["start"]>d["end"])
        pr.sources["large.py"]="x"*3501
        self.assertFalse(any(d["path"]=="large.py" for d in self.select(pr)))
        self.assertTrue(any("incomplete" in w for w in self.warnings))

    def test_diagnostics_are_safe_and_do_not_change_prompt_or_provenance(self):
        docs = self.select()
        self.assertEqual(docs,retrieve(self.pr,side="head"))
        files = [parse_patch(f) for f in self.pr.files]
        catalog = build_catalog(self.pr,files,docs,review_id="example",expected_side="head")
        prompt = prompt_for(self.pr,catalog)
        self.assertNotIn("likely_caller",prompt)
        for value in ("queue.py","can_admit","backpressure","eligible entries","False"):
            self.assertNotIn(value,json.dumps(self.diagnostics))
        self.assertTrue(all(d["revision"]=="proposed" and d["side"]=="head" for d in docs))
        ref = dict(id=docs[0]["id"],line=2,quote="    if False:")
        raw = [dict(criterion=1,status="gap",reason="Unreachable",evidence=[ref])]
        checks,_,rejected = validate(self.pr,files,docs,raw,expected_side="head")
        self.assertEqual((rejected,checks[0]["evidence"][0]["revision"]),(0,"proposed"))
        docs[0]["revision"]="past"
        self.assertEqual(validate(self.pr,files,docs,raw,expected_side="head")[2],1)
        diagnostics = {}
        historical = retrieve(self.pr,side="base",diagnostics=diagnostics)
        self.assertTrue(all(d["side"]=="base" and d["revision"]=="past" for d in historical))
        self.assertNotIn("changed_source",json.dumps(diagnostics))

    def test_snapshot_reserves_changed_path_under_file_limit(self):
        paths = [f"worker{i}.py" for i in range(33)] + ["z.py"]
        tree = [dict(path=p,sha=str(i),mode="100644",size=15) for i,p in enumerate(paths)]
        def get(path, **params):
            self.assertEqual(path,"git/trees/proposed")
            return {"tree":tree}
        with patch("reviewiq.connectors.cached_blob", return_value="body"):
            sources = snapshot(get,"sample/project","proposed","worker",[],changed_paths={"z.py"})
        self.assertEqual(len(sources),30)
        self.assertIn("z.py",sources)

    def test_changed_implementation_precedes_changed_tests(self):
        files = {"tests/test_client.py":"@@ -0,0 +1,2 @@\n+eligible()\n+entries()",
                 "lib/adapter.py":"@@ -0,0 +1 @@\n+dispatch()"}
        pr = request(files, {"tests/test_client.py":"eligible()\nentries()", "lib/adapter.py":"dispatch()"})
        self.assertEqual(self.select(pr,1)[0]["path"],"lib/adapter.py")
        self.assertTrue(any("incomplete for 1" in w for w in self.warnings))

    def test_out_of_range_addition_is_not_moved_to_last_line(self):
        pr = request({"helper.py":"@@ -1,0 +2 @@\n+flush()"},{"helper.py":"# queue admission"})
        self.select(pr)
        self.assertTrue(any("incomplete" in w for w in self.warnings))
        self.assertNotIn("changed_source",json.dumps(self.diagnostics))

    def test_header_only_caller_hint_when_changed_file_missing(self):
        pr = request(self.change,{"caller.py":"def push(x):\n    enqueue(x)"})
        self.assertEqual(self.select(pr)[0]["path"],"caller.py")
        self.assertIn("likely_caller",self.selections[0]["reasons"])
        self.assertTrue(self.warnings)
