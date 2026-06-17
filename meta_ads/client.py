"""MetaClient — the sole owner of Meta Marketing (Graph) API HTTP interaction.

This is the only code that knows Meta speaks HTTP. It targets ``{base_url}/{graph_version}/``,
attaches the account ``access_token`` as a query parameter on every request, follows Graph
cursor pagination (``paging.next``), retries ``429``/``5xx`` and throttling error codes with
exponential backoff + jitter (honoring ``Retry-After``), paces against the
``X-Business-Use-Case-Usage`` budget, and runs asynchronous Insights jobs (``run_async``) to
completion. It returns plain dicts/lists — no httpx object (request, response, or exception)
leaks upward; the service sees data and ``MetaAdsServiceError`` only.

One ``httpx.Client`` is built per access token and cached, so repeated calls for the same
account reuse a connection pool without ever sharing a token across accounts.
"""

from __future__ import annotations

import json
import random
import time
from typing import TYPE_CHECKING

import httpx
import structlog

from meta_ads.errors import RATE_LIMIT_ERROR_CODES, MetaAdsServiceError, map_exception

if TYPE_CHECKING:
    from collections.abc import Callable

log = structlog.get_logger(__name__)

_BACKOFF_BASE_SECONDS = 0.5
_JITTER_FRACTION = 0.1
_MAX_BACKOFF_SECONDS = 30.0
# Upstream statuses that always warrant a retry. 5xx are transient upstream faults; 429 is
# explicit throttling. 4xx carrying a throttling error code are handled separately.
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
# Meta wraps user/app rate limits in a 400 or 403 with a throttling error code, so those two
# statuses are conditionally retryable depending on the body's ``error.code``.
_CONDITIONAL_RETRY_STATUS = frozenset({400, 403})
_DEFAULT_TIMEOUT_SECONDS = 60.0
# Cap on pages followed in one paginated call, so a pathological ``paging.next`` loop cannot
# spin forever. Generous for Insights, which paginates in pages of ~hundreds of rows.
_MAX_PAGES = 100
# Business-Use-Case usage percentage above which we pace the next call to avoid hitting the
# hard limit (error code 17). Meta reports usage as 0-100 in ``X-Business-Use-Case-Usage``.
_BUC_PACING_THRESHOLD = 80.0
_BUC_PACING_SECONDS = 2.0


class MetaClient:
    """Thin httpx wrapper that authenticates, paginates, retries, and runs async Insights jobs.

    Construct with the base URL and pinned ``graph_version`` from ``Config``; pass the resolved
    access token to each call. Build one client for the whole process and reuse it across
    accounts — it lazily creates and caches a keyed ``httpx.Client`` per token.
    """

    def __init__(  # noqa: PLR0913 — deliberate wiring surface (Config fields + test seam)
        self,
        base_url: str,
        graph_version: str,
        max_retries: int,
        *,
        async_poll_attempts: int = 20,
        async_poll_interval: int = 2,
        client_factory: Callable[[str], httpx.Client] | None = None,
    ) -> None:
        """Wire the version-pinned root URL, retry budget, and async-poll bounds.

        ``client_factory`` is an injection seam so tests can supply an ``httpx.Client`` bound to
        a mock transport; production builds a real pooled client per token.
        """
        self._root = f"{base_url.rstrip('/')}/{graph_version}"
        self._max_retries = max_retries
        self._async_poll_attempts = async_poll_attempts
        self._async_poll_interval = async_poll_interval
        self._client_factory = client_factory or self._build_client
        self._clients_by_token: dict[str, httpx.Client] = {}

    def _build_client(self, token: str) -> httpx.Client:
        """Build a pooled ``httpx.Client`` rooted at the version-pinned base URL."""
        return httpx.Client(
            base_url=self._root,
            headers={"accept": "application/json"},
            timeout=_DEFAULT_TIMEOUT_SECONDS,
        )

    def _client_for(self, token: str) -> httpx.Client:
        """Return the cached client for ``token``, building and caching one on first use."""
        client = self._clients_by_token.get(token)
        if client is None:
            client = self._client_factory(token)
            self._clients_by_token[token] = client
        return client

    # -- Public surface -------------------------------------------------------

    def get(self, token: str, path: str, params: dict | None = None) -> dict:
        """GET a single Graph object/edge and return the parsed JSON document as a dict."""
        merged = {**(params or {}), "access_token": token}
        response = self._request_with_retry(token, "GET", path, params=merged)
        return self._decode(response)

    def get_paginated(self, token: str, path: str, params: dict | None = None) -> list[dict]:
        """GET a Graph edge, following ``paging.next`` until exhausted.

        Returns the concatenated ``data`` arrays across pages. Meta's ``next`` is an absolute URL
        that already carries the cursor and token, so it is followed verbatim. Bounded by
        ``_MAX_PAGES`` so a cyclic ``next`` link cannot loop forever.
        """
        collected: list[dict] = []
        url = path
        request_params: dict | None = {**(params or {}), "access_token": token}
        for _ in range(_MAX_PAGES):
            response = self._request_with_retry(token, "GET", url, params=request_params)
            body = self._decode(response)
            page = body.get("data")
            if isinstance(page, list):
                collected.extend(row for row in page if isinstance(row, dict))
            next_url = self._next_link(body)
            if next_url is None:
                return collected
            url = next_url
            request_params = None  # the next URL already carries token + cursor
        log.warning("meta.pagination.truncated", max_pages=_MAX_PAGES)
        return collected

    def run_insights_async(self, token: str, path: str, params: dict) -> list[dict]:
        """Run an asynchronous Insights report to completion and return its result rows.

        Submits the report with ``run_async=true``, polls the returned report run until it
        completes, then fetches the (paginated) results. Used for large/long-range pulls that
        Meta cannot serve synchronously. Raises a clean ``MetaAdsServiceError`` if the job fails
        or does not complete within the configured poll budget.
        """
        submit_params = {**params, "access_token": token, "run_async": "true"}
        response = self._request_with_retry(token, "POST", path, params=submit_params)
        body = self._decode(response)
        run_id = body.get("report_run_id")
        if not isinstance(run_id, str) or not run_id:
            raise MetaAdsServiceError(
                "UPSTREAM_ERROR",
                "Meta did not return a report run id for the async Insights job",
                http_status=502,
            )
        self._poll_async_job(token, run_id)
        return self.get_paginated(token, f"/{run_id}/insights")

    def close(self) -> None:
        """Close every pooled client (best-effort cleanup at shutdown)."""
        for client in self._clients_by_token.values():
            client.close()
        self._clients_by_token.clear()

    # -- Async job polling ----------------------------------------------------

    def _poll_async_job(self, token: str, run_id: str) -> None:
        """Poll an async report run until it completes, or raise on failure/timeout."""
        for attempt in range(self._async_poll_attempts):
            response = self._request_with_retry(
                token, "GET", f"/{run_id}", params={"access_token": token}
            )
            status = self._decode(response).get("async_status")
            if status == "Job Completed":
                return
            if status in ("Job Failed", "Job Skipped"):
                raise MetaAdsServiceError(
                    "UPSTREAM_ERROR",
                    f"Meta async Insights job did not succeed (status: {status})",
                    http_status=502,
                )
            time.sleep(self._poll_delay(attempt))
        raise MetaAdsServiceError(
            "UPSTREAM_TIMEOUT",
            "Meta async Insights job did not complete within the poll budget",
            http_status=504,
        )

    def _poll_delay(self, attempt: int) -> float:
        """Return the wait before the next async poll (base interval with exponential growth)."""
        return min(self._async_poll_interval * (2**attempt), _MAX_BACKOFF_SECONDS)

    # -- Request / retry ------------------------------------------------------

    def _request_with_retry(
        self,
        token: str,
        method: str,
        url: str,
        *,
        params: dict | None,
    ) -> httpx.Response:
        """Send one request, retrying retryable statuses/codes/transport faults with backoff.

        Honors a server-supplied ``Retry-After`` delay when present, otherwise uses exponential
        backoff with jitter. Raises a ``MetaAdsServiceError`` once the retry budget is exhausted
        or on a non-retryable status.
        """
        client = self._client_for(token)
        delay = _BACKOFF_BASE_SECONDS
        for attempt in range(self._max_retries + 1):
            response = self._send_once(client, method, url, params)
            if response is not None and not self._is_retryable(response):
                return self._after_success(response)
            if attempt == self._max_retries:
                return self._exhausted(response)
            time.sleep(self._retry_delay(response, delay))
            delay = min(delay * 2, _MAX_BACKOFF_SECONDS)
        # Unreachable: the loop returns or raises on the final attempt.
        raise MetaAdsServiceError("INTERNAL_ERROR", "retry loop exited unexpectedly")

    def _send_once(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        params: dict | None,
    ) -> httpx.Response | None:
        """Send a single request; return the response or None on a transport-level fault."""
        try:
            return client.request(method, url, params=params)
        except httpx.TimeoutException:
            log.warning("meta.request.timeout", method=method)
            return None
        except httpx.HTTPError:
            log.warning("meta.request.transport_error", method=method)
            return None

    def _is_retryable(self, response: httpx.Response) -> bool:
        """Return True when a response should be retried (transient status or throttling code)."""
        if response.status_code in _RETRYABLE_STATUS:
            return True
        if response.status_code in _CONDITIONAL_RETRY_STATUS:
            return self._error_code(response) in RATE_LIMIT_ERROR_CODES
        return False

    def _after_success(self, response: httpx.Response) -> httpx.Response:
        """Validate a non-retryable response and pace against the BUC budget on success."""
        checked = self._raise_for_status(response)
        self._pace_for_buc(checked)
        return checked

    def _exhausted(self, response: httpx.Response | None) -> httpx.Response:
        """Raise the terminal error after the retry budget is spent (status or timeout)."""
        if response is None:
            raise MetaAdsServiceError(
                "UPSTREAM_TIMEOUT",
                "Meta did not respond after retries",
                http_status=504,
            )
        return self._raise_for_status(response)

    def _raise_for_status(self, response: httpx.Response) -> httpx.Response:
        """Return the response when 2xx, else map its status to a ``MetaAdsServiceError``."""
        if response.is_success:
            return response
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise map_exception(exc) from exc
        return response

    def _retry_delay(self, response: httpx.Response | None, fallback: float) -> float:
        """Return the wait before the next attempt: server hint if present, else jittered."""
        server_hint = self._server_retry_after(response)
        if server_hint is not None:
            return server_hint
        return fallback + random.uniform(0, fallback * _JITTER_FRACTION)  # noqa: S311

    def _server_retry_after(self, response: httpx.Response | None) -> float | None:
        """Parse a ``Retry-After`` delay (seconds) from the response headers, if present."""
        if response is None:
            return None
        raw = response.headers.get("Retry-After")
        if raw is None:
            return None
        try:
            seconds = float(raw)
        except ValueError:
            return None
        return min(max(seconds, 0.0), _MAX_BACKOFF_SECONDS)

    # -- Rate-limit pacing ----------------------------------------------------

    def _pace_for_buc(self, response: httpx.Response) -> None:
        """Sleep briefly when the Business-Use-Case usage is near its limit (back off above 80%)."""
        usage = self._buc_usage(response)
        if usage is not None and usage >= _BUC_PACING_THRESHOLD:
            log.warning("meta.buc.high", usage_pct=usage)
            time.sleep(_BUC_PACING_SECONDS)

    def _buc_usage(self, response: httpx.Response) -> float | None:
        """Return the peak usage percent across the ``X-Business-Use-Case-Usage`` header, or None.

        The header is a JSON object keyed by ad-account id, each holding a list of usage objects
        with ``call_count``/``total_cputime``/``total_time`` percentages (0-100). The maximum of
        all those percentages is the binding constraint.
        """
        raw = response.headers.get("X-Business-Use-Case-Usage")
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        peak: float | None = None
        for entries in parsed.values():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                peak = self._max_entry_usage(entry, peak)
        return peak

    def _max_entry_usage(self, entry: object, peak: float | None) -> float | None:
        """Fold one BUC usage object's percentages into the running peak."""
        if not isinstance(entry, dict):
            return peak
        for field in ("call_count", "total_cputime", "total_time"):
            value = entry.get(field)
            if isinstance(value, (int, float)) and (peak is None or value > peak):
                peak = float(value)
        return peak

    # -- Decoding -------------------------------------------------------------

    def _next_link(self, body: dict) -> str | None:
        """Extract the ``paging.next`` cursor URL from a Graph document, or None at the end."""
        paging = body.get("paging")
        if not isinstance(paging, dict):
            return None
        nxt = paging.get("next")
        return nxt if isinstance(nxt, str) and nxt else None

    def _error_code(self, response: httpx.Response) -> int | None:
        """Return the Graph ``error.code`` from a response body, or None when absent/garbled."""
        try:
            body = response.json()
        except ValueError:
            return None
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        return code if isinstance(code, int) else None

    def _decode(self, response: httpx.Response) -> dict:
        """Parse a JSON object body, raising UPSTREAM_ERROR on a non-object/garbled payload."""
        try:
            body = response.json()
        except ValueError as exc:
            raise MetaAdsServiceError(
                "UPSTREAM_ERROR",
                "Meta returned a non-JSON response",
                http_status=502,
            ) from exc
        if not isinstance(body, dict):
            raise MetaAdsServiceError(
                "UPSTREAM_ERROR",
                "Meta returned an unexpected response shape",
                http_status=502,
            )
        return body
