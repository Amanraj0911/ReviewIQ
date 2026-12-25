"""Isolated execution and recovery. No resume, discovery, fallback, or repair."""
import json
from hashlib import sha256
import logging
import os
import re
from time import sleep
from uuid import uuid4

import httpx

from benchmark.controlled import evaluation
from . import journal, transport
from .spec import Approval, Experiment, LIVE, Limits, OUT, ROOT, check


def _gemini_key():
    # Only entered after the approval checks and exclusive claim. Never load the entire
    # dotenv configuration into the process or interpolate references to other variables.
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        with (ROOT/".env").open(encoding="utf-8-sig") as source:
            for line in source:
                match = re.fullmatch(r"""\s*(?:export\s+)?GEMINI_API_KEY\s*=\s*(['"]?)([\w.-]+)\1\s*(?:#.*)?""",
                                     line.rstrip())
                if match:
                    check(not key)
                    key = match[2]
    check(key and re.fullmatch(r"[a-zA-Z0-9._-]{12,256}", key))
    return key


def _network_transport():
    return httpx.HTTPTransport(retries=0, trust_env=False, http2=False,
                               limits=httpx.Limits(max_keepalive_connections=0))


def _drive(log, key, mock_transport=None):
    scripted = log.source == "scripted"
    check((scripted and type(mock_transport) is httpx.MockTransport) or
          (not scripted and mock_transport is None and log.directory == LIVE))
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        for index in range(len(log.exp.bodies)):
            # Pace outside both the reservation and the HTTP deadline. Each later
            # wait begins only after the previous response was safely committed.
            if not scripted:
                sleep(65 if index == 0 else 6)
            log.reserve(index)
            channel = mock_transport if scripted else _network_transport()
            state = transport.send(log, index, key, channel)
            if state != "received":
                break
    finally:
        logging.disable(previous)


def execute(approval=Approval(), limits=Limits()):
    """Only the dedicated execute command can start this one fixed experiment."""
    experiment = Experiment(limits)
    log = journal.Journal(LIVE, experiment, approval, "recorded")
    _drive(log, _gemini_key())
    return inspect(experiment, LIVE, "recorded")


def mock(experiment, directory, handler, approval=Approval(), key="mock-only-synthetic-key"):
    check(not directory.resolve().is_relative_to(LIVE.resolve()))
    log = journal.Journal(directory, experiment, approval, "scripted")
    _drive(log, key, httpx.MockTransport(handler))
    return inspect(experiment, directory, "scripted")


def demonstration(exp):
    answers = evaluation.mock(exp.builds, exp.manifest, plan="minimum")["responses"]
    folder = OUT/"mock"/("run-" + uuid4().hex)

    def handler(request):
        answer = answers[sha256(request.content).hexdigest()]
        return httpx.Response(200, json={"candidates": [
            {"finishReason": "STOP", "content": {"parts": [{"text": answer["text"]}]}}]})

    return folder, mock(exp, folder, handler, Approval(exp.pin, 12))


def inspect(exp, directory=LIVE, source="recorded"):
    """Reconstruct only from immutable local entries. Never consult the credential source."""
    check((source == "recorded") == (directory.resolve() == LIVE.resolve()))
    rows = journal.read(directory, exp, source)
    bundle = dict(**evaluation._binding(exp.design, source), responses={})
    details = []
    for index, sha, key, reserved, state, encoded in rows:
        item = exp.design["requests"][index]
        if encoded is not None:
            result = json.loads(encoded)
            response, telemetry = result["response"], result["telemetry"]
        else:
            response = dict(case=key, request_sha256=sha,
                            outcome="interrupt_before" if state == "reserved" else "interrupt_after")
            telemetry = {}
        bundle["responses"][sha] = response
        details.append(dict(**item, position=index+1, attempt=0 if state == "reserved" else 1,
                            state=state, reserved_usd=reserved, telemetry=telemetry))

    scores = evaluation.rescore(exp.inventory, exp.builds, exp.manifest, bundle, exp.limits.prices, plan="minimum")
    sent = sum(row["attempt"] for row in details)
    return dict(experiment=exp.terms(), approval_sha256=exp.pin, source=source,
                authorized_external_attempts=12 if source == "recorded" else 0,
                external_attempts=sent if source == "recorded" else 0,
                mock_attempts=sent if source == "scripted" else 0,
                completed=sum(r["state"] == "received" for r in details),
                pending=12-len(rows), remaining_dispatch_permission=0,
                reserved_usd=str(sum(exp.reservation(i) for i in range(len(rows)))),
                requests=details, observations=bundle, scores=scores)
