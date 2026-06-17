"""Tests for the service error type and exception classification."""

from __future__ import annotations

import httpx

from meta_ads.errors import MetaAdsServiceError, map_exception


def _status_error(status: int, body: dict | None) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://graph.facebook.com/v23.0/act_1/insights")
    content = b"" if body is None else httpx.Response(status, json=body).content
    response = httpx.Response(
        status, request=request, content=content, headers={"content-type": "application/json"}
    )
    return httpx.HTTPStatusError("err", request=request, response=response)


def test_to_envelope_includes_details_only_when_present() -> None:
    bare = MetaAdsServiceError("INVALID_ARGUMENT", "bad").to_envelope()
    assert bare == {"error": {"code": "INVALID_ARGUMENT", "message": "bad"}}
    detailed = MetaAdsServiceError("X", "m", details={"a": 1}).to_envelope()
    assert detailed["error"]["details"] == {"a": 1}


def test_map_exception_passes_through_service_error() -> None:
    original = MetaAdsServiceError("UNKNOWN_ACCOUNT", "nope", http_status=404)
    assert map_exception(original) is original


def test_map_exception_classifies_401_as_invalid_token() -> None:
    err = map_exception(
        _status_error(401, {"error": {"message": "Invalid OAuth token", "code": 190}})
    )
    assert err.code == "INVALID_TOKEN"
    assert err.http_status == 401
    assert err.message == "Invalid OAuth token"


def test_map_exception_classifies_403_as_permission_denied() -> None:
    err = map_exception(_status_error(403, {"error": {"message": "no access", "code": 200}}))
    assert err.code == "PERMISSION_DENIED"
    assert err.http_status == 403


def test_map_exception_rate_limit_code_overrides_status() -> None:
    # Meta wraps a throttle in a 400/403; the error.code 17 must win and map to RATE_LIMITED.
    err = map_exception(_status_error(400, {"error": {"message": "limit", "code": 17}}))
    assert err.code == "RATE_LIMITED"
    assert err.http_status == 429


def test_map_exception_429_maps_to_rate_limited() -> None:
    err = map_exception(_status_error(429, {"error": {"message": "slow down", "code": 4}}))
    assert err.code == "RATE_LIMITED"


def test_map_exception_5xx_is_redacted() -> None:
    err = map_exception(_status_error(500, {"error": {"message": "internal detail", "code": 1}}))
    assert err.code == "UPSTREAM_ERROR"
    assert "internal detail" not in err.message


def test_map_exception_4xx_without_body_uses_generic_message() -> None:
    err = map_exception(_status_error(404, None))
    assert err.code == "NOT_FOUND"
    assert "404" in err.message


def test_map_exception_timeout() -> None:
    err = map_exception(httpx.TimeoutException("timed out"))
    assert err.code == "UPSTREAM_TIMEOUT"
    assert err.http_status == 504


def test_map_exception_transport_error() -> None:
    err = map_exception(httpx.ConnectError("refused"))
    assert err.code == "UPSTREAM_ERROR"
    assert err.http_status == 502


def test_map_exception_unclassified_is_redacted() -> None:
    err = map_exception(ValueError("secret token leaked here"))
    assert err.code == "INTERNAL_ERROR"
    assert "secret token" not in err.message
