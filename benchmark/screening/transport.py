"""Single HTTP handoff. Never look up credentials here or persist HTTP headers or errors."""
import json
import re
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from benchmark.controlled import evaluation
from reviewiq import connectors, resilience
from reviewiq.embed_snapshot import unique_fields
from .spec import MODEL, URL, check


class Gate(httpx.BaseTransport):
    """The only handoff to httpx. A fresh client and transport serve exactly one POST."""
    def __init__(self, journal, index, key, transport):
        self.journal, self.index = journal, index
        self._key, self._transport = key, transport
        self.started = None
        self.status = None
        self.timed_out = False

    def handle_request(self, request):
        check(self.started is None and request.method == "POST" and str(request.url) == URL)
        # Recreate a minimal header set. No cookies, proxy credentials or caller-controlled headers.
        outbound = httpx.Request("POST", URL, content=request.content, extensions=request.extensions,
                                 headers={"Content-Type": "application/json", "x-goog-api-key": self._key,
                                          "Accept-Encoding": "identity", "Connection": "close"})
        self.journal.dispatch(self.index, outbound.content)
        self.started = perf_counter_ns()
        try:
            response = self._transport.handle_request(outbound)
        except httpx.TimeoutException:
            self.timed_out = True
            raise
        self.status = response.status_code
        return response

    def close(self):
        self._transport.close()


def _extract(response, build, metadata, key):
    # Validate the envelope with the real connector, in isolation from config and HTTP.
    # Never pass the actual key to the parser or allow its configured() calls to see the environment.
    raw = response.json(object_pairs_hook=unique_fields)
    check(key not in json.dumps(raw, ensure_ascii=False))
    version = raw.get("modelVersion")
    if isinstance(version, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", version):
        metadata["returned_model"] = version
    if version is not None and version != MODEL:
        metadata["mismatch"] = True
    settings = {"GEMINI_MODEL": MODEL, "GEMINI_API_KEY": "offline-parser"}
    gen = build.generation
    with (patch.object(connectors, "os", SimpleNamespace(getenv=settings.get, environ=settings)),
          patch.object(connectors, "request", return_value=response)):
        text = connectors.generate(None, gen.prompt, schema=gen.schema, max_output_tokens=gen.size["output_tokens"],
                                   metadata=metadata, strict_response=True)
    check(not metadata.get("mismatch") and key not in text)
    return text


def usage(metadata, prices):
    """Total already includes thinking. Preserve components separately and never add them to total."""
    counts = metadata.get("token_usage", {})
    prompt = counts.get("promptTokenCount")
    candidates = counts.get("candidatesTokenCount")
    total = counts.get("totalTokenCount")
    output = None
    if prompt is not None and total is not None and total >= prompt:
        output = total - prompt
    elif total is None and candidates is not None and not counts.get("thoughtsTokenCount"):
        output = candidates
    estimate = prices.cost(prompt, output) if prompt is not None and output is not None else None
    return dict(input_tokens=prompt, output_tokens=output, candidate_tokens=candidates,
                thinking_tokens=counts.get("thoughtsTokenCount"), total_tokens=total,
                estimated_usd=str(estimate) if estimate is not None else None, billed_usd=None)


def send(journal, index, key, transport):
    exp = journal.exp
    item = exp.design["requests"][index]
    gate = Gate(journal, index, key, transport)
    metadata = {}
    text = None
    failure = None
    try:
        with httpx.Client(transport=gate, follow_redirects=False, trust_env=False) as client:
            response = resilience.request(
                client, "Gemini", "POST", URL, content=exp.bodies[index], max_bytes=1048576,
                policy=resilience.RetryPolicy(attempts=1, max_delay=0, timeout=exp.limits.timeout_seconds))
    except resilience.ProviderFailure as error:
        failure = error.diagnostic["category"]
        if gate.status is not None and not 200 <= gate.status < 300:
            state = "http_error"
        elif failure == "timeout" or gate.timed_out:
            state = "timeout"
        else:
            state = "provider_failure"
    except httpx.HTTPError:
        failure, state = "delivery_unknown", "provider_failure"
    else:
        state = "received"
    # A pre-handoff failure leaves the reservation intact. It is never a successful send.
    check(gate.started is not None)
    elapsed = round((perf_counter_ns()-gate.started)/1e6, 3)
    build = exp.build(item)
    if state == "received":
        try:
            text = _extract(response, build, metadata, key)
        except (AttributeError, TypeError, ValueError, IndexError, KeyError, RecursionError,
                connectors.GeminiRequestError):
            failure = "model_mismatch" if metadata.get("mismatch") else "invalid_envelope"
            state = "invalid"

    measured = usage(metadata, exp.limits.prices)
    record = dict(case=item["case"], request_sha256=item["request_sha256"], latency_ms=elapsed,
                  input_tokens=measured["input_tokens"], output_tokens=measured["output_tokens"])
    if state in ("received", "invalid"):
        # A rejected envelope has no candidate text. Empty input exercises the existing invalid-response path.
        record.update(outcome="received", text=text if text is not None else "", http_status=gate.status)
        obs, audit = evaluation.validate(build, evaluation.Response(**record))
        if obs.generation == "generation_failure":
            failure, state = failure or "malformed_generation", "invalid"
        elif not evaluation._completed((None, obs, audit)):
            failure, state = "incomplete_assessment", "rejected"
    else:
        record.update(outcome=state)
        if gate.status is not None and not 200 <= gate.status < 300:
            record["http_status"] = gate.status
    telemetry = dict(**measured, http_status=gate.status, latency_ms=elapsed, failure=failure,
                     dispatch_monotonic_ns=gate.started,
                     requested_model=MODEL, returned_model=metadata.get("returned_model"),
                     finish_reason=metadata.get("finish_reason"))
    result = dict(response=record, telemetry=telemetry)
    check(key not in json.dumps(result, ensure_ascii=False))
    journal.finish(index, state, result)
    return state
