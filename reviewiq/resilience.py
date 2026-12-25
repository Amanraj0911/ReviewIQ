"""Bounded retry handling at the provider HTTP boundary."""
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import logging
import os
import random
import time

import httpx


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    max_delay: float = 8
    timeout: float = 45

    def __post_init__(self):
        if not (1 <= self.attempts <= 6 and 0 <= self.max_delay <= 60 and 0 < self.timeout <= 300):
            raise ValueError("Invalid retry configuration. Check attempts, maximum delay and timeout.")

    @classmethod
    def configured(cls):
        try:
            return cls(int(os.getenv("REVIEWIQ_MAX_ATTEMPTS","3")),
                       float(os.getenv("REVIEWIQ_MAX_DELAY","8")),
                       float(os.getenv("REVIEWIQ_TIMEOUT","45")))
        except ValueError:
            raise ValueError("Invalid retry configuration. Check attempts, maximum delay and timeout.") from None


MESSAGES = {
    "authentication":"Check the configured credentials.",
    "permission":"Check permissions for this resource.",
    "invalid_request":"Check request parameters, configured model, JSON Schema support and request limits.",
    "quota":"Check billing and quota limits before trying again.",
    "rate_limit":"Wait for the provider rate limit to reset.",
    "upstream":"The provider reported a temporary server failure. Try again later.",
    "network":"Check provider connectivity.",
    "timeout":"The provider request timed out.",
    "delivery_unknown":"Delivery is uncertain. Check usage before starting another generation.",
    "authorization_budget":"The authorized attempt budget is spent.",
    "http_error":"Check the requested resource and provider configuration.",
    "response_limit":"Provider response exceeded the configured byte limit.",
}


class ProviderFailure(Exception):
    def __init__(self, diagnostic):
        self.diagnostic = diagnostic
        status = diagnostic["status"]
        label = f" (HTTP {status})" if status is not None else ""
        super().__init__(f'{diagnostic["provider"]}{label}. {MESSAGES[diagnostic["category"]]}')


def exhausted_quota(response):
    # Inspect only machine-readable reasons and quota identifiers. Never retain the body.
    if len(response.content) > 65536:
        return False
    try:
        error = response.json()["error"]
        for detail in [error,*error.get("details",[])]:
            if detail.get("reason") in {"BILLING_DISABLED","insufficient_quota","dailyLimitExceeded"}:
                return True
            for violation in detail.get("violations",[]):
                quota = str(violation.get("quotaId","")).lower()
                if "perday" in quota or str(violation.get("quotaValue")) == "0":
                    return True
    except (ValueError,KeyError,TypeError,AttributeError):
        pass
    return False


def classify(provider,response):
    status = response.status_code
    if status in (403,429) and exhausted_quota(response):
        return "quota",False
    if status == 429 or (provider == "GitHub" and status == 403 and
                          (response.headers.get("x-ratelimit-remaining")=="0" or "retry-after" in response.headers)):
        return "rate_limit",True
    if status in (500,502,503,504):
        return "upstream",True
    return {401:"authentication",403:"permission",400:"invalid_request",422:"invalid_request",
            501:"invalid_request"}.get(status,"http_error"),False


def minimum_delay(response, wall_time):
    if response is None:
        return 0
    value = response.headers.get("Retry-After")
    try:
        if value is not None:
            if value.isascii() and value.isdigit():
                return float(value)
            return max(0,parsedate_to_datetime(value).timestamp()-wall_time())
        if response.headers.get("x-ratelimit-remaining") == "0":
            return max(0,float(response.headers["x-ratelimit-reset"])-wall_time())
    except (ValueError,TypeError,KeyError,OverflowError):
        pass
    return 0


def request(client, provider, method, url, *, policy=None, budget=None, metadata=None, on_failure=None, max_bytes=None,
            clock=time.monotonic, sleep=time.sleep, jitter=random.random, wall_time=time.time, **kwargs):
    policy = policy or RetryPolicy.configured()
    start = clock()
    attempts = 0
    events = []

    def diagnostic(category,status,retryable,stop):
        record = dict(provider=provider,status=status,category=category,attempts=attempts,
                    retryable=retryable,retry_exhausted=bool(retryable and stop),
                    stop=stop,elapsed_ms=round(1000*(clock()-start)),events=list(events))
        logging.getLogger(__name__).info("provider_request %s",record)
        return record

    while True:
        remaining = policy.timeout - (clock()-start)
        if remaining <= 0:
            raise ProviderFailure(diagnostic("timeout",None,True,"deadline"))
        if budget is not None and not budget():
            if events:
                last = events[-1]
                raise ProviderFailure(diagnostic(last["category"],last["status"],True,"budget"))
            raise ProviderFailure(diagnostic("authorization_budget",None,True,"budget"))
        attempts += 1
        response = None
        try:
            # Check the deadline during streamed reads as well as between attempts.
            with client.stream(method,url,timeout=remaining,**kwargs) as upstream:
                if upstream.is_success:
                    body = bytearray()
                    for chunk in upstream.iter_bytes():
                        if clock()-start >= policy.timeout:
                            raise ProviderFailure(diagnostic("timeout",upstream.status_code,False,"deadline"))
                        if max_bytes is not None and len(body) + len(chunk) > max_bytes:
                            raise ProviderFailure(diagnostic("response_limit",upstream.status_code,False,"limit"))
                        body.extend(chunk)
                    headers = {k:v for k,v in upstream.headers.items() if k in ("link", "content-range")}
                    response = httpx.Response(upstream.status_code, content=bytes(body), headers=headers,
                                              request=upstream.request)
                else:
                    # Status and headers suffice except for allowlisted quota signals.
                    body = bytearray()
                    if upstream.status_code in (403,429):
                        for chunk in upstream.iter_bytes():
                            if clock()-start >= policy.timeout or len(body)+len(chunk)>65536:
                                body.clear()
                                break
                            body.extend(chunk)
                    headers = {k:v for k,v in upstream.headers.items()
                               if k in ("retry-after","x-ratelimit-reset","x-ratelimit-remaining")}
                    response = httpx.Response(upstream.status_code,content=bytes(body),headers=headers,
                                              request=upstream.request)
        except httpx.TransportError as exc:
            transient = isinstance(exc,(httpx.NetworkError,httpx.TimeoutException,httpx.RemoteProtocolError))
            safe = method=="GET" or isinstance(exc,(httpx.ConnectError,httpx.ConnectTimeout,httpx.PoolTimeout))
            retryable = transient and safe
            category = "timeout" if isinstance(exc,httpx.TimeoutException) else "network"
            if transient and not safe:
                category = "delivery_unknown"
        else:
            if response.is_success:
                if clock()-start >= policy.timeout:
                    raise ProviderFailure(diagnostic("timeout",response.status_code,False,"deadline"))
                record = diagnostic("success",response.status_code,False,None)
                if metadata is not None:
                    metadata["request"] = record
                return response
            category,retryable = classify(provider,response)
        status = response.status_code if response is not None else None
        event = dict(attempt=attempts,status=status,category=category,retryable=retryable,
                     elapsed_ms=round(1000*(clock()-start)))
        events.append(event)
        if on_failure is not None:
            on_failure(event)
        stop = None
        if not retryable:
            stop = "terminal"
        elif attempts >= policy.attempts:
            stop = "attempt_limit"
        else:
            floor = minimum_delay(response,wall_time)
            delay = max(floor,min(policy.max_delay,0.5*2**(attempts-1)*(1+jitter())))
            if delay > policy.max_delay:
                stop = "retry_after_limit"
            elif clock()-start+delay >= policy.timeout:
                stop = "deadline"
        if stop:
            raise ProviderFailure(diagnostic(category,status,retryable,stop))
        sleep(delay)
