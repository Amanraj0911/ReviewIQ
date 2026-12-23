"""Deterministic transport tests without provider traffic or real sleeps."""
import json
import unittest
from unittest.mock import patch

import httpx

from reviewiq.resilience import ProviderFailure, RetryPolicy, request


class TransportTests(unittest.TestCase):
    def call(self, sequence, *, method="POST", provider="Gemini", policy=None, allowed=10):
        self.sent,self.sleeps,self.metadata = 0,[],{}
        now = 0.0
        def sleep(seconds):
            nonlocal now
            self.sleeps.append(seconds)
            now += seconds
        def handler(req):
            reply = sequence[self.sent]
            self.sent += 1
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply,int):
                return httpx.Response(reply,text="sensitive upstream detail")
            return reply
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            return request(client,provider,method,"https://example.invalid/private",metadata=self.metadata,
                           headers={"Authorization":"sensitive credential"},policy=policy or RetryPolicy(),
                           budget=lambda:self.sent<allowed,clock=lambda:now,sleep=sleep,jitter=lambda:0,
                           wall_time=lambda:0)

    def test_success_and_transient_statuses(self):
        self.assertEqual(self.call([200]).status_code,200)
        self.assertEqual(self.sleeps,[])
        for status in (500,502,503,504):
            self.assertEqual(self.call([status,200]).status_code,200)
            self.assertEqual(self.sleeps,[0.5])
            record = self.metadata["request"]
            self.assertEqual((record["attempts"],record["elapsed_ms"]),(2,500))
            self.assertEqual(record["events"][0]["status"],status)

    def test_retry_after_and_quota(self):
        for value in ("3","Thu, 01 Jan 1970 00:00:03 GMT"):
            self.call([httpx.Response(429,headers={"retry-after":value}),200])
            self.assertEqual(self.sleeps,[3])
        errors = [
            (httpx.Response(429,headers={"retry-after":"60"}),"rate_limit","retry_after_limit"),
            (httpx.Response(429,json={"error":{"details":[{"violations":[{"quotaId":"RequestsPerDay"}]}]}}),
             "quota","terminal"),
            (httpx.Response(429,json={"error":{"reason":"BILLING_DISABLED"}}),"quota","terminal")]
        for reply,category,stop in errors:
            with self.assertRaises(ProviderFailure) as cm:
                self.call([reply])
            self.assertEqual((cm.exception.diagnostic["category"],cm.exception.diagnostic["stop"]),(category,stop))
            self.assertEqual(self.sent,1)

    def test_permanent_failures_are_sanitized(self):
        for status in (400,401,403,404,422):
            with self.assertLogs("reviewiq.resilience",level="INFO") as captured:
                with self.assertRaises(ProviderFailure) as cm:
                    self.call([status])
            details = cm.exception.diagnostic
            self.assertEqual((details["status"],details["attempts"],details["retryable"]),(status,1,False))
            text = str(cm.exception)+json.dumps(details)+str(captured.output)
            for secret in ("sensitive","Authorization","private","example.invalid"):
                self.assertNotIn(secret,text)

    def test_deadline_attempts_and_budget(self):
        for statuses,policy,allowed,stop,sleeps in [
            ([503]*3,RetryPolicy(),8,"attempt_limit",[.5,1.0]),
            ([503],RetryPolicy(timeout=.4),8,"deadline",[]),
            ([503],RetryPolicy(),1,"budget",[.5]),
            ([],RetryPolicy(),0,"budget",[])]:
            with self.assertRaises(ProviderFailure) as cm:
                self.call(statuses,policy=policy,allowed=allowed)
            diag=cm.exception.diagnostic
            self.assertEqual((diag["stop"],diag["attempts"],diag["retry_exhausted"]),(stop,len(statuses),True))
            self.assertEqual(self.sleeps,sleeps)

    def test_timeouts_and_ambiguous_generation(self):
        for provider in ("GitHub","Jira"):
            self.call([httpx.ReadTimeout("private"),200],provider=provider,method="GET")
            self.assertEqual(self.sent,2)
        self.call([httpx.ConnectTimeout("private"),200])
        with self.assertRaises(ProviderFailure) as cm:
            self.call([httpx.ReadTimeout("private")])
        self.assertEqual(cm.exception.diagnostic["category"],"delivery_unknown")
        self.assertIsNone(cm.exception.diagnostic["status"])
        self.assertEqual(self.sent,1)

    def test_github_reset_and_per_minute_limits(self):
        self.call([httpx.Response(403,headers={"x-ratelimit-remaining":"0","x-ratelimit-reset":"4"}),200],
                  provider="GitHub",method="GET")
        self.assertEqual(self.sleeps,[4])
        response=httpx.Response(429,json={"error":{"reason":"QUOTA_EXCEEDED",
                    "details":[{"violations":[{"quotaId":"RequestsPerMinute"}]}]}})
        self.call([response,200])
        self.assertEqual(self.sent,2)

    def test_invalid_configuration_stops_before_transport(self):
        for name,value in (("REVIEWIQ_MAX_ATTEMPTS","7"),("REVIEWIQ_MAX_DELAY","nan"),("REVIEWIQ_TIMEOUT","0")):
            with patch.dict("os.environ",{name:value}),self.assertRaisesRegex(ValueError,"retry configuration"):
                RetryPolicy.configured()
