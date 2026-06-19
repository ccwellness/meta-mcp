"""Unit tests for the MCP stdio adapter (server.py).

Tests drive the async ``call_tool`` / ``list_tools`` handlers with ``asyncio.run``. The
``MetaAdsService`` is replaced by ``MagicMock(spec=MetaAdsService)`` and injected via
``server._service`` so no real client is built.
"""

from __future__ import annotations

import asyncio
import json
import re
from unittest.mock import MagicMock, patch

import server
from meta_ads.errors import MetaAdsServiceError


def _inject_service(mock_svc: MagicMock):
    return patch.object(server, "_service", mock_svc)


def _run(coro):
    return asyncio.run(coro)


_EXPECTED_TOOL_NAMES = {
    "meta_list_accounts",
    "meta_get_campaign_performance",
    "meta_get_account_totals",
    "meta_get_budgets",
    "meta_get_performance_over_time",
    "meta_compare_periods",
    "meta_get_demographics",
    "meta_get_placements",
    "meta_get_geography",
}


class TestListTools:
    def test_returns_nine_tools(self, mock_service):
        with _inject_service(mock_service):
            tools = _run(server.list_tools())
        assert len(tools) == 9

    def test_tool_names(self, mock_service):
        with _inject_service(mock_service):
            tools = _run(server.list_tools())
        assert {t.name for t in tools} == _EXPECTED_TOOL_NAMES

    def test_performance_tool_requires_dates_and_offers_level_enum(self, mock_service):
        with _inject_service(mock_service):
            tools = _run(server.list_tools())
        tool = next(t for t in tools if t.name == "meta_get_campaign_performance")
        assert set(tool.inputSchema["required"]) == {"start_date", "end_date"}
        assert tool.inputSchema["properties"]["level"]["enum"] == [
            "account",
            "campaign",
            "adset",
            "ad",
        ]

    def test_demographics_tool_offers_breakdown_enum(self, mock_service):
        with _inject_service(mock_service):
            tools = _run(server.list_tools())
        tool = next(t for t in tools if t.name == "meta_get_demographics")
        assert set(tool.inputSchema["required"]) == {"start_date", "end_date"}
        assert tool.inputSchema["properties"]["breakdown"]["enum"] == [
            "age",
            "gender",
            "age,gender",
        ]


class TestCallToolHappyPaths:
    def test_list_accounts_dispatched(self, mock_service, accounts_response):
        mock_service.list_accounts.return_value = accounts_response
        with _inject_service(mock_service):
            result = _run(server.call_tool("meta_list_accounts", {}))
        mock_service.list_accounts.assert_called_once()
        payload = json.loads(result[0].text)
        assert "accounts" in payload["data"]

    def test_campaign_performance_passes_level_and_filter(self, mock_service, performance_response):
        mock_service.get_campaign_performance.return_value = performance_response
        with _inject_service(mock_service):
            _run(
                server.call_tool(
                    "meta_get_campaign_performance",
                    {
                        "account": "acme",
                        "start_date": "2025-01-01",
                        "end_date": "2025-01-31",
                        "campaign": "C1",
                        "level": "adset",
                    },
                )
            )
        mock_service.get_campaign_performance.assert_called_once_with(
            "acme", "2025-01-01", "2025-01-31", "C1", "adset"
        )

    def test_campaign_performance_defaults_level_to_campaign(
        self, mock_service, performance_response
    ):
        mock_service.get_campaign_performance.return_value = performance_response
        with _inject_service(mock_service):
            _run(
                server.call_tool(
                    "meta_get_campaign_performance",
                    {"start_date": "2025-01-01", "end_date": "2025-01-31"},
                )
            )
        mock_service.get_campaign_performance.assert_called_once_with(
            None, "2025-01-01", "2025-01-31", None, "campaign"
        )

    def test_demographics_passes_breakdown_and_level(self, mock_service, performance_response):
        mock_service.get_demographics.return_value = performance_response
        with _inject_service(mock_service):
            _run(
                server.call_tool(
                    "meta_get_demographics",
                    {
                        "account": "acme",
                        "start_date": "2025-01-01",
                        "end_date": "2025-01-31",
                        "breakdown": "age",
                        "level": "campaign",
                    },
                )
            )
        mock_service.get_demographics.assert_called_once_with(
            "acme", "2025-01-01", "2025-01-31", "age", "campaign"
        )

    def test_placements_defaults_breakdown_and_level(self, mock_service, performance_response):
        mock_service.get_placements.return_value = performance_response
        with _inject_service(mock_service):
            _run(
                server.call_tool(
                    "meta_get_placements",
                    {"start_date": "2025-01-01", "end_date": "2025-01-31"},
                )
            )
        mock_service.get_placements.assert_called_once_with(
            None, "2025-01-01", "2025-01-31", "publisher_platform", "account"
        )

    def test_compare_periods_passes_prior_window(self, mock_service, accounts_response):
        mock_service.compare_periods.return_value = accounts_response
        with _inject_service(mock_service):
            _run(
                server.call_tool(
                    "meta_compare_periods",
                    {
                        "start_date": "2025-02-01",
                        "end_date": "2025-02-28",
                        "prior_start_date": "2025-01-01",
                        "prior_end_date": "2025-01-28",
                    },
                )
            )
        mock_service.compare_periods.assert_called_once_with(
            None, "2025-02-01", "2025-02-28", "2025-01-01", "2025-01-28"
        )


class TestCallToolErrors:
    def test_unknown_tool(self, mock_service):
        with _inject_service(mock_service):
            result = _run(server.call_tool("not_a_real_tool", {}))
        assert json.loads(result[0].text)["error"]["code"] == "UNKNOWN_TOOL"

    def test_service_error_envelope(self, mock_service):
        mock_service.list_accounts.side_effect = MetaAdsServiceError(
            "CONFIG_ERROR", "no accounts", http_status=500
        )
        with _inject_service(mock_service):
            result = _run(server.call_tool("meta_list_accounts", {}))
        assert json.loads(result[0].text)["error"]["code"] == "CONFIG_ERROR"

    def test_unexpected_exception_is_redacted(self, mock_service):
        mock_service.list_accounts.side_effect = RuntimeError("token EAAG_secret leaked")
        with _inject_service(mock_service):
            result = _run(server.call_tool("meta_list_accounts", {}))
        text = result[0].text
        assert json.loads(text)["error"]["code"] == "INTERNAL_ERROR"
        assert "EAAG_secret" not in text

    def test_missing_start_date(self, mock_service):
        with _inject_service(mock_service):
            result = _run(server.call_tool("meta_get_account_totals", {"end_date": "2025-01-31"}))
        assert json.loads(result[0].text)["error"]["code"] == "INVALID_ARGUMENT"
        mock_service.get_account_totals.assert_not_called()

    def test_uninitialized_service(self):
        with patch.object(server, "_service", None):
            result = _run(server.call_tool("meta_list_accounts", {}))
        assert json.loads(result[0].text)["error"]["code"] == "INTERNAL_ERROR"


class TestNoTokenLeakInMCPErrors:
    def test_error_envelope_has_no_token_pattern(self, mock_service):
        token_pattern = re.compile(r"EAA[A-Za-z0-9]+")
        mock_service.list_accounts.side_effect = MetaAdsServiceError(
            "INVALID_TOKEN", "Invalid OAuth token", http_status=401
        )
        with _inject_service(mock_service):
            result = _run(server.call_tool("meta_list_accounts", {}))
        assert not token_pattern.search(result[0].text)
