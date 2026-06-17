"""Tests for MetaClient: auth, pagination, retry/backoff, BUC pacing, and async jobs."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from meta_ads.client import MetaClient
from meta_ads.errors import MetaAdsServiceError

_ROOT = "https://graph.facebook.com/v23.0"


def _factory_for(handler: Any):
    """Return a client_factory yielding an httpx.Client bound to a MockTransport handler."""

    def factory(token: str) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), base_url=_ROOT)

    return factory


def _client(handler: Any, *, max_retries: int = 2, poll_attempts: int = 5) -> MetaClient:
    return MetaClient(
        "https://graph.facebook.com",
        "v23.0",
        max_retries,
        async_poll_attempts=poll_attempts,
        async_poll_interval=0,
        client_factory=_factory_for(handler),
    )


def _json(status: int, body: Any, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status_code=status,
        headers={"content-type": "application/json", **(headers or {})},
        content=json.dumps(body).encode(),
    )


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch) -> None:
    """Neutralize backoff/poll sleeps so the retry and async tests run instantly."""
    monkeypatch.setattr("meta_ads.client.time.sleep", lambda _seconds: None)


def test_get_attaches_access_token_and_returns_dict() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["token"] = request.url.params.get("access_token")
        seen["level"] = request.url.params.get("level")
        return _json(200, {"data": [{"spend": "10"}]})

    client = _client(handler)
    body = client.get("tok-123", "/act_1/insights", {"level": "campaign"})
    assert body == {"data": [{"spend": "10"}]}
    assert seen["token"] == "tok-123"
    assert seen["level"] == "campaign"


def test_get_paginated_follows_next_link() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "cursor2" in str(request.url):
            return _json(200, {"data": [{"id": "c"}]})
        return _json(
            200,
            {
                "data": [{"id": "a"}, {"id": "b"}],
                "paging": {"next": f"{_ROOT}/act_1/insights?cursor2=1"},
            },
        )

    client = _client(handler)
    rows = client.get_paginated("tok", "/act_1/insights")
    assert [r["id"] for r in rows] == ["a", "b", "c"]


def test_get_paginated_stops_without_next() -> None:
    client = _client(lambda req: _json(200, {"data": [{"id": "only"}]}))
    rows = client.get_paginated("tok", "/act_1/insights")
    assert rows == [{"id": "only"}]


def test_retries_on_500_then_succeeds() -> None:
    calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        calls[0] += 1
        if calls[0] == 1:
            return _json(500, {"error": {"message": "boom", "code": 1}})
        return _json(200, {"data": [{"spend": "5"}]})

    client = _client(handler)
    assert client.get("tok", "/act_1/insights")["data"] == [{"spend": "5"}]
    assert calls[0] == 2


def test_retries_exhausted_on_persistent_500() -> None:
    client = _client(lambda req: _json(503, {"error": {"message": "down", "code": 2}}))
    with pytest.raises(MetaAdsServiceError) as exc:
        client.get("tok", "/act_1/insights")
    assert exc.value.code == "UPSTREAM_ERROR"


def test_rate_limit_code_on_400_is_retried_then_surfaced() -> None:
    calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        calls[0] += 1
        return _json(400, {"error": {"message": "User request limit reached", "code": 17}})

    client = _client(handler, max_retries=1)
    with pytest.raises(MetaAdsServiceError) as exc:
        client.get("tok", "/act_1/insights")
    assert exc.value.code == "RATE_LIMITED"
    assert calls[0] == 2  # initial + one retry


def test_non_retryable_404_raises_immediately() -> None:
    calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        calls[0] += 1
        return _json(404, {"error": {"message": "missing", "code": 803}})

    client = _client(handler)
    with pytest.raises(MetaAdsServiceError) as exc:
        client.get("tok", "/act_1/insights")
    assert exc.value.code == "NOT_FOUND"
    assert calls[0] == 1  # no retry


def test_transport_error_retried_then_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = _client(handler, max_retries=1)
    with pytest.raises(MetaAdsServiceError) as exc:
        client.get("tok", "/act_1/insights")
    assert exc.value.code == "UPSTREAM_TIMEOUT"


def test_non_json_body_raises_upstream_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>")

    client = _client(handler)
    with pytest.raises(MetaAdsServiceError) as exc:
        client.get("tok", "/act_1/insights")
    assert exc.value.code == "UPSTREAM_ERROR"


def test_buc_high_usage_triggers_pacing(monkeypatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr("meta_ads.client.time.sleep", lambda seconds: slept.append(seconds))
    buc = json.dumps({"act_1": [{"call_count": 91, "total_cputime": 10, "total_time": 20}]})

    client = _client(lambda req: _json(200, {"data": []}, {"X-Business-Use-Case-Usage": buc}))
    client.get("tok", "/act_1/insights")
    assert slept and slept[0] == pytest.approx(2.0)


def test_buc_low_usage_no_pacing(monkeypatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr("meta_ads.client.time.sleep", lambda seconds: slept.append(seconds))
    buc = json.dumps({"act_1": [{"call_count": 10}]})

    client = _client(lambda req: _json(200, {"data": []}, {"X-Business-Use-Case-Usage": buc}))
    client.get("tok", "/act_1/insights")
    assert slept == []


def test_run_insights_async_polls_to_completion() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            return _json(200, {"report_run_id": "RUN1"})
        if path.endswith("/RUN1"):
            return _json(200, {"async_status": "Job Completed", "async_percent_completion": 100})
        if path.endswith("/RUN1/insights"):
            return _json(200, {"data": [{"spend": "42"}]})
        return _json(404, {"error": {"message": "x", "code": 1}})

    client = _client(handler)
    rows = client.run_insights_async("tok", "/act_1/insights", {"level": "ad"})
    assert rows == [{"spend": "42"}]


def test_run_insights_async_raises_on_failed_job() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return _json(200, {"report_run_id": "RUN2"})
        return _json(200, {"async_status": "Job Failed"})

    client = _client(handler)
    with pytest.raises(MetaAdsServiceError) as exc:
        client.run_insights_async("tok", "/act_1/insights", {})
    assert exc.value.code == "UPSTREAM_ERROR"


def test_run_insights_async_times_out_when_never_completes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return _json(200, {"report_run_id": "RUN3"})
        return _json(200, {"async_status": "Job Running", "async_percent_completion": 50})

    client = _client(handler, poll_attempts=3)
    with pytest.raises(MetaAdsServiceError) as exc:
        client.run_insights_async("tok", "/act_1/insights", {})
    assert exc.value.code == "UPSTREAM_TIMEOUT"


def test_run_insights_async_missing_run_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json(200, {"unexpected": "shape"})

    client = _client(handler)
    with pytest.raises(MetaAdsServiceError) as exc:
        client.run_insights_async("tok", "/act_1/insights", {})
    assert exc.value.code == "UPSTREAM_ERROR"
