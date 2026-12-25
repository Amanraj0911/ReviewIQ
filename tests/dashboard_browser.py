"""Run the optional Node Playwright suite against an isolated loopback FastAPI app."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from shutil import which
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test_persistent_review import PersistentTests, app
from persistent_fixture import answers
from preparation_fixture import CRITERIA
from reviewiq.postgres import DatabaseUnavailable
from make_demo import build


@contextmanager
def isolated():
    case = PersistentTests()
    try:
        case.setUp()
        # Force Classic and Persistent HTTP through the same synthetic transport.
        client = httpx.Client

        def factory(**kwargs):
            return client(transport=httpx.MockTransport(case.remote.respond), **kwargs)

        case.service.client_factory = factory
        with patch("reviewiq.app.httpx.Client", side_effect=factory):
            yield case
    finally:
        if not case.doCleanups():
            raise AssertionError("Dashboard fixture cleanup failed")


def variants():
    """Get unusual states from the real validators without seeding browser history."""
    with isolated() as case:
        with patch.dict(case.remote.ticket["fields"], description="Acceptance criteria:\n" + CRITERIA[0]):
            case.remote.answer = lambda data: answers(data)[:1]
            complete = case.post()
        case.remote.answer = lambda data: [answers(data)[0], dict(answers(data)[1], evidence=["Einvalid"])]
        partial = case.post()
        case.remote.answer = answers
        with patch.dict(case.sources["head"], {"unlisted.py":"extra"}):
            incomplete = case.post()
        with patch.dict(os.environ, REVIEWIQ_PERSISTENT_BUDGET="9000"):
            limited = case.post()

        def cite_policy(data):
            result = answers(data)
            item = result[1]
            item["evidence"].append(next(row["ref_id"] for row in data["evidence"]
                if row["path"] == "policy.py" and row["side"] == "head" and row["line"] == 2))
            item["finding"]["anchor"] = item["evidence"][0]
            return result

        case.remote.answer = cite_policy
        summary = case.post()
        case.remote.answer = answers
        with patch.dict(case.remote.changes[1], status="renamed", previous_filename="retry.py"):
            before = case.sources["base"].copy()
            before["retry.py"] = before.pop("gate.py")
            with patch.dict(case.sources, base=before):
                rename = case.post()
        case.search.side_effect = DatabaseUnavailable("synthetic")
        degraded = case.post()
        case.sources["head"].pop("gate.py")
        case.sources["base"].pop("limits.py")
        case.remote.changes[0].update(status="added", additions=2, deletions=0,
            patch="@@ -0,0 +1,2 @@\n+def valid_quantity(quantity):\n+    return quantity > 0")
        case.remote.changes[1].update(status="removed", additions=0, deletions=2,
            patch="@@ -1,2 +0,0 @@\n-def retry(status):\n-    return can_retry(status)")
        case.remote.answer = lambda data: []
        files = case.post()
        return dict(complete=complete, partial=partial, incomplete=incomplete, limited=limited,
                    rename=rename, degraded=degraded, summary=summary, files=files)


@contextmanager
def serve():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started:
                if not worker.is_alive() or monotonic() > deadline:
                    raise RuntimeError("Loopback server failed to start")
                sleep(.02)
            yield "http://127.0.0.1:" + str(listener.getsockname()[1])
        finally:
            server.should_exit = True
            worker.join(timeout=10)


def browser_suite():
    env = os.environ.copy()
    node = which("node")
    if not node:
        raise RuntimeError("Node is required for this Playwright suite")
    fixtures = variants()
    with TemporaryDirectory() as directory, isolated() as case:
        demo = Path(directory) / "ReviewIQ-Demo.html"
        build(demo)
        historical = case.post(strategy="hybrid", top_k=2)
        with serve() as origin:
            subprocess.run([node, "tests/dashboard.browser.cjs", origin, demo.as_uri()],
                           cwd=ROOT, env=env, check=True, timeout=180,
                           input=json.dumps(dict(fixtures, historical=historical)).encode())
        case.assertEqual(case.client.get("/api/reviews/" + historical["id"]).json(), historical)
        # Only seed, new review and confirmed Review Latest reach mock Gemini.
        case.assertEqual(len(case.remote.payloads), 3)


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        with isolated() as case:
            case.post(strategy="hybrid", top_k=2)
            with serve() as origin:
                print("Synthetic GitHub PR 7 and saved Hybrid review at", origin, flush=True)
                input("Press Enter to stop and discard the temporary history. ")
    else:
        browser_suite()
