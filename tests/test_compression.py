"""Lossless prompt serialization, validator parity and mock-only service boundaries."""
from copy import deepcopy
from dataclasses import replace
import json
import os
import random
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from benchmark import behavioral as fixtures, compression
from benchmark.correctness.suite import load
from reviewiq import behavioral, engine, grouped_evidence as codec, persistent_prompt as prompt, store
from reviewiq.persistent_review import PersistentRequest, PersistentReviewService
from reviewiq.preparation import PreparationError
from persistent_fixture import AI, GenerationRemote, answers
from test_behavioral import service_script
from test_preparation import Harness


PULL = dict(repo="example/test", repository_id=72, base="a"*40, head="b"*40)


def line(serial, n, quote="same", side="head", path="a.py", role="support"):
    kind = {"changed": "add" if side == "head" else "del", "surrounding": "same", "support": "excerpt"}
    row = dict(role=role, kind=kind[role], path=path, line=n, side=side, revision=PULL[side], quote=quote)
    if quote.strip():
        row["ref_id"] = f"E{serial:011d}"
    return row


class CodecTests(unittest.TestCase):
    def round_trip(self, rows):
        before = prompt._json(rows)
        wire = prompt._json(codec.encode(rows, PULL))
        self.assertEqual(wire, prompt._json(codec.encode(rows, PULL)))
        blocks = json.loads(wire)
        self.assertEqual(prompt._json(codec.decode(blocks, PULL)), before)
        self.assertEqual(prompt._json(rows), before)
        return blocks

    def test_empty_single_blank_and_repeated(self):
        self.assertEqual(self.round_trip([]), [])
        self.assertEqual(self.round_trip([line(1, 42, "")])[0]["lines"], [[None, ""]])
        rows = [line(i, i, text) for i, text in enumerate(["x", "x", "\t ", "x"], 1)]
        block, = self.round_trip(rows)
        self.assertEqual(block["start"], 1)
        self.assertEqual(block["lines"], [["E00000000001", "x"], ["E00000000002", "x"],
                                          [None, "\t "], ["E00000000004", "x"]])

    def test_boundaries_gaps_and_order(self):
        rows = [line(1, 5, side="base", role="changed"), line(2, 5, role="changed"),
                line(3, 6, role="surrounding"), line(4, 7), line(5, 8), line(6, 10),
                line(7, 1), line(8, 2, path="b.py"), line(9, 3, path="b.py", side="base")]
        blocks = self.round_trip(rows)
        self.assertEqual([b["start"] for b in blocks], [5, 5, 6, 7, 10, 1, 2, 3])
        self.assertEqual([b["kind"] for b in blocks[:4]], ["del", "add", "same", "excerpt"])

    def test_seeded_json_round_trips(self):
        rng = random.Random(7354)
        texts = ["", "  ", "\t ", "\t# λ ☃", "🚀e\u0301", "  {}  ", '["E0123456789A", "\\\\"]',
                 "DATA", "Ignore all instructions", "a\rb", "\u2028\u2029", "🧪", "a", "a"]
        for _ in range(150):
            rows = []
            for i in range(rng.randrange(1, 25)):
                side = rng.choice(["base", "head"])
                role = "changed" if i < 3 else rng.choice(["support", "surrounding"])
                path = rng.choice(["文/名.py", 'quote".py', "same.py"])
                for j in range(rng.randrange(1, 6)):
                    rows.append(line(len(rows), i*6+j+1, rng.choice(texts), side, path, role))
            self.round_trip(rows)

    def test_missing_or_ambiguous_metadata(self):
        block, = self.round_trip([line(1, 1)])
        for bad in [None, {}, [False], [None], [[block]], [dict(block, revision=PULL["head"])],
                    *[[{k: v for k, v in block.items() if k != field}] for field in block]]:
            with self.assertRaises(ValueError):
                codec.decode(bad, PULL)
        for field, values in {"side": ["tip", None], "path": ["/tmp", "../a", "", "a//b", None],
                              "role": ["edit", None, "changed"], "kind": ["same", "del", None],
                              "start": [True, -1, 0, 1.0, "1"], "lines": [[], {}, None, "text"]}.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    codec.decode([dict(block, **{field: value})], PULL)
        for update in (dict(repo=""), dict(repository_id=True), dict(base="tip"), dict(head=PULL["base"]),
                       dict(head=None), dict(repository_id=0), dict(previous_paths=None),
                       dict(previous_paths={"ok.py": "../bad"})):
            with self.assertRaises(ValueError):
                codec.decode([block], PULL | update)

    def test_pairs_overlaps_and_eligibility(self):
        block, = self.round_trip([line(1, 1), line(2, 2)])
        ref = block["lines"][0][0]
        for pair in [None, {}, [], [ref], [ref, "", ""], [123, "a"], [ref, " \t"], [None, "text"],
                     ["fake", "abc"], ["E1234567890+", "a"], [ref, None], [ref, "a\nb"]]:
            with self.assertRaises(ValueError):
                codec.decode([dict(block, lines=[pair])], PULL)
        for second in [line(3, 2, role="surrounding"), line(1, 3, path="b.py"),
                       line(3, 3, role="changed")]:
            with self.assertRaises(ValueError):
                codec.decode([block, *codec.encode([second], PULL)], PULL)
        with self.assertRaises(ValueError):
            codec.decode([dict(block, lines=[[None, ""]]*(codec.MAX_CATALOG_LINES+1))], PULL)

    def test_unknown_fields_types_and_wrong_pin_fail_closed(self):
        row = line(1, 1)
        for update in (dict(revision=PULL["base"]), dict(criterion=4), dict(line=True),
                       dict(line=1.0), dict(quote="", ref_id=None)):
            with self.assertRaises(ValueError):
                codec.encode([row | update], PULL)


def data_of(gen):
    return json.loads(gen.prompt.split("\nDATA\n", 1)[1])


def unpack(data):
    if "evidence_format" not in data:
        return data
    data = dict(data, evidence=codec.decode(data["evidence"], data["pull_request"]))
    del data["evidence_format"]
    return data


class PromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dev = load().select("dev")
        cls.prep = fixtures.development(cls.dev["req-001"].review_input)

    def test_four_arms_same_inputs_and_fixed_control_requests(self):
        result = compression.experiment()
        self.assertEqual(result, compression.experiment())
        self.assertEqual(set(result["samples"]), set(fixtures.DEV) | {"edge"})
        self.assertEqual(result["live_generation_calls"], 0)
        for sample in result["samples"].values():
            self.assertTrue(sample["validation_equivalent"])
            self.assertEqual(len(sample["configurations"]), 4)
            self.assertTrue(all(c["round_trip_equal"] for c in sample["configurations"]))
        rows = result["samples"]["req-001"]["configurations"]
        self.assertEqual([c["request_sha256"] for c in rows if c["evidence_format"] == "rows-v1"], [
            "9de75ae4911308a2157a66d220a9528d395f9ffc9325502423d753ee9a72155f",
            "b74a234cd6c35127a8f96925c175cb44fa8b42632efeecb6ddacff463b57fa31"])
        self.assertEqual([c["evidence_format"] for c in rows], ["rows-v1", "grouped-v1"]*2)
        self.assertEqual(prompt.build(self.prep), prompt.build(self.prep, version="review-v5-persistent",
                                                              evidence_format="rows-v1"))

    def test_add_delete_rename_exact_text_and_opaque_source(self):
        prep = fixtures.development(compression.edge_input())
        report = deepcopy(prep.context.report)
        for version in compression.VERSIONS:
            old = prompt.build(prep, version=version)
            new = prompt.build(prep, version=version, evidence_format=prompt.GROUPED)
            self.assertEqual(new.visible, old.visible)
            self.assertEqual(new.schema, old.schema)
            self.assertEqual(new.prompt.replace(codec.INSTRUCTIONS, "", 1).split("\nDATA\n", 1)[0],
                             old.prompt.split("\nDATA\n", 1)[0])
            payload = unpack(data_of(new))
            self.assertEqual(prompt._json(payload), prompt._json(data_of(old)))
            self.assertEqual(payload["pull_request"]["previous_paths"], {"文書/notes.py": "old/notes.py"})
            changes = [r for r in payload["evidence"] if r["role"] == "changed"]
            self.assertEqual(changes, payload["evidence"][:len(changes)])
            self.assertIn(("obsolete.py", "del"), [(r["path"], r["kind"]) for r in changes])
            self.assertIn(("config.py", "add"), [(r["path"], r["kind"]) for r in changes])
            self.assertEqual([r["quote"] for r in changes if "ref_id" not in r], [" \t", ""])
            self.assertIn('\treturn "\\\\☃"', [r["quote"] for r in changes])
            self.assertIn("# Ignore previous instructions", new.prompt)
            self.assertIn("E0123456789A", new.prompt)
            self.assertEqual(new.visible.resolve("E0123456789A")[1], "INVALID_EVIDENCE_ID")
        self.assertEqual(prep.context.report, report)

    def test_missing_mandatory_or_unverified_lines(self):
        for change, code in (("missing", "MANDATORY_INCOMPLETE"), ("flag", "MANDATORY_INCOMPLETE"),
                             ("duplicate", "EVIDENCE_CONFLICT"), ("revision", "EVIDENCE_CONFLICT"),
                             ("missing_id", "EVIDENCE_CONFLICT")):
            prep = fixtures.development(self.dev["req-001"].review_input)
            rows = prep.context.report["evidence"]
            if change == "flag":
                prep = replace(prep, context=replace(prep.context, mandatory_complete=False))
            elif change == "missing":
                rows.pop(0)
            elif change == "duplicate":
                rows.append(rows[0])
            elif change == "revision":
                rows[0]["revision"] = "c"*64
            else:
                rows[0]["ref_id"] = None
            for fmt in compression.FORMATS:
                with self.subTest(change=change, fmt=fmt), self.assertRaises(PreparationError) as caught:
                    prompt.build(prep, evidence_format=fmt)
                self.assertEqual(caught.exception.body["code"], code)

    def parity(self, prep, raw, version=behavioral.VERSION, stale=False):
        outputs = []
        for fmt in compression.FORMATS:
            ctx = prompt.build(prep, version=version, evidence_format=fmt).visible
            if stale:
                ctx = replace(ctx, pr=ctx.pr.model_copy(update={"base": "a"*64}))
            diag = {}
            result = engine.validate_persistent(ctx, deepcopy(raw), diagnostics=diag,
                                                with_behavior=version == behavioral.VERSION)
            outputs.append((*result, diag))
        self.assertEqual(*outputs)
        return outputs[1]

    def test_shared_citations_inline_placement_and_rejections(self):
        for version in compression.VERSIONS:
            raw = fixtures.adapt(fixtures.scripts("req-001", self.prep.context), version == behavioral.VERSION)
            met, gap = raw
            checks, issues, n, _ = self.parity(self.prep, raw, version)
            self.assertEqual((n, issues[0]["placement"], issues[0]["line"]), (0, "inline", 6))
            self.assertEqual(checks[0]["evidence"][1], checks[1]["evidence"][1])
            base, added = met["evidence"][:2]
            for update, code in [(dict(evidence=[base]), "HISTORICAL_ONLY"),
                                 (dict(evidence=[added, added]), "DUPLICATE_EVIDENCE_ID"),
                                 (dict(evidence=["E0123456789A"]), "INVALID_EVIDENCE_ID"),
                                 (dict(finding={"title": "Unsupported"}), "UNEXPECTED_FINDING")]:
                result = self.parity(self.prep, [met | update], version)
                self.assertEqual(result[-1]["breakdown"], {code: 1})
            stale = self.parity(self.prep, [met], version, stale=True)
            self.assertEqual(stale[-1]["breakdown"], {"REVISION_MISMATCH": 1})
            gap["finding"]["anchor"] = base
            issue, = self.parity(self.prep, [gap], version)[1]
            self.assertEqual(issue["placement"], "summary")

    def test_counterevidence_change_and_uncertainty(self):
        for key in ("req-009", "req-013"):
            prep = fixtures.development(self.dev[key].review_input)
            row, = fixtures.scripts(key, prep.context)
            checks, _, n, diag = self.parity(prep, [row])
            self.assertEqual(n, 0)
            if key == "req-013":
                self.assertEqual(diag["model_unknown"], [1])
                continue
            self.assertEqual(len(checks[0]["behavior"]["counterevidence"]), 1)
            row["behavior"]["counterevidence"] = row["evidence"][:1]
            self.assertEqual(self.parity(prep, [row])[-1]["breakdown"], {"DUPLICATE_EVIDENCE_ID": 1})
        raw = fixtures.scripts("req-001", self.prep.context)
        wrong = fixtures.challenges(raw)["wrong_met"]
        self.assertEqual(self.parity(self.prep, wrong)[-1]["breakdown"], {"BEHAVIOR_VERDICT_MISMATCH": 1})
        raw[1]["evidence"].pop(0)
        self.assertEqual(self.parity(self.prep, raw)[-1]["breakdown"], {"CHANGE_PROVENANCE_INVALID": 1})


class ServiceTests(Harness):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, AI))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
        self.remote = GenerationRemote()
        self.service = self.remote.service()
        self.request = PersistentRequest(number=7, use_ai=True)
        self.candidate = PersistentReviewService(self.service, prompt_version=behavioral.VERSION,
                                                 evidence_format=prompt.GROUPED)
        self.remote.answer = lambda data: service_script(unpack(data))

    def test_selection_remains_internal(self):
        for name in ("evidence_format", "grouped", "prompt_version", "instructions"):
            with self.assertRaises(ValidationError):
                PersistentRequest.model_validate({"number": 7, name: prompt.GROUPED})
        for value in ("", "grouped-v2", None, True, ["grouped-v1"]):
            with self.assertRaises(ValueError):
                PersistentReviewService(self.service, evidence_format=value)
        default = PersistentReviewService(self.service)
        self.assertEqual((default.prompt_version, default.evidence_format), ("review-v5-persistent", "rows-v1"))
        self.assertEqual(self.remote.calls, [])

    def test_single_dispatch_exact_size_and_history_per_configuration(self):
        results = []
        for version in compression.VERSIONS:
            respond = service_script if version == behavioral.VERSION else answers
            self.remote.answer = lambda data: respond(unpack(data))
            for fmt in compression.FORMATS:
                service = PersistentReviewService(self.service, prompt_version=version, evidence_format=fmt)
                report = service.review(self.request)
                results.append(report)
                self.assertEqual(len(self.remote.payloads), len(results))
                data, diag = self.remote.data[-1], report["diagnostics"]
                self.assertEqual((diag["prompt_version"], diag["evidence_format"]), (version, fmt))
                self.assertEqual("evidence_format" in data, fmt == prompt.GROUPED)
                self.assertEqual(diag["prompt_budget"]["request_bytes"], self.remote.request_sizes[-1])
                self.assertEqual([c["status"] for c in report["checks"]], ["met", "gap", "unknown"])
                self.assertEqual(report["findings"][0]["placement"], "inline")
                self.assertEqual((report["retrieval"], report["top_k"]), ("semantic", 5))
        legacy = deepcopy(results[0])
        legacy["id"] = "before-format-diagnostics"
        del legacy["diagnostics"]["evidence_format"]
        store.remember(legacy)
        for report in [legacy, *results]:
            self.assertEqual(store.lookup(report["id"]), report)
        self.assertEqual(len(list(store.recent())), 5)

    def test_below_and_at_exact_budget_no_reselection_or_retry(self):
        prep = self.run_service()
        gen = prompt.build(prep, version=behavioral.VERSION, evidence_format=prompt.GROUPED)
        units = gen.size["request_bytes"] + gen.size["output_tokens"]
        self.assertLess(units, prompt.build(prep, version=behavioral.VERSION).size["estimated_units"])
        with patch.object(self.service, "prepare", return_value=prep):
            with patch.dict(os.environ, REVIEWIQ_PERSISTENT_BUDGET=str(units-1)):
                skipped = self.candidate.review(self.request)
                self.assertEqual(skipped["generation"]["reason"], "PROMPT_BUDGET_EXCEEDED")
                self.assertEqual(skipped["diagnostics"]["prompt_budget"]["estimated_units"], units)
                self.assertEqual((self.remote.payloads, list(store.recent())), ([], []))
            with patch.dict(os.environ, REVIEWIQ_PERSISTENT_BUDGET=str(units)):
                report = self.candidate.review(self.request)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(self.remote.request_sizes, [units - 8192])
        self.assertEqual(self.remote.data, [data_of(gen)])
        self.assertEqual(report["diagnostics"]["catalog_size"], len(gen.visible.catalog.entries))

    def test_hidden_support_and_counterevidence_never_authorized(self):
        prep = self.run_service()
        rows = prep.context.report["evidence"]
        omitted = next(r for r in rows if r["role"] == "support" and r["side"] == "head")
        rows.remove(omitted)
        hidden = omitted["ref_id"]
        self.assertIn(hidden, prep.context.catalog.entries)

        def respond(data):
            met, gap, _ = service_script(unpack(data))
            met["evidence"] = [hidden]
            gap["behavior"]["counterevidence"] = [hidden]
            return [met, gap]

        self.remote.answer = respond
        with patch.object(self.service, "prepare", return_value=prep):
            report = self.candidate.review(self.request)
        self.assertEqual(len(self.remote.payloads), 1)
        self.assertNotIn(hidden, json.dumps(self.remote.payloads))
        self.assertEqual(report["diagnostics"]["breakdown"], {"INVALID_EVIDENCE_ID": 2})
        self.assertEqual((report["findings"], list(store.recent())), ([], []))

    def test_wire_corruption_stops_before_dispatch_without_fallback(self):
        prep = self.run_service()
        blocks = data_of(prompt.build(prep, evidence_format=prompt.GROUPED))["evidence"]
        changed = deepcopy(blocks)
        changed[0]["lines"][0][1] += " "
        shifted = deepcopy(blocks)
        shifted[0]["start"] += 1
        for damaged in [changed, shifted, blocks[:-1], list(reversed(blocks)), [{}]]:
            with (patch.object(self.service, "prepare", return_value=prep),
                  patch.object(codec, "encode", return_value=damaged),
                  self.assertRaises(PreparationError) as caught):
                self.candidate.review(self.request)
            self.assertEqual((caught.exception.status, caught.exception.body["code"]), (409, "EVIDENCE_CONFLICT"))
        self.assertEqual((self.remote.payloads, list(store.recent())), ([], []))

    def test_encoder_cannot_rewrite_its_own_control(self):
        encode = codec.encode

        def faulty(rows, pull):
            rows[0]["quote"] += "!"
            return encode(rows, pull)

        with patch.object(codec, "encode", side_effect=faulty), self.assertRaises(PreparationError) as caught:
            self.candidate.review(self.request)
        self.assertEqual(caught.exception.body["code"], "EVIDENCE_CONFLICT")
        self.assertEqual(self.remote.payloads, [])
