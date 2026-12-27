#!/usr/bin/env python3
"""Generic bounded retry for reporting-script network calls.

One wrapper for every transient-failure-prone call in the reporting
scripts (Grafana metrics push, Loki query/push, GitHub API reads),
replacing per-script ad-hoc retry loops.

Contract:
- The caller asserts the operation is safe to repeat (idempotent:
  a GET, or a POST whose body carries fixed timestamps so a repeat
  overwrites/dedupes instead of duplicating). The wrapper cannot
  know this; never wrap a non-idempotent call.
- The wrapper never swallows the final failure: it re-raises the
  last exception so existing fail-open handlers keep working.
- Only transient failures retry: HTTP 408/425/429 and 500/502/
  503/504, plus connection-level errors. Other 4xx (auth, bad
  request, not found) fail immediately -- retrying cannot fix them.
- A server-provided Retry-After (seconds or HTTP-date) overrides
  the computed backoff, still bounded by the policy deadline.
- Labels are for logs only and must never contain credentials.
"""

import email.utils
import http.client
import random
import sys
import time
import urllib.error
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps

RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})

RETRYABLE_EXCEPTIONS = (
    urllib.error.URLError,       # DNS/connect/TLS/timeout (not HTTPError)
    TimeoutError,
    ConnectionError,             # reset/aborted/refused mid-flight
    BrokenPipeError,
    http.client.IncompleteRead,  # truncated response body
)


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 4            # total tries, including the first
    base_delay: float = 5.0      # seconds before the first retry
    multiplier: float = 2.0      # 5s, 10s, 20s, ... before jitter
    max_delay: float = 60.0      # cap on any single sleep
    jitter: float = 0.5          # sleep *= uniform(1-jitter, 1+jitter)
    deadline: float = 120.0      # max seconds from first try to last sleep end
    retryable_statuses: frozenset = field(default=RETRYABLE_STATUSES)


DEFAULT_POLICY = RetryPolicy()
# For calls inside a hot loop (e.g. the container sampler), where the
# next sample supersedes a dropped one: at most one quick retry.
LOOP_POLICY = RetryPolicy(attempts=2, base_delay=1.0, max_delay=2.0,
                          deadline=10.0)


def _status_of(exc):
    """HTTP status carried by an exception, or None."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code
    return getattr(exc, "code", None) or getattr(exc, "status", None)


def is_retryable(exc, policy=DEFAULT_POLICY):
    # HTTPError is a URLError subclass: classify by status first.
    status = _status_of(exc)
    if status is not None:
        return status in policy.retryable_statuses
    return isinstance(exc, RETRYABLE_EXCEPTIONS)


def retry_after_seconds(exc, now=None):
    """Retry-After header as seconds, or None if absent/unparseable."""
    headers = getattr(exc, "headers", None) or getattr(exc, "hdrs", None)
    if not headers:
        return None
    value = headers.get("Retry-After")
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


def call_with_retry(fn, *, policy=DEFAULT_POLICY, label="call",
                    retryable=None, sleep=None, clock=None, rng=None):
    """Call fn() until it succeeds, fails non-transiently, or the
    policy budget runs out. Re-raises the last exception.

    sleep/clock/rng default to the real ones, resolved at call time
    so tests can monkeypatch them."""
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    rng = rng or random.uniform
    retryable = retryable or (lambda exc: is_retryable(exc, policy))
    started = clock()
    for attempt in range(1, policy.attempts + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt >= policy.attempts or not retryable(exc):
                raise
            delay = retry_after_seconds(exc)
            if delay is None:
                delay = min(policy.max_delay,
                            policy.base_delay
                            * policy.multiplier ** (attempt - 1))
                if policy.jitter:
                    delay *= rng(1 - policy.jitter, 1 + policy.jitter)
            # Retry-After is not capped by max_delay: if the server
            # asks us to wait past the deadline, give up now instead
            # of returning early and earning another 429.
            if clock() - started + delay > policy.deadline:
                raise  # sleeping would exceed the budget; fail now
            print(f"retry: {label} attempt {attempt} failed ({exc}); "
                  f"retrying in {delay:.1f}s", file=sys.stderr)
            sleep(delay)


def with_retry(policy=DEFAULT_POLICY, label=None):
    """Decorator form of call_with_retry for whole functions."""
    def decorate(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            return call_with_retry(lambda: fn(*args, **kwargs),
                                   policy=policy,
                                   label=label or fn.__name__)
        return wrapper
    return decorate
