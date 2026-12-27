"""common.retrying: classification, backoff, Retry-After, deadline."""

import email.message
import urllib.error

import pytest

from common.retrying import RetryPolicy, call_with_retry, with_retry


def http_err(code, retry_after=None):
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        "https://example.invalid", code, "error", headers, None)


def flaky(failures, result="ok"):
    """Callable raising each failure in turn, then returning result."""
    state = {"calls": 0}

    def fn():
        state["calls"] += 1
        if failures:
            raise failures.pop(0)
        return result

    fn.state = state
    return fn


def run(fn, **kwargs):
    sleeps = []
    kwargs.setdefault("sleep", sleeps.append)
    kwargs.setdefault("rng", lambda a, b: 1.0)  # jitter factor 1.0
    return call_with_retry(fn, **kwargs), sleeps


def test_transient_failures_then_success():
    fn = flaky([http_err(429), http_err(502)])
    result, sleeps = run(fn, label="push")
    assert result == "ok"
    assert fn.state["calls"] == 3
    assert sleeps == [5.0, 10.0]


def test_retry_after_overrides_backoff():
    fn = flaky([http_err(429, retry_after="7")])
    result, sleeps = run(fn)
    assert result == "ok"
    assert sleeps == [7.0]


def test_non_transient_status_fails_immediately():
    for code in (400, 401, 403, 404, 422):
        fn = flaky([http_err(code)])
        sleeps = []
        with pytest.raises(urllib.error.HTTPError):
            call_with_retry(fn, sleep=sleeps.append)
        assert fn.state["calls"] == 1
        assert sleeps == []


def test_persistent_failure_exhausts_attempts_and_reraises():
    fn = flaky([http_err(503)] * 10)
    sleeps = []
    with pytest.raises(urllib.error.HTTPError):
        call_with_retry(fn, sleep=sleeps.append, rng=lambda a, b: 1.0)
    assert fn.state["calls"] == 4  # default policy attempts
    assert sleeps == [5.0, 10.0, 20.0]


def test_retry_after_past_deadline_gives_up_without_sleeping():
    fn = flaky([http_err(429, retry_after="300")])
    sleeps = []
    with pytest.raises(urllib.error.HTTPError):
        call_with_retry(fn, policy=RetryPolicy(deadline=120),
                        sleep=sleeps.append)
    assert fn.state["calls"] == 1
    assert sleeps == []


def test_connection_error_retries_but_value_error_does_not():
    fn = flaky([urllib.error.URLError("connection reset")])
    result, sleeps = run(fn)
    assert result == "ok"
    assert sleeps == [5.0]

    fn = flaky([ValueError("bug")])
    sleeps = []
    with pytest.raises(ValueError):
        call_with_retry(fn, sleep=sleeps.append)
    assert fn.state["calls"] == 1
    assert sleeps == []


def test_jitter_stays_within_bounds():
    fn = flaky([http_err(500)])
    sleeps = []
    call_with_retry(fn, sleep=sleeps.append, rng=lambda a, b: b)
    assert sleeps == [7.5]  # 5s * (1 + 0.5)


def test_decorator_passes_args_and_return(monkeypatch):
    sleeps = []
    monkeypatch.setattr("common.retrying.time.sleep", sleeps.append)
    calls = {"n": 0}

    @with_retry(label="example")
    def add(a, b=0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise http_err(429)
        return a + b

    assert add(2, b=3) == 5
    assert calls["n"] == 2
    assert len(sleeps) == 1
