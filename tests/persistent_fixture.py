"""Synthetic REST responses. Read only IDs captured in the actual outgoing Gemini request."""
import json

import httpx

from preparation_fixture import Remote

URL = "/api/reviews/persistent"
AI = dict(GEMINI_MODEL="fixture-model", GEMINI_API_KEY="synthetic-ai-secret",
          REVIEWIQ_PERSISTENT_BUDGET="131072", REVIEWIQ_PERSISTENT_OUTPUT_TOKENS="8192")


def answers(data):
    refs = {(r["path"], r["side"]):r["ref_id"] for r in data["evidence"] if r["role"] == "changed"}
    added = refs["gate.py", "head"]
    removed = next(r["ref_id"] for r in data["evidence"] if "return can_retry" in r["quote"])
    return [dict(criterion=1, status="met", reason="Zero and negative quantities are excluded.",
                 evidence=[refs["limits.py", "head"]]),
            dict(criterion=2, status="gap", reason="Retry now rejects every order.",
                 evidence=[removed, added], finding=dict(title="Retry policy bypassed", severity="High",
                 anchor=added, suggestion="Restore the policy check before declining a retry.")),
            dict(criterion=3, status="unknown", reason="Insufficient evidence for PDF charts.", evidence=[])]


def envelope(text, finish="STOP"):
    return httpx.Response(200, json=dict(candidates=[dict(content=dict(parts=[dict(text=text)]),
                           finishReason=finish)], private="private-provider-data"))


class GenerationRemote(Remote):
    def __init__(self):
        super().__init__()
        self.payloads = []
        self.request_sizes = []
        self.data = []
        self.answer = answers

    def respond(self, request):
        if request.url.host != "generativelanguage.googleapis.com":
            return super().respond(request)
        assert request.method == "POST"
        assert request.url.path.endswith("/fixture-model:generateContent")
        assert request.headers["x-goog-api-key"] == AI["GEMINI_API_KEY"]
        body = json.loads(request.content)
        self.payloads.append(body)
        self.request_sizes.append(len(request.content))
        prompt = body["contents"][0]["parts"][0]["text"]
        self.data.append(json.loads(prompt.split("\nDATA\n", 1)[1]))
        response = self.answer(self.data[-1])
        if isinstance(response, httpx.Response):
            return response
        return envelope(json.dumps(response))
