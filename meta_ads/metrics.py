"""Single source of truth for Meta Insights field names and derived-metric definitions.

No httpx, no transport details — only ``schemas`` (to build the typed metric block). This is
the only place the Ads Insights field strings are written, so the service references these
constants rather than magic strings. The derived-metric helpers encode the Ads Manager
definitions once so both transports compute identical numbers (Key Business Rules, BR-2).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from meta_ads.schemas import PerformanceMetrics

# --- Ads Insights field keys -------------------------------------------------
# The raw fields we request and the keys Meta returns them under. Kept as constants so a Meta
# rename is a one-line change, not a codebase-wide find/replace.
IMPRESSIONS = "impressions"
CLICKS = "clicks"
SPEND = "spend"
REACH = "reach"
FREQUENCY = "frequency"
ACTIONS = "actions"
ACTION_VALUES = "action_values"
ACCOUNT_CURRENCY = "account_currency"
DATE_START = "date_start"
DATE_STOP = "date_stop"

# Identity field keys, by reporting level. Meta returns these only when the matching ``level``
# is requested. ``account`` carries no entity id/name (the account is named in the metadata).
_IDENTITY_FIELDS: dict[str, tuple[str, str] | None] = {
    "account": None,
    "campaign": ("campaign_id", "campaign_name"),
    "adset": ("adset_id", "adset_name"),
    "ad": ("ad_id", "ad_name"),
}

# The metric fields requested for every performance call. We compute CTR/CPC/CPM ourselves from
# raw counts (rather than trusting Meta's pre-rounded ctr/cpc/cpm) so derived metrics reconcile
# exactly with the Ads Manager definitions in this module.
_METRIC_FIELDS: tuple[str, ...] = (
    IMPRESSIONS,
    CLICKS,
    SPEND,
    REACH,
    FREQUENCY,
    ACTIONS,
    ACTION_VALUES,
    ACCOUNT_CURRENCY,
)

VALID_LEVELS: frozenset[str] = frozenset(_IDENTITY_FIELDS)

# --- Breakdown dimension keys ------------------------------------------------
# Delivery breakdowns split each Insights row by a dimension. Meta returns the dimension as an
# extra top-level row key (e.g. ``row["age"]``), exactly like an identity field, and still
# splits ``actions``/``action_values`` per bucket so conversions/ROAS are computed per row with
# no change to ``build_performance_metrics``. The breakdown dimension is requested via the
# ``breakdowns`` query parameter (not ``fields``).
AGE = "age"
GENDER = "gender"
PUBLISHER_PLATFORM = "publisher_platform"
PLATFORM_POSITION = "platform_position"
IMPRESSION_DEVICE = "impression_device"
COUNTRY = "country"
REGION = "region"

# Curated allowed breakdown values per tool. Only combinations verified valid against the live
# Insights edge *with conversion (action) data* are exposed; any other Meta would reject is not
# offered. NOTE: standalone ``platform_position`` is intentionally absent — Meta rejects it
# alongside the action_type breakdown our conversion fields carry ((#100) invalid combination);
# position is obtained via the ``publisher_platform,platform_position`` pairing instead.
DEMOGRAPHIC_BREAKDOWNS: frozenset[str] = frozenset({AGE, GENDER, "age,gender"})
PLACEMENT_BREAKDOWNS: frozenset[str] = frozenset(
    {
        PUBLISHER_PLATFORM,
        IMPRESSION_DEVICE,
        "publisher_platform,platform_position",
    }
)
GEOGRAPHY_BREAKDOWNS: frozenset[str] = frozenset({COUNTRY, REGION})


def breakdown_keys(breakdown: str) -> list[str]:
    """Return the ordered dimension keys to read off each row for a breakdown value.

    A breakdown value is one or more comma-joined dimensions (e.g. ``"age,gender"``); Meta
    returns each as a separate top-level row key, so a caller reads ``row[k]`` for each key.
    """
    return breakdown.split(",")


# The figures mirror Ads Manager's default attribution presentation (per Meta's 2025-06-10
# change, ``use_unified_attribution_setting``/``action_report_time`` are disregarded). Recorded
# in response metadata and surfaced as a warning so a reader knows the attribution basis.
ATTRIBUTION_BASIS = "ads_manager_default"
ATTRIBUTION_NOTE = (
    "Figures reflect the Ads Manager default attribution setting; conversions are attributed to "
    "the account's configured conversion action and may differ from other attribution windows."
)


def insights_fields(level: str) -> list[str]:
    """Return the Insights ``fields`` list for a level: identity fields then the metric block."""
    identity = _IDENTITY_FIELDS.get(level)
    fields = list(identity) if identity else []
    fields.extend(_METRIC_FIELDS)
    return fields


def identity_fields(level: str) -> tuple[str, str] | None:
    """Return the ``(id_field, name_field)`` pair for a level, or None for account level."""
    return _IDENTITY_FIELDS.get(level)


def to_float(raw: object) -> float:
    """Coerce a Meta field (string or number, possibly absent) to a float, defaulting to 0.0."""
    if isinstance(raw, bool):
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        try:
            return float(raw)
        except ValueError:
            return 0.0
    return 0.0


def safe_rate(numerator: float, denominator: float, *, digits: int = 4) -> float | None:
    """Return ``numerator / denominator`` rounded, or None when the denominator is 0.

    A zero denominator makes the rate undefined (no clicks/impressions/spend), so the caller
    reports ``None`` ("n/a") rather than a misleading ``0.0`` (CS-016).
    """
    if denominator == 0:
        return None
    return round(numerator / denominator, digits)


def extract_action_value(rows: object, action_type: str | None) -> float:
    """Sum the ``value`` of the configured ``action_type`` within an actions/values array.

    Meta returns ``actions`` and ``action_values`` as lists of ``{"action_type", "value"}``
    objects. Returns 0.0 when no conversion action is configured or the action is absent, so an
    account without a conversion action reports zero conversions rather than erroring.
    """
    if action_type is None or not isinstance(rows, Iterable):
        return 0.0
    total = 0.0
    for row in rows:
        if isinstance(row, dict) and row.get("action_type") == action_type:
            total += to_float(row.get("value"))
    return total


def build_performance_metrics(
    raw: dict,
    conversion_action: str | None,
) -> PerformanceMetrics:
    """Build a typed metric block from one Insights row, computing all derived rates.

    Conversions and conversion value are summed from the row's ``actions``/``action_values`` for
    the account's configured conversion action. CTR/CPC/CPM/CVR/CAC/ROAS follow the Ads Manager
    definitions; each is ``None`` when its denominator is zero.
    """
    impressions = to_float(raw.get(IMPRESSIONS))
    clicks = to_float(raw.get(CLICKS))
    spend = to_float(raw.get(SPEND))
    reach = to_float(raw.get(REACH))
    conversions = extract_action_value(raw.get(ACTIONS), conversion_action)
    conversion_value = extract_action_value(raw.get(ACTION_VALUES), conversion_action)
    return PerformanceMetrics(
        impressions=impressions,
        clicks=clicks,
        spend=round(spend, 4),
        reach=reach,
        frequency=safe_rate(impressions, reach),
        ctr=safe_rate(clicks, impressions),
        cpc=safe_rate(spend, clicks),
        cpm=safe_rate(spend * 1000, impressions, digits=2),
        conversions=conversions,
        cvr=safe_rate(conversions, clicks),
        cac=safe_rate(spend, conversions),
        conversion_value=round(conversion_value, 4),
        roas=safe_rate(conversion_value, spend),
    )


def aggregate_rows(rows: Sequence[dict], conversion_action: str | None) -> PerformanceMetrics:
    """Roll a set of Insights rows up into a single account-level metric block (BR-3).

    Spend, clicks, impressions, conversions, and conversion value are additive and summed across
    rows; reach is *not* additive (it would double-count people seen in multiple rows), so the
    rolled-up reach is reported as the max observed row reach as a conservative lower bound, and
    frequency is then recomputed. Derived rates are recomputed from the summed counts.
    """
    impressions = sum(to_float(r.get(IMPRESSIONS)) for r in rows)
    clicks = sum(to_float(r.get(CLICKS)) for r in rows)
    spend = sum(to_float(r.get(SPEND)) for r in rows)
    reach = max((to_float(r.get(REACH)) for r in rows), default=0.0)
    conversions = sum(extract_action_value(r.get(ACTIONS), conversion_action) for r in rows)
    conversion_value = sum(
        extract_action_value(r.get(ACTION_VALUES), conversion_action) for r in rows
    )
    return PerformanceMetrics(
        impressions=impressions,
        clicks=clicks,
        spend=round(spend, 4),
        reach=reach,
        frequency=safe_rate(impressions, reach),
        ctr=safe_rate(clicks, impressions),
        cpc=safe_rate(spend, clicks),
        cpm=safe_rate(spend * 1000, impressions, digits=2),
        conversions=conversions,
        cvr=safe_rate(conversions, clicks),
        cac=safe_rate(spend, conversions),
        conversion_value=round(conversion_value, 4),
        roas=safe_rate(conversion_value, spend),
    )


def percent_delta(current: float, prior: float) -> float | None:
    """Return the relative change ``(current - prior) / prior`` rounded, or None when prior is 0."""
    return safe_rate(current - prior, prior)
