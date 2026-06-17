"""Shared pytest fixtures for the Meta Ads MCP test suite.

Fixtures are function-scoped (cheap to build, mutation-safe) so tests never share state. No
live network, DB, or filesystem I/O occurs in unit tests — external deps are always replaced by
fake objects or httpx mock transports.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from meta_ads.config import Config
from meta_ads.registry import AccountConfig, AccountRegistry
from meta_ads.schemas import (
    PerformanceMetrics,
    PerformanceRow,
    ReportPeriod,
    ResponseMeta,
    ServiceResponse,
)
from meta_ads.service import MetaAdsService

# ---------------------------------------------------------------------------
# Environment / config helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_env() -> dict[str, str]:
    """Minimal environment mapping with one account token and a REST secret."""
    return {
        "META_ACME_TOKEN": "EAAG_acme_test_token_abc123",
        "REST_API_KEY": "rest-secret-xyz",
    }


@pytest.fixture()
def fake_cfg() -> Config:
    """A valid, fully-populated Config suitable for most unit tests."""
    return Config(
        graph_version="v23.0",
        base_url="https://graph.facebook.com",
        rest_api_key="rest-secret-xyz",
        rest_host="127.0.0.1",
        rest_port=8080,
        max_retries=2,
        async_poll_attempts=5,
        async_poll_interval=0,
        accounts_file=None,
    )


# ---------------------------------------------------------------------------
# Registry / account helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def acme_account() -> AccountConfig:
    """A single resolved AccountConfig for the 'acme' canonical name."""
    return AccountConfig(
        name="acme",
        account_id="act_1234567890",
        access_token="EAAG_acme_test_token_abc123",
        conversion_action="offsite_conversion.fb_pixel_purchase",
        label="Acme Storefront",
    )


@pytest.fixture()
def single_account_registry(acme_account: AccountConfig) -> AccountRegistry:
    """An AccountRegistry containing exactly one account (the default-resolution path)."""
    return AccountRegistry({"acme": acme_account})


@pytest.fixture()
def multi_account_registry(acme_account: AccountConfig) -> AccountRegistry:
    """An AccountRegistry with two accounts (forces explicit name requirement)."""
    beta = AccountConfig(
        name="beta",
        account_id="act_0987654321",
        access_token="EAAG_beta_test_token_def456",
        conversion_action="lead",
        label="Beta Shop",
    )
    return AccountRegistry({"acme": acme_account, "beta": beta})


@pytest.fixture()
def empty_registry() -> AccountRegistry:
    """An AccountRegistry with no accounts (CONFIG_ERROR path)."""
    return AccountRegistry({})


# ---------------------------------------------------------------------------
# Service mock + canned responses (adapter-layer tests: server, api)
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_service() -> MagicMock:
    """A MagicMock(spec=MetaAdsService) for adapter-layer tests (server, api)."""
    return MagicMock(spec=MetaAdsService)


@pytest.fixture()
def accounts_response() -> ServiceResponse:
    """A canned list_accounts ServiceResponse."""
    return ServiceResponse(
        data={"accounts": [{"name": "acme", "label": "Acme Storefront"}]},
        metadata=ResponseMeta(account=None, period=None, graph_version="v23.0"),
    )


@pytest.fixture()
def performance_response() -> ServiceResponse:
    """A canned get_campaign_performance ServiceResponse with one campaign row."""
    metrics = PerformanceMetrics(
        impressions=1000.0,
        clicks=50.0,
        spend=25.0,
        reach=800.0,
        frequency=1.25,
        ctr=0.05,
        cpc=0.5,
        cpm=25.0,
        conversions=10.0,
        cvr=0.2,
        cac=2.5,
        conversion_value=500.0,
        roas=20.0,
    )
    row = PerformanceRow(level="campaign", id="C1", name="Promo", metrics=metrics)
    meta = ResponseMeta(
        account="acme",
        period=ReportPeriod("2025-01-01", "2025-01-31"),
        graph_version="v23.0",
        attribution_basis="ads_manager_default",
        currency="USD",
        latency_ms=120.0,
    )
    return ServiceResponse(
        data={"rows": [row.to_dict()], "row_count": 1}, metadata=meta, warnings=("note",)
    )


# ---------------------------------------------------------------------------
# httpx mock transport helpers
# ---------------------------------------------------------------------------


def make_json_handler(status: int, body: Any, headers: dict[str, str] | None = None) -> Any:
    """Return an httpx transport handler that always responds with (status, body)."""
    _headers = {"content-type": "application/json", **(headers or {})}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=status,
            headers=_headers,
            content=json.dumps(body).encode(),
        )

    return handler


def make_sequence_handler(responses: list[tuple[int, Any]]) -> Any:
    """Return a handler that serves responses in sequence (for pagination / retry tests)."""
    _responses = list(responses)
    call_count = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        idx = min(call_count[0], len(_responses) - 1)
        call_count[0] += 1
        status, body = _responses[idx]
        return httpx.Response(
            status_code=status,
            headers={"content-type": "application/json"},
            content=json.dumps(body).encode(),
        )

    return handler


def mock_httpx_client(handler: Any) -> httpx.Client:
    """Build an httpx.Client wired to a MockTransport so no real network is touched."""
    transport = httpx.MockTransport(handler)
    return httpx.Client(transport=transport, base_url="https://graph.facebook.com")
