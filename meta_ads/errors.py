"""Meta Ads service error type and exception classification.

``map_exception`` is the single translation point from httpx transport failures and HTTP
status conditions into a caller-safe ``MetaAdsServiceError`` carrying a stable ``code`` and an
HTTP status. Messages are redacted by construction: an unclassified failure forwards a static
message only, so no URL, access token, or stack trace leaves the process (the two adapter
boundaries log the raw detail server-side).
"""

from __future__ import annotations

import httpx

# Static, caller-safe text for the unclassified fallback. An unclassified transport or decode
# error may embed a URL (which carries the access_token query param) or other internal detail,
# so its ``str(exc)`` must NEVER reach an untrusted caller. The original detail is logged
# server-side at the two adapter boundaries (server.py call_tool, api error handler).
_UNCLASSIFIED_MESSAGE = "An unexpected error occurred while processing the request."

# Error-code -> HTTP status. The service layer is HTTP-agnostic; the REST adapter reads
# http_status from the error instance, while MCP carries only the code.
ERROR_HTTP_STATUS: dict[str, int] = {
    "INVALID_API_KEY": 403,
    "MISSING_API_KEY": 401,
    "INVALID_TOKEN": 401,
    "UNKNOWN_ACCOUNT": 404,
    "INVALID_ARGUMENT": 400,
    "PERMISSION_DENIED": 403,
    "RATE_LIMITED": 429,
    "NOT_FOUND": 404,
    "UPSTREAM_ERROR": 502,
    "UPSTREAM_TIMEOUT": 504,
    "UNKNOWN_TOOL": 400,
    "CONFIG_ERROR": 500,
    "INTERNAL_ERROR": 500,
}

# Meta Graph API error codes (the ``error.code`` field in the JSON body) that indicate
# throttling. These map to RATE_LIMITED regardless of the HTTP status Meta attaches, so the
# client can back off and the caller sees a consistent code. Code 17 = user request limit,
# 4 = app rate limit, 32 = page rate limit, 613 = custom-rate-limit, 80000+ = BUC limits.
RATE_LIMIT_ERROR_CODES: frozenset[int] = frozenset(
    {4, 17, 32, 613, 80000, 80001, 80002, 80003, 80004}
)

# Meta upstream HTTP status -> stable error code. 400 is a bad request; 401/403 are token or
# permission problems; 404 is a missing object; 429 is throttling; 5xx is an upstream fault.
_STATUS_CODE_MAP: dict[int, str] = {
    400: "INVALID_ARGUMENT",
    401: "INVALID_TOKEN",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    429: "RATE_LIMITED",
}


class MetaAdsServiceError(Exception):
    """Structured, caller-safe service error backing the JSON error envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict | None = None,
        http_status: int = 500,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.http_status = http_status

    def to_envelope(self) -> dict:
        """Return the error envelope; omit ``details`` when absent."""
        error: dict = {"code": self.code, "message": self.message}
        if self.details is not None:
            error["details"] = self.details
        return {"error": error}


def _status_to_code(status_code: int) -> str:
    """Return the stable error code for an upstream HTTP status (5xx -> UPSTREAM_ERROR)."""
    mapped = _STATUS_CODE_MAP.get(status_code)
    if mapped is not None:
        return mapped
    return "UPSTREAM_ERROR"


def _error_body(exc: httpx.HTTPStatusError) -> dict | None:
    """Return the parsed Graph API ``error`` object from the response body, or None."""
    try:
        body = exc.response.json()
    except (ValueError, TypeError):
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else None


def _from_status_error(exc: httpx.HTTPStatusError) -> MetaAdsServiceError:
    """Map a non-2xx Graph response to a classified error.

    A throttling ``error.code`` takes precedence so a 400/403-wrapped rate limit is still
    reported as RATE_LIMITED. Otherwise the HTTP status drives the code. Meta's own
    ``error.message`` is caller-relevant for client errors (4xx) and is forwarded; a 5xx
    message may embed internal hints, so the redacted static message is used instead.
    """
    error = _error_body(exc)
    if error is not None and error.get("code") in RATE_LIMIT_ERROR_CODES:
        return MetaAdsServiceError(
            "RATE_LIMITED",
            "Meta Marketing API rate limit reached; please retry later",
            http_status=429,
        )
    status_code = exc.response.status_code
    code = _status_to_code(status_code)
    http_status = ERROR_HTTP_STATUS.get(code, 502)
    if status_code >= 500:
        return MetaAdsServiceError(code, _UNCLASSIFIED_MESSAGE, http_status=http_status)
    return MetaAdsServiceError(code, _safe_detail(error, status_code), http_status=http_status)


def _safe_detail(error: dict | None, status_code: int) -> str:
    """Return Meta's ``error.message`` string, or a generic per-status message.

    Meta returns ``{"error": {"message": "...", "type": "...", "code": N}}``. The message text
    is caller-safe (it never echoes the access token). Falls back to a generic message when the
    body is absent or not the expected shape.
    """
    if error is not None:
        message = error.get("message")
        if isinstance(message, str) and message:
            return message
    return f"Meta request failed with status {status_code}"


def map_exception(exc: Exception) -> MetaAdsServiceError:
    """Translate an httpx/transport exception into a ``MetaAdsServiceError``.

    An existing ``MetaAdsServiceError`` passes through unchanged so already-classified
    validation errors are not re-wrapped. A non-2xx response maps by status (or throttling
    code); a timeout and other transport faults map to dedicated codes. Any truly unclassified
    exception is redacted to a static message — ``str(exc)`` never reaches the caller.
    """
    if isinstance(exc, MetaAdsServiceError):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        return _from_status_error(exc)
    if isinstance(exc, httpx.TimeoutException):
        return MetaAdsServiceError(
            "UPSTREAM_TIMEOUT",
            "The Meta request timed out",
            http_status=ERROR_HTTP_STATUS["UPSTREAM_TIMEOUT"],
        )
    if isinstance(exc, httpx.HTTPError):
        return MetaAdsServiceError(
            "UPSTREAM_ERROR",
            "Could not reach the Meta Marketing API",
            http_status=ERROR_HTTP_STATUS["UPSTREAM_ERROR"],
        )
    return MetaAdsServiceError("INTERNAL_ERROR", _UNCLASSIFIED_MESSAGE, http_status=500)
