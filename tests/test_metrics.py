"""Tests for Insights field selection and derived-metric math."""

from __future__ import annotations

from meta_ads import metrics


def test_to_float_handles_strings_and_missing() -> None:
    assert metrics.to_float("12.5") == 12.5
    assert metrics.to_float(3) == 3.0
    assert metrics.to_float(None) == 0.0
    assert metrics.to_float("not-a-number") == 0.0


def test_safe_rate_guards_zero_denominator() -> None:
    assert metrics.safe_rate(1, 0) is None
    assert metrics.safe_rate(1, 4) == 0.25


def test_insights_fields_include_identity_for_campaign() -> None:
    fields = metrics.insights_fields("campaign")
    assert fields[0:2] == ["campaign_id", "campaign_name"]
    assert metrics.IMPRESSIONS in fields
    assert metrics.ACTIONS in fields


def test_insights_fields_account_level_has_no_identity() -> None:
    fields = metrics.insights_fields("account")
    assert "campaign_id" not in fields
    assert metrics.SPEND in fields
    assert metrics.identity_fields("account") is None


def test_extract_action_value_sums_matching_action() -> None:
    actions = [
        {"action_type": "offsite_conversion.fb_pixel_purchase", "value": "3"},
        {"action_type": "link_click", "value": "10"},
        {"action_type": "offsite_conversion.fb_pixel_purchase", "value": "2"},
    ]
    assert metrics.extract_action_value(actions, "offsite_conversion.fb_pixel_purchase") == 5.0


def test_extract_action_value_zero_when_no_action_configured() -> None:
    actions = [{"action_type": "purchase", "value": "3"}]
    assert metrics.extract_action_value(actions, None) == 0.0
    assert metrics.extract_action_value(None, "purchase") == 0.0


def test_build_performance_metrics_computes_derived() -> None:
    raw = {
        "impressions": "1000",
        "clicks": "50",
        "spend": "25.00",
        "reach": "800",
        "actions": [{"action_type": "lead", "value": "10"}],
        "action_values": [{"action_type": "lead", "value": "500"}],
    }
    m = metrics.build_performance_metrics(raw, "lead")
    assert m.impressions == 1000.0
    assert m.clicks == 50.0
    assert m.spend == 25.0
    assert m.ctr == 0.05  # 50 / 1000
    assert m.cpc == 0.5  # 25 / 50
    assert m.cpm == 25.0  # 25 / 1000 * 1000
    assert m.frequency == 1.25  # 1000 / 800
    assert m.conversions == 10.0
    assert m.conversion_value == 500.0
    assert m.cvr == 0.2  # 10 / 50
    assert m.cac == 2.5  # 25 / 10
    assert m.roas == 20.0  # 500 / 25


def test_build_performance_metrics_undefined_rates_when_zero() -> None:
    raw = {"impressions": "0", "clicks": "0", "spend": "0", "reach": "0"}
    m = metrics.build_performance_metrics(raw, None)
    assert m.ctr is None
    assert m.cpc is None
    assert m.cpm is None
    assert m.frequency is None
    assert m.cvr is None
    assert m.cac is None
    assert m.roas is None
    assert m.conversions == 0.0


def test_aggregate_rows_sums_additive_and_recomputes_rates() -> None:
    rows = [
        {
            "impressions": "1000",
            "clicks": "50",
            "spend": "25",
            "reach": "800",
            "actions": [{"action_type": "lead", "value": "10"}],
            "action_values": [{"action_type": "lead", "value": "500"}],
        },
        {
            "impressions": "2000",
            "clicks": "100",
            "spend": "75",
            "reach": "1500",
            "actions": [{"action_type": "lead", "value": "20"}],
            "action_values": [{"action_type": "lead", "value": "1500"}],
        },
    ]
    m = metrics.aggregate_rows(rows, "lead")
    assert m.impressions == 3000.0
    assert m.clicks == 150.0
    assert m.spend == 100.0
    assert m.conversions == 30.0
    assert m.conversion_value == 2000.0
    assert m.reach == 1500.0  # max, not sum (reach is not additive)
    assert m.ctr == 0.05  # 150 / 3000
    assert m.roas == 20.0  # 2000 / 100


def test_percent_delta() -> None:
    assert metrics.percent_delta(150, 100) == 0.5
    assert metrics.percent_delta(50, 100) == -0.5
    assert metrics.percent_delta(10, 0) is None


def test_breakdown_keys_splits_dimensions() -> None:
    assert metrics.breakdown_keys("age") == ["age"]
    assert metrics.breakdown_keys("age,gender") == ["age", "gender"]
    assert metrics.breakdown_keys("publisher_platform,platform_position") == [
        "publisher_platform",
        "platform_position",
    ]
