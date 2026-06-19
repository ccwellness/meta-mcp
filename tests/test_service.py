"""Tests for MetaAdsService orchestration: metric math, pacing, PoP, and account resolution."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from meta_ads.errors import MetaAdsServiceError
from meta_ads.service import MetaAdsService


class FakeClient:
    """A stub MetaClient that records calls and returns programmable rows by path/params."""

    def __init__(
        self,
        handler: Callable[[str, dict | None], list[dict]] | None = None,
        async_handler: Callable[[str, dict], list[dict]] | None = None,
    ) -> None:
        self._handler = handler or (lambda path, params: [])
        self._async_handler = async_handler
        self.paginated_calls: list[tuple[str, dict | None]] = []
        self.async_calls: list[tuple[str, dict]] = []

    def get_paginated(self, token: str, path: str, params: dict | None = None) -> list[dict]:
        self.paginated_calls.append((path, params))
        return self._handler(path, params)

    def run_insights_async(self, token: str, path: str, params: dict) -> list[dict]:
        self.async_calls.append((path, params))
        if self._async_handler is not None:
            return self._async_handler(path, params)
        return self._handler(path, params)


def _service(registry, cfg, **kwargs: Any) -> MetaAdsService:
    return MetaAdsService(FakeClient(**kwargs), registry, cfg)


def _campaign_row(cid: str, name: str, spend: str, conv: str, value: str) -> dict:
    return {
        "campaign_id": cid,
        "campaign_name": name,
        "impressions": "1000",
        "clicks": "50",
        "spend": spend,
        "reach": "800",
        "actions": [{"action_type": "offsite_conversion.fb_pixel_purchase", "value": conv}],
        "action_values": [{"action_type": "offsite_conversion.fb_pixel_purchase", "value": value}],
        "account_currency": "USD",
    }


# -- list_accounts -----------------------------------------------------------


def test_list_accounts_returns_labels_only(multi_account_registry, fake_cfg) -> None:
    svc = _service(multi_account_registry, fake_cfg)
    resp = svc.list_accounts().to_dict()
    assert resp["data"]["accounts"] == [
        {"name": "acme", "label": "Acme Storefront"},
        {"name": "beta", "label": "Beta Shop"},
    ]
    assert resp["metadata"]["graph_version"] == "v23.0"


# -- get_campaign_performance ------------------------------------------------


def test_campaign_performance_shapes_rows_and_metrics(single_account_registry, fake_cfg) -> None:
    rows = [_campaign_row("C1", "Promo", "25", "10", "500")]
    svc = _service(single_account_registry, fake_cfg, handler=lambda path, params: rows)
    resp = svc.get_campaign_performance("acme", "2025-01-01", "2025-01-31")
    out = resp.to_dict()
    assert out["data"]["row_count"] == 1
    row = out["data"]["rows"][0]
    assert row["level"] == "campaign"
    assert row["id"] == "C1"
    assert row["ctr"] == 0.05
    assert row["roas"] == 20.0
    assert out["metadata"]["currency"] == "USD"
    assert out["metadata"]["attribution_basis"] == "ads_manager_default"
    assert out["warnings"]  # attribution note present


def test_campaign_performance_filters_by_campaign(single_account_registry, fake_cfg) -> None:
    rows = [
        _campaign_row("C1", "One", "25", "10", "500"),
        _campaign_row("C2", "Two", "50", "20", "900"),
    ]
    svc = _service(single_account_registry, fake_cfg, handler=lambda path, params: rows)
    resp = svc.get_campaign_performance("acme", "2025-01-01", "2025-01-31", campaign="C2")
    data = resp.to_dict()["data"]
    assert data["row_count"] == 1
    assert data["rows"][0]["id"] == "C2"


def test_campaign_performance_uses_sync_for_short_campaign_query(
    single_account_registry, fake_cfg
) -> None:
    fake = FakeClient(handler=lambda path, params: [])
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    svc.get_campaign_performance("acme", "2025-01-01", "2025-01-15")
    assert len(fake.paginated_calls) == 1
    assert fake.async_calls == []


def test_campaign_performance_rejects_bad_level(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg)
    with pytest.raises(MetaAdsServiceError) as exc:
        svc.get_campaign_performance("acme", "2025-01-01", "2025-01-31", level="bogus")
    assert exc.value.code == "INVALID_ARGUMENT"


def test_campaign_performance_rejects_inverted_dates(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg)
    with pytest.raises(MetaAdsServiceError) as exc:
        svc.get_campaign_performance("acme", "2025-02-01", "2025-01-01")
    assert exc.value.code == "INVALID_ARGUMENT"


def test_drilldown_level_routes_through_async(single_account_registry, fake_cfg) -> None:
    ad_rows = [
        {
            "ad_id": "A1",
            "ad_name": "Creative",
            "impressions": "100",
            "clicks": "5",
            "spend": "2",
            "reach": "90",
        }
    ]
    fake = FakeClient(async_handler=lambda path, params: ad_rows)
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    resp = svc.get_campaign_performance("acme", "2025-01-01", "2025-01-15", level="ad")
    assert len(fake.async_calls) == 1
    assert resp.to_dict()["data"]["rows"][0]["id"] == "A1"


def _ad_perf_row(ad_id: str) -> dict:
    return {
        "ad_id": ad_id,
        "ad_name": "Creative",
        "impressions": "100",
        "clicks": "5",
        "spend": "2",
        "reach": "90",
    }


def test_ad_level_enriches_rows_with_creative(single_account_registry, fake_cfg) -> None:
    creatives = [
        {
            "id": "A1",
            "creative": {
                "thumbnail_url": "https://img.example/thumb.jpg",
                "instagram_permalink_url": "https://www.instagram.com/p/abc/",
            },
        }
    ]

    def handler(path: str, params: dict | None) -> list[dict]:
        return creatives if path.endswith("/ads") else []

    fake = FakeClient(handler=handler, async_handler=lambda path, params: [_ad_perf_row("A1")])
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    row = svc.get_campaign_performance("acme", "2025-01-01", "2025-01-15", level="ad").to_dict()[
        "data"
    ]["rows"][0]
    assert row["thumbnail_url"] == "https://img.example/thumb.jpg"
    assert row["permalink"] == "https://www.instagram.com/p/abc/"


def test_ad_creative_permalink_falls_back_to_facebook(single_account_registry, fake_cfg) -> None:
    creatives = [{"id": "A1", "creative": {"effective_object_story_id": "100_200"}}]

    def handler(path: str, params: dict | None) -> list[dict]:
        return creatives if path.endswith("/ads") else []

    fake = FakeClient(handler=handler, async_handler=lambda path, params: [_ad_perf_row("A1")])
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    row = svc.get_campaign_performance("acme", "2025-01-01", "2025-01-15", level="ad").to_dict()[
        "data"
    ]["rows"][0]
    assert row["permalink"] == "https://www.facebook.com/100_200"
    assert row["thumbnail_url"] is None


def test_campaign_level_is_not_enriched_with_creative(single_account_registry, fake_cfg) -> None:
    rows = [_campaign_row("C1", "Promo", "25", "10", "500")]
    fake = FakeClient(handler=lambda path, params: rows)
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    out = svc.get_campaign_performance("acme", "2025-01-01", "2025-01-31").to_dict()["data"]
    assert "thumbnail_url" not in out["rows"][0]
    assert "permalink" not in out["rows"][0]
    # No ad-object call is made for non-ad levels.
    assert not any(path.endswith("/ads") for path, _ in fake.paginated_calls)


# -- get_account_totals ------------------------------------------------------


def test_account_totals_rolls_up(single_account_registry, fake_cfg) -> None:
    account_row = {
        "impressions": "3000",
        "clicks": "150",
        "spend": "100",
        "reach": "2500",
        "actions": [{"action_type": "offsite_conversion.fb_pixel_purchase", "value": "30"}],
        "action_values": [{"action_type": "offsite_conversion.fb_pixel_purchase", "value": "2000"}],
        "account_currency": "USD",
    }
    svc = _service(single_account_registry, fake_cfg, handler=lambda path, params: [account_row])
    data = svc.get_account_totals("acme", "2025-01-01", "2025-01-31").to_dict()["data"]
    assert data["level"] == "account"
    assert data["id"] is None
    assert data["spend"] == 100.0
    assert data["roas"] == 20.0


def test_account_totals_zero_volume_returns_zeros(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg, handler=lambda path, params: [])
    data = svc.get_account_totals("acme", "2025-01-01", "2025-01-31").to_dict()["data"]
    assert data["spend"] == 0.0
    assert data["roas"] is None


# -- get_budgets -------------------------------------------------------------


def test_budgets_join_spend_for_pacing(single_account_registry, fake_cfg) -> None:
    def handler(path: str, params: dict | None) -> list[dict]:
        if path.endswith("/campaigns"):
            return [
                {"id": "C1", "name": "Promo", "status": "ACTIVE", "daily_budget": "5000"},
                {"id": "C2", "name": "Evergreen", "status": "ACTIVE", "lifetime_budget": "100000"},
            ]
        if path.endswith("/insights"):
            return [
                {"campaign_id": "C1", "spend": "20"},
                {"campaign_id": "C2", "spend": "250"},
            ]
        return []

    svc = _service(single_account_registry, fake_cfg, handler=handler)
    rows = svc.get_budgets("acme", "2025-01-01", "2025-01-31").to_dict()["data"]["rows"]
    by_id = {r["id"]: r for r in rows}
    assert by_id["C1"]["daily_budget"] == 50.0  # 5000 minor units
    assert by_id["C1"]["utilization"] == 0.4  # 20 / 50
    assert by_id["C2"]["lifetime_budget"] == 1000.0
    assert by_id["C2"]["utilization"] == 0.25  # 250 / 1000


def test_budgets_rejects_account_level(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg)
    with pytest.raises(MetaAdsServiceError) as exc:
        svc.get_budgets("acme", "2025-01-01", "2025-01-31", level="account")
    assert exc.value.code == "INVALID_ARGUMENT"


# -- get_performance_over_time -----------------------------------------------


def test_over_time_returns_sorted_points(single_account_registry, fake_cfg) -> None:
    rows = [
        {
            "date_start": "2025-01-02",
            "date_stop": "2025-01-02",
            "spend": "20",
            "impressions": "200",
        },
        {
            "date_start": "2025-01-01",
            "date_stop": "2025-01-01",
            "spend": "10",
            "impressions": "100",
        },
    ]
    svc = _service(single_account_registry, fake_cfg, handler=lambda path, params: rows)
    data = svc.get_performance_over_time("acme", "2025-01-01", "2025-01-02").to_dict()["data"]
    assert data["interval"] == "daily"
    assert [p["date_start"] for p in data["points"]] == ["2025-01-01", "2025-01-02"]
    assert data["points"][0]["spend"] == 10.0


def test_over_time_rejects_bad_interval(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg)
    with pytest.raises(MetaAdsServiceError) as exc:
        svc.get_performance_over_time("acme", "2025-01-01", "2025-01-31", interval="yearly")
    assert exc.value.code == "INVALID_ARGUMENT"


# -- compare_periods ---------------------------------------------------------


def _spend_by_period(current_spend: str, prior_spend: str):
    def handler(path: str, params: dict | None) -> list[dict]:
        since = json.loads(params["time_range"])["since"] if params else ""
        spend = current_spend if since == "2025-02-01" else prior_spend
        return [{"spend": spend, "impressions": "1000", "clicks": "50", "reach": "800"}]

    return handler


def test_compare_periods_auto_prior_window(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg, handler=_spend_by_period("100", "80"))
    out = svc.compare_periods("acme", "2025-02-01", "2025-02-28").to_dict()
    data = out["data"]
    # Prior window is the equal-length window ending the day before the current start.
    assert data["prior_period"]["end_date"] == "2025-01-31"
    spend = next(c for c in data["comparisons"] if c["metric"] == "spend")
    assert spend["current"] == 100.0
    assert spend["prior"] == 80.0
    assert spend["absolute_delta"] == 20.0
    assert spend["percent_delta"] == 0.25


def test_compare_periods_explicit_prior(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg, handler=_spend_by_period("100", "80"))
    out = svc.compare_periods(
        "acme", "2025-02-01", "2025-02-28", "2024-02-01", "2024-02-28"
    ).to_dict()
    assert out["data"]["prior_period"] == {"start_date": "2024-02-01", "end_date": "2024-02-28"}


def test_compare_periods_partial_prior_is_rejected(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg)
    with pytest.raises(MetaAdsServiceError) as exc:
        svc.compare_periods("acme", "2025-02-01", "2025-02-28", prior_start_date="2024-02-01")
    assert exc.value.code == "INVALID_ARGUMENT"


# -- breakdowns (demographics / placements / geography) ----------------------


def _breakdown_row(dims: dict[str, str], spend: str, conv: str, value: str) -> dict:
    return {
        **dims,
        "impressions": "1000",
        "clicks": "50",
        "spend": spend,
        "reach": "800",
        "actions": [{"action_type": "offsite_conversion.fb_pixel_purchase", "value": conv}],
        "action_values": [{"action_type": "offsite_conversion.fb_pixel_purchase", "value": value}],
        "account_currency": "USD",
    }


def test_demographics_shapes_dimensions_and_passes_breakdown(
    single_account_registry, fake_cfg
) -> None:
    rows = [
        _breakdown_row({"age": "25-34", "gender": "female"}, "25", "10", "500"),
        _breakdown_row({"age": "35-44", "gender": "male"}, "50", "5", "300"),
    ]
    fake = FakeClient(handler=lambda path, params: rows)
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    out = svc.get_demographics("acme", "2025-01-01", "2025-01-31").to_dict()
    data = out["data"]
    assert data["breakdown"] == "age,gender"
    assert data["level"] == "account"
    assert data["row_count"] == 2
    first = data["rows"][0]
    assert first["age"] == "25-34"
    assert first["gender"] == "female"
    assert first["roas"] == 20.0  # 500 / 25
    # The breakdowns param is forwarded to the Insights call.
    assert fake.paginated_calls[0][1]["breakdowns"] == "age,gender"


def test_placements_single_dimension(single_account_registry, fake_cfg) -> None:
    rows = [_breakdown_row({"publisher_platform": "instagram"}, "40", "8", "800")]
    fake = FakeClient(handler=lambda path, params: rows)
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    out = svc.get_placements(
        "acme", "2025-01-01", "2025-01-31", breakdown="publisher_platform"
    ).to_dict()
    assert out["data"]["rows"][0]["publisher_platform"] == "instagram"
    assert fake.paginated_calls[0][1]["breakdowns"] == "publisher_platform"


def test_geography_default_breakdown_is_country(single_account_registry, fake_cfg) -> None:
    rows = [_breakdown_row({"country": "US"}, "30", "6", "600")]
    fake = FakeClient(handler=lambda path, params: rows)
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    out = svc.get_geography("acme", "2025-01-01", "2025-01-31").to_dict()
    assert out["data"]["breakdown"] == "country"
    assert out["data"]["rows"][0]["country"] == "US"


def test_breakdown_rejects_unsupported_value(single_account_registry, fake_cfg) -> None:
    svc = _service(single_account_registry, fake_cfg)
    with pytest.raises(MetaAdsServiceError) as exc:
        svc.get_demographics("acme", "2025-01-01", "2025-01-31", breakdown="country")
    assert exc.value.code == "INVALID_ARGUMENT"


def test_breakdown_at_ad_level_routes_through_async(single_account_registry, fake_cfg) -> None:
    ad_rows = [
        {
            "ad_id": "A1",
            "ad_name": "Creative",
            "age": "25-34",
            "gender": "female",
            "impressions": "100",
            "clicks": "5",
            "spend": "2",
            "reach": "90",
        }
    ]
    fake = FakeClient(async_handler=lambda path, params: ad_rows)
    svc = MetaAdsService(fake, single_account_registry, fake_cfg)
    out = svc.get_demographics(
        "acme", "2025-01-01", "2025-01-15", breakdown="age,gender", level="ad"
    ).to_dict()
    assert len(fake.async_calls) == 1
    row = out["data"]["rows"][0]
    assert row["id"] == "A1"
    assert row["age"] == "25-34"


# -- account resolution ------------------------------------------------------


def test_unknown_account_is_rejected(multi_account_registry, fake_cfg) -> None:
    svc = _service(multi_account_registry, fake_cfg)
    with pytest.raises(MetaAdsServiceError) as exc:
        svc.get_account_totals("ghost", "2025-01-01", "2025-01-31")
    assert exc.value.code == "UNKNOWN_ACCOUNT"
