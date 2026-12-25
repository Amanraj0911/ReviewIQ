"""Offline indexing checks. The GitHub transport is entirely synthetic."""
import base64
from contextlib import redirect_stderr
import hashlib
from io import StringIO
import os
import unittest
from unittest.mock import patch

import httpx

from reviewiq.chunking import Budget
from reviewiq.embed_snapshot import manifest
from reviewiq.github_snapshot import acquire
from reviewiq.incremental import (Inventory, _check_baseline, _plan_target, _stored_vector,
                                  compare, main)
from reviewiq.knowledge import KnowledgeError
from reviewiq.resilience import ProviderFailure
from test_embeddings import Fake, snapshot


SHA = "a"*40


def oid(kind, raw):
    return hashlib.sha1(b"%s %d\0" % (kind, len(raw)) + raw, usedforsecurity=False).hexdigest()


def tree_id(entries):
    ordered = sorted(entries, key=lambda entry: entry["path"] + ("/" if entry["type"] == "tree" else ""))
    raw = b"".join((entry["mode"].lstrip("0") + " " + entry["path"].split("/")[-1]).encode()
                   + b"\0" + bytes.fromhex(entry["sha"]) for entry in ordered)
    return oid(b"tree", raw)


def github_fixture(files):
    """A flat set of files plus a nested source, with authentic Git tree and blob IDs."""
    objects = {"": dict(id=72, full_name="fictional/sample")}
    entries = []
    for name, body in files.items():
        blob = oid(b"blob", body)
        objects["git/blobs/" + blob] = dict(sha=blob, size=len(body), encoding="base64",
                                             content=base64.encodebytes(body).decode())
        entries.append(dict(path=name, mode="100644", type="blob", size=len(body), sha=blob))
    child = dict(path="src/x.py", type="blob", mode="100755", size=2, sha=oid(b"blob", b"x\n"))
    objects["git/blobs/" + child["sha"]] = dict(sha=child["sha"], encoding="base64", size=2, content="eAo=")
    entries.extend([dict(path="src", mode="040000", type="tree", sha=tree_id([child])),
                    dict(path="link.py", mode="120000", type="blob", sha="b"*40),
                    dict(path="lib", mode="160000", type="commit", sha="c"*40)])
    root = tree_id(entries)
    objects["git/commits/" + SHA] = dict(sha=SHA, tree=dict(sha=root))
    objects["git/trees/" + root] = dict(sha=root, truncated=False, tree=entries + [child])
    return objects


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        settings = dict(GITHUB_REPO="fictional/sample", GITHUB_TOKEN="fixture",
                        REVIEWIQ_MAX_ATTEMPTS="2", REVIEWIQ_MAX_DELAY="0")
        self.enterContext(patch.dict(os.environ, settings, clear=True))
        self.objects = github_fixture({"a.py": b"print(1)\r\n"})
        self.tree = next(value for key, value in self.objects.items() if key.startswith("git/trees/"))
        self.requests = []
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.respond)))

    def respond(self, request):
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.host, "api.github.com")
        prefix = "/repos/fictional/sample"
        self.assertTrue(request.url.path.startswith(prefix))
        key = request.url.path[len(prefix):].lstrip("/")
        self.requests.append(key)
        if key.startswith("git/trees/"):
            self.assertEqual(request.url.params["recursive"], "1")
        response = self.objects[key]
        if isinstance(response, list):
            response = response.pop(0)
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    def test_pinned_objects_scope_and_retry(self):
        self.objects = github_fixture({"a.py": b"x\n", "binary.py": b"x\0", "other.py": b"\xff",
                                       ".secret.py": b"ignored", "notes.md": b"ignored"})
        info = self.objects[""]
        self.objects[""] = [httpx.Response(503), info, info]
        data, metadata = acquire(self.client, 72, SHA.upper())
        self.assertEqual(data["sha"], SHA)
        self.assertEqual(list(manifest(data)), ["a.py", "src/x.py"])
        self.assertEqual(data["files"][1]["content"], "x\n")
        self.assertEqual({item["reason"] for item in metadata["exclusions"]},
                         {"binary_nul", "non_utf8", "excluded_path", "unsupported_extension", "symlink", "submodule"})
        self.assertEqual(self.requests[:4], ["", "", "git/commits/" + SHA, "git/trees/" + metadata["tree_sha"]])
        self.assertEqual(self.requests.count("git/blobs/" + oid(b"blob", b"x\n")), 1)
        self.assertEqual(self.requests[-1], "")

    def test_identity_before_and_after_download(self):
        for invalid in ("main", "abc123", "z"*40):
            with self.assertRaises(KnowledgeError):
                acquire(self.client, 72, invalid)
        self.assertFalse(self.requests)
        with self.assertRaisesRegex(KnowledgeError, "identity"):
            acquire(self.client, 99, SHA)
        self.objects[""] = [self.objects[""], dict(id=99, full_name="fictional/sample")]
        with self.assertRaisesRegex(KnowledgeError, "identity"):
            acquire(self.client, 72, SHA)

    def test_mismatched_commit_and_tree(self):
        key = "git/commits/" + SHA
        self.objects[key]["sha"] = "b"*40
        with self.assertRaises(KnowledgeError):
            acquire(self.client, 72, SHA)
        self.objects[key]["sha"] = SHA
        self.tree["sha"] = "d"*40
        with self.assertRaises(KnowledgeError):
            acquire(self.client, 72, SHA)

    def test_partial_missing_duplicate_and_invalid_entries(self):
        nodes = self.tree["tree"]
        for replacement in (nodes[:-1], nodes[1:], nodes + [nodes[0]], [dict(nodes[0], path="../a")],
                            [dict(nodes[0], mode="123456")], nodes*1000, None):
            self.tree["tree"] = replacement
            with self.assertRaises(KnowledgeError):
                acquire(self.client, 72, SHA)
        self.tree.update(tree=nodes, truncated=True)
        with self.assertRaises(KnowledgeError):
            acquire(self.client, 72, SHA)
        del self.tree["truncated"]
        with self.assertRaises(KnowledgeError):
            acquire(self.client, 72, SHA)
        self.assertFalse(any(key.startswith("git/blobs/") for key in self.requests))

    def test_resource_limits(self):
        for files in ({"a.py": b"a"*60001}, {f"{i}.cs": b"a" for i in range(30)},
                      {f"{i}.js": b"z"*60000 for i in range(9)}, {"a.py": b"\n"*8192}):
            self.objects = github_fixture(files)
            with self.assertRaises(KnowledgeError):
                acquire(self.client, 72, SHA)
        self.objects[""] = httpx.Response(200, content=b"x"*262145)
        with self.assertRaises(ProviderFailure):
            acquire(self.client, 72, SHA)

    def test_failed_blob_or_malformed_response(self):
        blob = "git/blobs/" + self.tree["tree"][0]["sha"]
        original = self.objects[blob]
        for response in (dict(original, content="!"), dict(original, size=100), dict(original, sha=SHA),
                         dict(original, content=base64.b64encode(b"print(2)\r\n").decode()),
                         dict(original, truncated=True), {}, httpx.Response(206, json=original),
                         httpx.Response(200, headers={"Link": '<example>; rel="next"'}, json=original),
                         httpx.Response(200, content=b"invalid")):
            self.objects[blob] = response
            with self.assertRaises(KnowledgeError):
                acquire(self.client, 72, SHA)
        self.objects[blob] = httpx.Response(404, text="private body")
        with self.assertRaises(ProviderFailure) as failure:
            acquire(self.client, 72, SHA)
        self.assertNotIn("private", str(failure.exception))


class IncrementalTests(unittest.TestCase):
    def test_comparison(self):
        before = {"same": "x", "modified": "x\r\n", "old": "y", "gone": "other"}
        after = {"same": "x", "modified": "x\n", "new": "y", "add": "z"}
        self.assertEqual(compare(before, after), dict(unchanged=["same"], modified=["modified"],
                         added=["add", "new"], deleted=["gone", "old"],
                         equivalent_locations=[dict(previous="old", current="new")]))

    def test_manifest_and_chunk_limits(self):
        for key, value in (("path", "../x"), ("path", "\ud800"), ("content", "bad\0input"),
                           ("content", "x"*131073), ("content", None)):
            data = snapshot()
            data["files"][0][key] = value
            with self.assertRaises(KnowledgeError):
                manifest(data)
        with self.assertRaisesRegex(KnowledgeError, "chunk limit"):
            _plan_target({"x": "word\n"*2049}, Inventory({}), {"unchanged": []}, Fake(), Budget(3, 3, 0))

    def test_compatibility_and_vector_checks(self):
        identity = Fake.identity
        self.assertNotEqual(Budget().strategy(identity.tokenizer), Budget().strategy("different"))
        self.assertNotEqual(Budget().strategy(identity.tokenizer), Budget(target=10, overlap=2).strategy(identity.tokenizer))
        self.assertEqual(_stored_vector("[0.6,0.8]", 2), [.6, .8])
        for value in ("[0,0]", "[1]", "[1,1]", "[NaN,0]", "[Infinity,1]"):
            with self.assertRaises(KnowledgeError):
                _stored_vector(value, 2)
        for value in ("main", SHA.upper(), False):
            with self.assertRaises(KnowledgeError):
                _check_baseline(value, SHA)

    def test_cli_refuses_ambiguous_inputs(self):
        for args in ([], ["--github"], ["--manifest", "a", "--github"],
                     ["--manifest", "a", "--sha", SHA], ["--github", "--repo-id", "1"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                main(args)
            self.assertEqual(error.exception.code, 2)
