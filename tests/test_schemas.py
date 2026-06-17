"""Tests for the HTTP-free internal models and their JSON serialization."""

from __future__ import annotations

from meta_ads.schemas import (
    BudgetPacingRow,
    PerformanceMetrics,
    PerformanceRow,
    PeriodComparisonRow,
    ReportPeriod,
    ResponseMeta,
    ServiceResponse,
    TimeSeriesPoint,
)


def _metrics() -> PerformanceMetrics:
    return PerformanceMetrics(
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


def test_report_period_to_dict() -> None:
    assert ReportPeriod("2025-01-01", "2025-01-31").to_dict() == {
        "start_date": "2025-01-01",
        "end_date": "2025-01-31",
    }


def test_performance_row_flattens_metric_block() -> None:
    row = PerformanceRow(level="campaign", id="C1", name="Promo", metrics=_metrics())
    d = row.to_dict()
    assert d["level"] == "campaign"
    assert d["id"] == "C1"
    assert d["name"] == "Promo"
    # The metric block is flattened into the row.
    assert d["impressions"] == 1000.0
    assert d["roas"] == 20.0


def test_budget_pacing_row_to_dict() -> None:
    row = BudgetPacingRow(
        level="campaign",
        id="C1",
        name="Promo",
        status="ACTIVE",
        daily_budget=100.0,
        lifetime_budget=None,
        spend=40.0,
        utilization=0.4,
    )
    assert row.to_dict()["utilization"] == 0.4


def test_time_series_point_flattens_metric_block() -> None:
    point = TimeSeriesPoint(date_start="2025-01-01", date_stop="2025-01-01", metrics=_metrics())
    d = point.to_dict()
    assert d["date_start"] == "2025-01-01"
    assert d["spend"] == 25.0


def test_period_comparison_row_to_dict() -> None:
    row = PeriodComparisonRow(
        metric="spend", current=150.0, prior=100.0, absolute_delta=50.0, percent_delta=0.5
    )
    assert row.to_dict() == {
        "metric": "spend",
        "current": 150.0,
        "prior": 100.0,
        "absolute_delta": 50.0,
        "percent_delta": 0.5,
    }


def test_service_response_envelope() -> None:
    meta = ResponseMeta(
        account="acme",
        period=ReportPeriod("2025-01-01", "2025-01-31"),
        graph_version="v23.0",
        attribution_basis="ads_manager_default",
        currency="USD",
        latency_ms=120.0,
    )
    resp = ServiceResponse(data={"rows": []}, metadata=meta, warnings=("note",))
    d = resp.to_dict()
    assert d["data"] == {"rows": []}
    assert d["metadata"]["account"] == "acme"
    assert d["metadata"]["currency"] == "USD"
    assert d["warnings"] == ["note"]


def test_response_meta_defaults() -> None:
    meta = ResponseMeta(account=None, period=None, graph_version="v23.0")
    d = meta.to_dict()
    assert d["attribution_basis"] is None
    assert d["currency"] is None
    assert d["latency_ms"] is None
    assert d["period"] is None
