"""Unit tests for the Flask REST adapter (api/).

Uses the Flask test client with an injected ``MagicMock(spec=MetaAdsService)`` — no live Meta
calls. Tests cover auth (missing key -> 401, wrong key -> 403, correct key -> pass), /health
exemption, happy-path routes, error mapping, and AC-2 parity with the MCP adapter.
"""

from __future__ import annotations

import json
import re

import pytest

from api import create_app
from meta_ads.config import Config
from meta_ads.errors import MetaAdsServiceError

REST_API_KEY = "rest-secret-xyz"
_TOKEN_PATTERN = re.compile(r"EAA[A-Za-z0-9]+")


def _cfg(rest_api_key: str | None = REST_API_KEY) -> Config:
    return Config(
        graph_version="v23.0",
        base_url="https://graph.facebook.com",
        rest_api_key=rest_api_key,
        rest_host="127.0.0.1",
        rest_port=8080,
        max_retries=2,
        async_poll_attempts=5,
        async_poll_interval=0,
        accounts_file=None,
    )


@pytest.fixture()
def app(mock_service):
    return create_app(cfg=_cfg(), service=mock_service)


@pytest.fixture()
def client(app):
    app.config["TESTING"] = True
    return app.test_client()


def _auth() -> dict[str, str]:
    return {"X-API-Key": REST_API_KEY}


def _json_headers() -> dict[str, str]:
    return {**_auth(), "Content-Type": "application/json"}


def _post(client, path: str, body: dict):
    return client.post(path, headers=_json_headers(), data=json.dumps(body))


class TestHealth:
    def test_health_returns_200_without_auth(self, client):
        assert client.get("/health").status_code == 200

    def test_health_body_status_ok(self, client):
        assert json.loads(client.get("/health").data)["status"] == "ok"


class TestAuth:
    def test_missing_api_key_returns_401(self, client):
        response = client.get("/v1/accounts")
        assert response.status_code == 401
        assert json.loads(response.data)["error"]["code"] == "MISSING_API_KEY"

    def test_wrong_api_key_returns_403(self, client):
        response = client.get("/v1/accounts", headers={"X-API-Key": "wrong"})
        assert response.status_code == 403
        assert json.loads(response.data)["error"]["code"] == "INVALID_API_KEY"

    def test_correct_api_key_passes(self, client, mock_service, accounts_response):
        mock_service.list_accounts.return_value = accounts_response
        assert client.get("/v1/accounts", headers=_auth()).status_code == 200


class TestListAccounts:
    def test_returns_accounts(self, client, mock_service, accounts_response):
        mock_service.list_accounts.return_value = accounts_response
        response = client.get("/v1/accounts", headers=_auth())
        assert response.status_code == 200
        assert "accounts" in json.loads(response.data)["data"]
        mock_service.list_accounts.assert_called_once()

    def test_service_error_mapped(self, client, mock_service):
        mock_service.list_accounts.side_effect = MetaAdsServiceError(
            "CONFIG_ERROR", "no accounts", http_status=500
        )
        response = client.get("/v1/accounts", headers=_auth())
        assert response.status_code == 500
        assert json.loads(response.data)["error"]["code"] == "CONFIG_ERROR"


class TestCampaignPerformance:
    def test_happy_path_forwards_level_and_filter(self, client, mock_service, performance_response):
        mock_service.get_campaign_performance.return_value = performance_response
        response = _post(
            client,
            "/v1/campaigns/performance",
            {
                "account": "acme",
                "start_date": "2025-01-01",
                "end_date": "2025-01-31",
                "campaign": "C1",
                "level": "adset",
            },
        )
        assert response.status_code == 200
        assert "rows" in json.loads(response.data)["data"]
        mock_service.get_campaign_performance.assert_called_once_with(
            "acme", "2025-01-01", "2025-01-31", "C1", "adset"
        )

    def test_level_defaults_to_campaign(self, client, mock_service, performance_response):
        mock_service.get_campaign_performance.return_value = performance_response
        _post(
            client,
            "/v1/campaigns/performance",
            {"start_date": "2025-01-01", "end_date": "2025-01-31"},
        )
        mock_service.get_campaign_performance.assert_called_once_with(
            None, "2025-01-01", "2025-01-31", None, "campaign"
        )

    def test_missing_start_date_returns_400(self, client, mock_service):
        response = _post(client, "/v1/campaigns/performance", {"end_date": "2025-01-31"})
        assert response.status_code == 400
        assert json.loads(response.data)["error"]["code"] == "INVALID_ARGUMENT"

    def test_non_json_body_returns_400(self, client, mock_service):
        response = client.post(
            "/v1/campaigns/performance", headers=_json_headers(), data=b"not json"
        )
        assert response.status_code == 400
        assert json.loads(response.data)["error"]["code"] == "INVALID_ARGUMENT"

    def test_upstream_error_mapped_to_502(self, client, mock_service):
        mock_service.get_campaign_performance.side_effect = MetaAdsServiceError(
            "UPSTREAM_ERROR", "meta down", http_status=502
        )
        response = _post(
            client,
            "/v1/campaigns/performance",
            {"start_date": "2025-01-01", "end_date": "2025-01-31"},
        )
        assert response.status_code == 502


class TestOtherEndpoints:
    def test_account_totals(self, client, mock_service, performance_response):
        mock_service.get_account_totals.return_value = performance_response
        response = _post(
            client, "/v1/account/totals", {"start_date": "2025-01-01", "end_date": "2025-01-31"}
        )
        assert response.status_code == 200
        mock_service.get_account_totals.assert_called_once_with(None, "2025-01-01", "2025-01-31")

    def test_budgets_forwards_level(self, client, mock_service, accounts_response):
        mock_service.get_budgets.return_value = accounts_response
        _post(
            client,
            "/v1/budgets",
            {"start_date": "2025-01-01", "end_date": "2025-01-31", "level": "adset"},
        )
        mock_service.get_budgets.assert_called_once_with(None, "2025-01-01", "2025-01-31", "adset")

    def test_timeseries_forwards_interval(self, client, mock_service, accounts_response):
        mock_service.get_performance_over_time.return_value = accounts_response
        _post(
            client,
            "/v1/performance/timeseries",
            {"start_date": "2025-01-01", "end_date": "2025-01-31", "interval": "weekly"},
        )
        mock_service.get_performance_over_time.assert_called_once_with(
            None, "2025-01-01", "2025-01-31", "weekly", "account"
        )

    def test_compare_forwards_prior_window(self, client, mock_service, accounts_response):
        mock_service.compare_periods.return_value = accounts_response
        _post(
            client,
            "/v1/compare",
            {
                "start_date": "2025-02-01",
                "end_date": "2025-02-28",
                "prior_start_date": "2025-01-01",
                "prior_end_date": "2025-01-28",
            },
        )
        mock_service.compare_periods.assert_called_once_with(
            None, "2025-02-01", "2025-02-28", "2025-01-01", "2025-01-28"
        )


class TestBreakdownEndpoints:
    def test_demographics_forwards_breakdown_and_level(
        self, client, mock_service, performance_response
    ):
        mock_service.get_demographics.return_value = performance_response
        response = _post(
            client,
            "/v1/breakdown/demographics",
            {
                "account": "acme",
                "start_date": "2025-01-01",
                "end_date": "2025-01-31",
                "breakdown": "age",
                "level": "campaign",
            },
        )
        assert response.status_code == 200
        mock_service.get_demographics.assert_called_once_with(
            "acme", "2025-01-01", "2025-01-31", "age", "campaign"
        )

    def test_placements_defaults(self, client, mock_service, performance_response):
        mock_service.get_placements.return_value = performance_response
        _post(
            client,
            "/v1/breakdown/placements",
            {"start_date": "2025-01-01", "end_date": "2025-01-31"},
        )
        mock_service.get_placements.assert_called_once_with(
            None, "2025-01-01", "2025-01-31", "publisher_platform", "account"
        )

    def test_geography_defaults(self, client, mock_service, performance_response):
        mock_service.get_geography.return_value = performance_response
        _post(
            client,
            "/v1/breakdown/geography",
            {"start_date": "2025-01-01", "end_date": "2025-01-31"},
        )
        mock_service.get_geography.assert_called_once_with(
            None, "2025-01-01", "2025-01-31", "country", "account"
        )

    def test_demographics_missing_start_date_returns_400(self, client, mock_service):
        response = _post(client, "/v1/breakdown/demographics", {"end_date": "2025-01-31"})
        assert response.status_code == 400
        assert json.loads(response.data)["error"]["code"] == "INVALID_ARGUMENT"
        mock_service.get_demographics.assert_not_called()


class TestNoTokenLeakInRESTErrors:
    def test_auth_failure_has_no_token_pattern(self, client):
        response = client.get("/v1/accounts", headers={"X-API-Key": "EAAGsecretattempt"})
        assert not _TOKEN_PATTERN.search(response.data.decode().replace("EAAGsecretattempt", ""))

    def test_service_error_has_no_token_pattern(self, client, mock_service):
        mock_service.list_accounts.side_effect = MetaAdsServiceError(
            "UNKNOWN_ACCOUNT",
            "unknown account 'x'",
            details={"available_accounts": ["acme", "beta"]},
            http_status=404,
        )
        response = client.get("/v1/accounts", headers=_auth())
        assert not _TOKEN_PATTERN.search(response.data.decode())


class TestCreateAppValidation:
    def test_no_rest_key_raises_config_error(self, mock_service):
        with pytest.raises(MetaAdsServiceError) as exc:
            create_app(cfg=_cfg(rest_api_key=None), service=mock_service)
        assert exc.value.code == "CONFIG_ERROR"
