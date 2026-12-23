"""Offline benchmark regressions. All provider behavior is synthetic."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark.metrics import reference_counts, score_case, summarize
from benchmark.rescore import rescore
from benchmark.run import ARMS, load_suite, main, prepare


class BenchmarkTests(unittest.TestCase):
    def test_metrics_and_unknown_origins(self):
        verdicts = ["gap","met","gap","unknown","unknown","met"]
        labels = dict(requirements=[dict(verdict=v,defect="d" if v=="gap" else None,
                                         locations=[["a",2]]) for v in verdicts],
                      retrieval_targets=[["a",2],["b",5]])
        ref = dict(path="a",line=2,side="head")
        checks = [dict(status=v,evidence=[ref] if i==0 else []) for i,v in
                  enumerate(["gap","gap","unknown","unknown","unknown","met"])]
        findings = [dict(criterion=1,placement="summary"),dict(criterion=2,placement="inline",path="a",line=3)]
        diagnostics = dict(received=5,accepted=3,rejected=1,model_unknown=[4],missing=[5])
        docs = [dict(path="a",start=1,end=2)]*5+[dict(path="b",start=1,end=5)]
        n,outcomes = score_case(labels,checks,findings,diagnostics,docs,(4,3))
        metrics = summarize(n,"live")
        self.assertEqual(metrics,dict(retrieval_recall_at_5=.5,acceptance=.6,evidence_validity=.75,
            unknown_rate=.5,accuracy=.5,precision=.5,recall=.5,f1=.5,false_positive_rate=.5,false_negative_rate=.5))
        self.assertEqual([r["origin"] for r in outcomes],["accepted","accepted","rejected","explicit_unknown","missing","accepted"])
        checks[0]["evidence"][0]["side"]="base"
        n,_ = score_case(labels,checks,findings,diagnostics,docs,(4,3))
        self.assertEqual((n["tp"],n["fp"],n["fn"]),(0,2,2))

    def test_empty_denominators_and_mock_metrics(self):
        self.assertTrue(all(v is None for v in summarize(Counter(),"live").values()))
        self.assertNotIn("accuracy",summarize(Counter(),"mock"))
        self.assertNotIn("acceptance",summarize(Counter(),"offline"))

    def test_fixture_provenance_pairing_and_catalog(self):
        suite = load_suite()
        self.assertEqual(Counter(g["language"] for _,g in suite.values()),{"C#":4,"Python":4,"JavaScript":4})
        for key,(pr,gold) in suite.items():
            for arm in ARMS:
                with patch("reviewiq.index.os.getenv",return_value=""):
                    files,docs,catalog,prompt,_,_ = prepare(pr,arm,key)
                for row in files[0]["rows"]:
                    if row["new"]:
                        self.assertEqual(row["text"],pr.sources[files[0]["path"]].splitlines()[row["new"]-1])
                self.assertLessEqual(len(docs),5)
                for label in gold["requirements"]:
                    self.assertNotIn(label["rationale"],prompt)
                    if label["defect"]:
                        self.assertNotIn(label["defect"],prompt)
                ref = next(iter(catalog.entries))
                self.assertEqual(reference_counts([dict(evidence=[ref,"invented",None])],catalog),(3,1))

    def test_live_gate_precedes_client_and_credentials(self):
        with patch("benchmark.run.generate") as provider, patch("dotenv.load_dotenv") as config, \
                patch("benchmark.run.httpx.Client") as client, redirect_stderr(StringIO()),redirect_stdout(StringIO()):
            for ceiling in (0,1,25):
                with self.assertRaises(SystemExit):
                    main(["--mode","live","--max-requests",str(ceiling)])
            with patch("builtins.input",return_value="no"),self.assertRaises(SystemExit):
                main(["--mode","live","--case","case-01","--max-requests","2"])
            provider.assert_not_called()
            config.assert_not_called()
            client.assert_not_called()

    def test_live_adapter_with_mocked_transport_and_offline_rescoring(self):
        # Exercise live orchestration entirely through a fake provider.
        def fake(client,prompt,*,schema,metadata,max_output_tokens,budget,on_failure):
            self.assertTrue(budget())
            metadata.update(model="fake",token_usage={"totalTokenCount":9})
            self.assertEqual(max_output_tokens,2048)
            payload=json.loads(prompt.split("DATA\n",1)[1])
            ref=next(row.split()[0][1:] for row in payload["diffs"][0]["lines"] if row.startswith("+E"))
            return json.dumps([dict(criterion=1,status="gap",reason="Boundary admitted",evidence=[ref]),
                               dict(criterion=2,status="unknown",reason="Unsure",evidence=[])])
        with tempfile.TemporaryDirectory() as tmp, patch("builtins.input",return_value="SEND 2"), \
                patch("dotenv.load_dotenv"), patch.dict(os.environ,GEMINI_MODEL="fake"), \
                patch("benchmark.run.httpx.Client"),redirect_stdout(StringIO()), \
                patch("benchmark.run.generate",side_effect=fake) as provider:
            self.assertEqual(main(["--mode","live","--case","case-01","--max-requests","2","--out",tmp]),0)
            self.assertEqual(provider.call_count,2)
            record=json.loads((Path(tmp)/"live.json").read_text())
            self.assertNotIn("Boundary admitted",json.dumps(record))
            metrics = record["arms"][ARMS[0]]["metrics"].copy()
            self.assertEqual(metrics["accuracy"],.5)
            record["arms"][ARMS[0]]["metrics"]={}
            self.assertEqual(rescore(record)["arms"][ARMS[0]]["metrics"],metrics)
            self.assertEqual(record["arms"][ARMS[1]]["tokens"],{"totalTokenCount":9})
            record["mode"]="mock"
            with self.assertRaises(ValueError):
                rescore(record)

    def test_offline_modes_reproducible_and_network_free(self):
        with tempfile.TemporaryDirectory() as tmp, patch("benchmark.run.generate") as provider, \
                patch("dotenv.load_dotenv") as config,redirect_stdout(StringIO()):
            for mode in ("offline","mock"):
                args=["--mode",mode,"--out",tmp]
                main(args)
                file=Path(tmp)/(mode+".json")
                original=file.read_bytes()
                main(args)
                self.assertEqual(file.read_bytes(),original)
                for arm in json.loads(original)["arms"].values():
                    self.assertEqual(arm["completed"],12)
                    self.assertNotIn("accuracy",arm["metrics"])
            provider.assert_not_called()
            config.assert_not_called()
