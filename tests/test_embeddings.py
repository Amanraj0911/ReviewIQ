"""Offline Phase 3C regressions. No model or accelerator required."""
import math
import sys
import unittest
from unittest.mock import MagicMock, patch

from reviewiq.chunking import Budget, plan
from reviewiq.embed_snapshot import manifest
from reviewiq.embeddings import EmbeddingError, Identity, LocalProvider, normalized
from reviewiq.knowledge import KnowledgeError, validate_chunk


def snapshot():
    return dict(external_id=72, owner="fictional", name="metrics", sha="a"*40, files=[
        {"path":"a.py","content":"def increment(x):\r\n    return x + 1\r\n"},
        {"path":"b.ts","content":"export const count = 2;\n"},
    ])


class Fake:
    identity = Identity("test-only", "fixture-1", 3, "words/fixture-1", {"pooling":"test-only"})

    def __init__(self):
        self.calls = 0
        self.fail_on = None

    def count(self, text):
        return len(text.split()) + 2

    def encode(self, texts):
        self.calls += 1
        if self.calls == self.fail_on:
            raise EmbeddingError("Synthetic inference failure.")
        return [[float(len(t)), 1.0, 2.0] for t in texts]


class EmbeddingTests(unittest.TestCase):
    def test_chunk_coverage_and_repeatability(self):
        provider = Fake()
        for path, decl in (("a.py","def f():"),("a.cs","public void F()"),("a.js","function f()"),
                           ("a.ts","interface IDemo"),("a.txt","block")):
            source = "\r\n".join(["// α beta",decl,"  one","", "  two","three four"]*5)+"\r\n"
            args = (path, source, provider.count, Budget(10,12,5))
            chunks, skipped = plan(*args)
            self.assertEqual(plan(*args), (chunks, skipped))
            self.assertFalse(skipped)
            self.assertTrue(any(b.start <= a.end for a,b in zip(chunks,chunks[1:])))
            covered = set()
            for n, chunk in enumerate(chunks):
                self.assertEqual(n, chunk.ordinal)
                self.assertLessEqual(provider.count(chunk.text), 12)
                validate_chunk(source, chunk.start, chunk.end, chunk.text)
                covered.update(range(chunk.start,chunk.end+1))
            self.assertEqual(covered, set(range(1,31)))

    def test_long_line_and_empty_files(self):
        count = lambda text: len(text) + 2
        chunks, excluded = plan("a.py","α\n"+"x"*20+"\nend",count,Budget(8,10,2))
        self.assertEqual(excluded,[2])
        self.assertEqual([c.text for c in chunks],["α","end"])
        for text in ("","\r\n","   "):
            self.assertEqual(plan("a",text,count,Budget()),([],[]))

    def test_invalid_inputs(self):
        for limits in ((512,513,0),(5,5,5),(10,8,1)):
            with self.assertRaises(ValueError):
                Budget(*limits)
        for v in ([0,0], [1, math.inf], [math.nan,2], [1], [True,1]):
            with self.assertRaises(EmbeddingError):
                normalized(v,2)
        self.assertAlmostEqual(math.hypot(*normalized([3,4],2)),1)
        data = snapshot()
        data["files"].append(data["files"][0])
        with self.assertRaises(KnowledgeError):
            manifest(data)
        with self.assertRaises(EmbeddingError):
            LocalProvider(".", "gpu")

    def test_lazy_dependency_and_device_selection(self):
        with patch.dict(sys.modules, {"onnxruntime":None}):
            provider = LocalProvider(".")
            with self.assertRaises(EmbeddingError):
                _ = provider.identity
        ort = MagicMock()
        ort.get_available_providers.return_value = ["CPUExecutionProvider"]
        ort.InferenceSession.return_value.get_providers.return_value = ["CPUExecutionProvider"]
        self.assertEqual(provider._device_session(ort,"graph",None)[1],"cpu")
        self.assertEqual(provider.events,["auto_selected_cpu"])
        with self.assertRaises(EmbeddingError):
            LocalProvider(".", "cuda")._device_session(ort,"graph",None)

    def test_oom_reduction_and_safe_errors(self):
        provider = LocalProvider(".", "cuda", 2)
        provider._identity = Identity("mock","1",2,"tok",{"device":"cuda"})
        with patch.object(provider, "_batch", side_effect=[
                RuntimeError("out of memory"),[[1,0]],[[0,1]]]) as model:
            self.assertEqual(provider.encode(["a","b"]),[[1,0],[0,1]])
            self.assertEqual(model.call_count,3)
            self.assertEqual(provider.events,["cuda_oom_batch_1"])
        with patch.object(provider,"_batch",side_effect=RuntimeError("private source")):
            with self.assertRaisesRegex(EmbeddingError,"^Local inference failed[.]$"):
                provider.encode(["private source"])
