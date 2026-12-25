"""Exercise checkpoint, interruption and resume through the normal benchmark CLI."""
from contextlib import redirect_stdout,redirect_stderr
import json
import os
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from benchmark.run import main
from benchmark.rescore import rescore


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sent = 0

    def run_mock(self, folder, statuses, ceiling, source=None, model="example"):
        def handler(req):
            self.sent += 1
            status = next(sequence)
            if isinstance(status,BaseException):
                raise status
            if status!=200:
                return httpx.Response(status,text="private body")
            output=json.dumps([dict(criterion=i,status="unknown",reason="Insufficient inputs",evidence=[])
                               for i in (1,2)])
            return httpx.Response(200,json={"candidates":[{"content":{"parts":[{"text":output}]}}],
                                           "usageMetadata":{"totalTokenCount":10}})
        sequence=iter(statuses)
        client=httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        args=["--mode","live","--max-requests",str(ceiling),"--out",str(self.root/folder)]
        args += ["--resume",str(source)] if source else ["--case","case-01"]
        with patch.dict(os.environ,dict(GEMINI_MODEL=model,GEMINI_API_KEY="synthetic",
                                        REVIEWIQ_MAX_DELAY="0"),clear=True), patch("dotenv.load_dotenv"), \
                patch("benchmark.run.httpx.Client",return_value=client), \
                patch("builtins.input",return_value=f"SEND {ceiling}"),redirect_stdout(StringIO()),redirect_stderr(StringIO()):
            return main(args)

    def test_recover_preserves_success_and_history_with_real_attempt_budget(self):
        self.assertEqual(self.run_mock("first",[200,503],2),1)
        source=self.root/"first/live.json"
        original=source.read_bytes()
        before=json.loads(original)
        a,b=before["arms"]
        failed=before["arms"][b]["cases"][0]
        self.assertEqual(failed["provider_error"]["events"][0]["status"],503)
        self.assertEqual(before["paired"]["cases"],[])
        self.assertEqual(self.run_mock("second",[429,200],2,source),0)
        self.assertEqual(self.sent,4)
        self.assertEqual(source.read_bytes(),original)
        after=json.loads((self.root/"second/live.json").read_text())
        self.assertEqual(after["arms"][a]["cases"],before["arms"][a]["cases"])
        row,=after["arms"][b]["cases"]
        self.assertEqual(row["history"],[failed])
        self.assertEqual(row["provider"]["request"]["events"][0]["status"],429)
        self.assertEqual([s["attempts_reserved"] for s in after["sessions"]],[2,2])
        self.assertEqual(after["paired"]["cases"],["case-01"])
        self.assertEqual(after["arms"][b]["counts"]["criteria"],2)
        self.assertEqual(rescore(after)["arms"][b]["tokens"],{"totalTokenCount":10})
        self.assertEqual(self.run_mock("third",[],2,self.root/"second/live.json"),0)
        self.assertEqual(self.sent,4)
        self.assertNotIn("private body",json.dumps(after))

    def test_interrupt_can_resume_from_durable_manifest(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_mock("first",[503,KeyboardInterrupt()],3)
        source=self.root/"first/live.json"
        result=json.loads(source.read_text())
        rows=[g["cases"][0] for g in result["arms"].values()]
        self.assertEqual([r["error"] for r in rows],["InterruptedOrInFlight","Pending"])
        self.assertEqual(self.run_mock("restored",[200,200],2,source),0)
        self.assertEqual(rows[0]["attempt_errors"][0]["status"],503)
        self.assertEqual(self.sent,4)

    def test_rejects_mismatches_and_duplicate_cases_before_sending(self):
        self.run_mock("first",[200,503],2)
        source=self.root/"first/live.json"
        with self.assertRaises(SystemExit):
            self.run_mock("bad",[],1,source,model="changed")
        for kind in ("fingerprint","prompt","strategy","context","schema","output","duplicate"):
            record=json.loads(source.read_text())
            group=record["arms"]["dependency-aware-v1"]
            if kind=="fingerprint": record["suite_sha256"]="different"
            if kind=="prompt": record["prompt_version"]="different"
            if kind=="strategy": record["configuration"]["strategies"]=[]
            if kind=="output": record["configuration"]["output_limit"]=1
            if kind=="schema": record["configuration"]["input_sha256"]="changed"
            if kind=="context": group["cases"][0]["context"]=[]
            if kind=="duplicate": group["cases"]*=2
            path=self.root/"changed.json"
            path.write_text(json.dumps(record))
            with self.assertRaises((ValueError,SystemExit)):
                self.run_mock("bad",[],1,path)
        self.assertEqual(self.sent,2)

    def test_phase_2f_artifact_recovered_from_successful_sibling_metadata(self):
        self.run_mock("first",[200,503],2)
        record=json.loads((self.root/"first/live.json").read_text())
        del record["configuration"],record["sessions"]
        failed=record["arms"]["dependency-aware-v1"]["cases"][0]
        failed["error"]="HTTPStatusError"
        del failed["provider_error"]
        path=self.root/"legacy.json"
        path.write_text(json.dumps(record))
        self.assertEqual(self.run_mock("restored",[200],1,path),0)
        restored=json.loads((self.root/"restored/live.json").read_text())
        hist,=restored["arms"]["dependency-aware-v1"]["cases"][0]["history"]
        self.assertEqual(hist["error"],"HTTPStatusError")
        self.assertNotIn("provider_error",hist)
