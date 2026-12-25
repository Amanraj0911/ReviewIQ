"""Offline checks using hand rankings and frozen local files only."""
from contextlib import redirect_stderr
from dataclasses import asdict
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from benchmark.persistent import suite
from benchmark.persistent.__main__ import parse
from benchmark.persistent.experiment import select
from benchmark.persistent.indexing import difference
from benchmark.persistent.metrics import aggregate, choose, score, summary
from benchmark.persistent.report import evaluate, markdown

SCOPE = dict(external_id=33, sha="b"*40)
GOLD = dict(**SCOPE, targets=[["a.py", 2, 3, 2], ["b.py", 9, 9, 1]])


def hit(path, start, end):
    return dict(path=path, start_line=start, end_line=end, bytes=10, tokens=5)


def observed(*hits):
    return dict(**SCOPE, hits=hits)


class MetricTests(unittest.TestCase):
    def test_graded_and_overlapping(self):
        row = observed(hit("b.py", 8, 10), hit("b.py", 9, 12), hit("a.py", 1, 4))
        values = score(GOLD, row, 5)
        self.assertEqual(values["grades"], [1, 0, 2])
        self.assertEqual(values["tokens"], 15)
        self.assertEqual(values["precision"], 3/5)
        self.assertEqual(values["recall"], 1)
        self.assertEqual(values["rr"], 1)
        self.assertAlmostEqual(values["ndcg"], (1 + 3/2) / (3 + .63092975357))
        self.assertEqual(score(GOLD, row, 1)["recall"], .5)
        self.assertEqual(score(GOLD, row, 1)["ndcg"], 1/3)

    def test_one_chunk_discovers_multiple_ranges_independent_of_label_order(self):
        targets = [["a.py", 2, 3, 1], ["a.py", 5, 6, 2]]
        row = observed(hit("a.py", 1, 6), hit("a.py", 4, 8))
        for order in (targets, targets[::-1]):
            gold = dict(**SCOPE, targets=order)
            first = score(gold, row, 1)
            self.assertEqual(first["precision"], 1)
            self.assertEqual(first["recall"], 1)
            self.assertEqual(first["ndcg"], 1)
            self.assertEqual(score(gold, observed(row["hits"][0]), 2)["precision"], .5)
            both = score(gold, row, 2)
            self.assertEqual(both["grades"], [2, 0])
            self.assertEqual(both["precision"], 1)
            self.assertAlmostEqual(both["ndcg"], 3 / (3 + .63092975357))

    def test_overlap_and_exact_duplicate_consume_slots(self):
        row = observed(hit("a.py", 1, 3), hit("a.py", 2, 4), hit("a.py", 1, 3))
        values = score(GOLD, row, 3)
        self.assertEqual(values["precision"], 2/3)
        self.assertEqual(values["recall"], .5)
        self.assertEqual(values["grades"], [2, 0, 0])
        self.assertAlmostEqual(values["ndcg"], 3 / (3 + .63092975357))
        self.assertEqual(values["tokens"], 15)

    def test_overlap_can_reveal_a_new_target_and_reach_ideal(self):
        gold = dict(**SCOPE, targets=[["a.py", 2, 3, 2], ["a.py", 5, 6, 1]])
        row = observed(hit("a.py", 1, 4), hit("a.py", 2, 6))
        self.assertEqual(score(gold, row, 1)["recall"], .5)
        values = score(gold, row, 2)
        self.assertEqual(values["grades"], [2, 1])
        self.assertEqual(values["recall"], 1)
        self.assertEqual(values["ndcg"], 1)
        self.assertEqual(score(gold, observed(), 2)["ndcg"], 0)

    def test_invalid_cutoff_or_duplicate_target(self):
        for k in (0, -1, True):
            with self.assertRaises(ValueError):
                score(GOLD, observed(), k)
        with self.assertRaises(ValueError):
            score(dict(**SCOPE, targets=[["a.py", 1, 2, 1], ["a.py", 1, 2, 2]]), observed(), 1)

    def test_partial_and_wrong_scope(self):
        row = observed(hit("a.py", 1, 2), hit("a.py", 3, 5), hit("dir/a.py", 2, 3), hit("a.py", 2, 3))
        self.assertEqual(score(GOLD, row, 3)["hit_rate"], 0)
        self.assertEqual(score(GOLD, row, 5)["rr"], .25)
        for change in (dict(sha="c"*40), dict(external_id=34)):
            with self.assertRaises(ValueError):
                score(GOLD, row | change, 5)

    def test_macro_order_and_empty(self):
        labels = {"a": GOLD, "b": GOLD, "c": dict(**SCOPE, targets=[])}
        rows = dict(b=observed(), a=observed(hit("a.py", 1, 3)), c=observed(hit("b.py", 9, 9)))
        report = aggregate(labels, rows, 3)
        self.assertEqual(json.dumps(report), json.dumps(aggregate(labels, dict(reversed(rows.items())), 3)))
        self.assertEqual(report["absent"], dict(n=1, nonempty=1, hits=1))
        self.assertAlmostEqual(report["macro"].pop("ndcg"), 1.5/(3 + .63092975357))
        self.assertEqual(report["macro"], dict(recall=.25, precision=1/6, hit_rate=.5, mrr=.5))
        only = aggregate(labels, {"c": observed()}, 5)
        self.assertIsNone(only["macro"]["recall"])
        self.assertEqual(only["absent"]["nonempty"], 0)
        self.assertEqual(summary(range(1, 21)), dict(n=20, median=10.5, p95=19))

    def test_selection_uses_multiple_metrics(self):
        base = dict(macro=dict(recall=.5, ndcg=.8, mrr=.9))
        other = dict(macro=dict(recall=1, ndcg=.5, mrr=.5))
        self.assertEqual(choose(dict(first=base, second=base, third=other)), "first")
        with self.assertRaises(ValueError):
            select(suite.load(), {name: {} for name in suite.CONFIGS})

    def test_vector_tolerance(self):
        self.assertLess(difference({1: [1.]}, {1: [.999999]}, 1e-5), 1e-5)
        for bad in ({2: [1.]}, {1: [.8]}, {1: [1., 0.]}):
            with self.assertRaises(ValueError):
                difference({1: [1.]}, bad, 1e-5)
        with self.assertRaises(ValueError):
            difference({1: [1., 0.]}, {1: [1., float("nan")]}, 1e-5)


class ExperimentTests(unittest.TestCase):
    def test_frozen_dataset(self):
        data = suite.load()
        self.assertEqual(data.fingerprint, "68fa1ec31857892b06151565e0a9de324920184a5b77dbdb2e5b0e338ddfe67e")
        self.assertEqual(len(data.snapshots), 8)
        for split in suite.SPLITS:
            self.assertEqual(len(data.cases(split)), 18)
            self.assertEqual(sum(not data.labels[key]["targets"] for key in data.cases(split)), 2)
        self.assertFalse({q.repo for q in data.cases("dev").values()} &
                         {q.repo for q in data.cases("heldout").values()})

    def test_dataset_accepts_distinct_ranges_and_rejects_bad_labels(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for path in suite.ROOT.glob("*.json"):
                (root / path.name).write_bytes(path.read_bytes())
            labels = suite.load().labels
            labels["parcel-1"]["targets"] = [["limits.py", 1, 1, 1], ["limits.py", 2, 2, 2]]
            (root / "labels.json").write_text(json.dumps(labels), encoding="utf8")
            self.assertEqual(suite.load(root).labels, labels)
            for change in (dict(targets=[["limits.py", 1, 99, 1]]), dict(sha="c"*40),
                           dict(targets=[["limits.py", 1, 1, 0]]),
                           dict(targets=[["limits.py", 1, 1, 1], ["limits.py", 1, 1, 2]])):
                labels = suite.load().labels
                labels["parcel-1"].update(change)
                (root / "labels.json").write_text(json.dumps(labels), encoding="utf8")
                with self.assertRaises(ValueError):
                    suite.load(root)

    def test_cli(self):
        out = ["--out", f"benchmark-results/{uuid4().hex}"]
        self.assertEqual(parse(out + ["--tune"]).top_k, 5)
        for invalid in ("--repeats 0", "--top-k 11", "--config unknown", "--strategy nonsense",
                        "--tune --split heldout", "--strategy bm25 --config semantic2",
                        "--out ../outside", "--rescore sample.json --indexing"):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                parse(out + invalid.split())
        self.assertEqual(suite.ranking("semantic", "default", 5).weights,
                         dict(lexical=0, semantic=1, dependency=0))

    def test_offline_report(self):
        data = suite.load()
        rows = {key: dict(external_id=q.external_id, sha=q.sha, hits=[], seed=None,
                          timings=[dict(encode=None, database=3, ranking=1, total=4)])
                for key, q in data.cases("dev").items()}
        raw = dict(version=suite.VERSION, fingerprint=data.fingerprint, selected=None, load_ms=100,
                   model=dict(tokenizer="example", name="example"), strategy=suite.BUDGET.strategy("example"),
                   environment={}, batch_size=8, corpora={}, tuning={}, indexing={},
                   configs={n: asdict(v) for n, v in suite.CONFIGS.items()},
                   settings=dict(split="dev", tune=False, top_k=5, repeats=1, strategy="bm25", config="default"),
                   observations=dict(dev=dict(bm25=rows)))
        result = evaluate(data, raw)
        self.assertIn("parcel-1", markdown(result))
        self.assertEqual(result["results"]["dev"]["bm25"]["milliseconds"]["total"]["n"], 18)
        for change in (dict(fingerprint="unknown"), dict(observations={})):
            with self.assertRaises(ValueError):
                evaluate(data, raw | change)
