"""Interface-agnostic Meta Ads orchestration — the single owner of all client interaction.

``MetaAdsService`` is the one code path that resolves an account name to a credential, builds a
Marketing API request, calls the client, computes derived metrics, and returns a
``ServiceResponse`` (or raises a ``MetaAdsServiceError``). Both the MCP and REST adapters call
into this layer unchanged, which is what makes their data identical by construction (AC-2). It
owns metric math and the sync-vs-async decision, but has no knowledge of httpx or Graph
transport shapes beyond the plain dicts the client returns.
"""

from __future__ import annotations

import json
import time
from datetime import date, timedelta
from typing import TYPE_CHECKING

import structlog

from meta_ads import metrics
from meta_ads.errors import MetaAdsServiceError
from meta_ads.schemas import (
    BreakdownRow,
    BudgetPacingRow,
    PerformanceMetrics,
    PerformanceRow,
    PeriodComparisonRow,
    ReportPeriod,
    ResponseMeta,
    ServiceResponse,
    TimeSeriesPoint,
)

if TYPE_CHECKING:
    from meta_ads.client import MetaClient
    from meta_ads.config import Config
    from meta_ads.registry import AccountConfig, AccountRegistry

log = structlog.get_logger(__name__)

# Marketing API edges, relative to ``/{graph_version}`` (the account id already carries ``act_``).
_INSIGHTS_EDGE = "insights"
_CAMPAIGNS_EDGE = "campaigns"
_ADSETS_EDGE = "adsets"
_ADS_EDGE = "ads"

# Creative link fields read from the ad object to enrich ad-level performance rows.
# ``thumbnail_url`` is a direct image; the permalink is derived from ``instagram_permalink_url``
# (preferred) or built from ``effective_object_story_id``. ``thumbnail_width/height`` size it.
_AD_CREATIVE_FIELDS = "id,creative{thumbnail_url,instagram_permalink_url,effective_object_story_id}"
_AD_THUMBNAIL_SIZE = 400

# Structure fields read for budget/pacing (budgets live on the objects, not the Insights edge).
_BUDGET_FIELDS = ("id", "name", "status", "daily_budget", "lifetime_budget")

# ``time_increment`` values for the supported over-time intervals. Meta accepts an integer
# number of days or the literal ``monthly``; ``daily`` = 1 day, ``weekly`` = 7 days.
_INTERVAL_INCREMENTS: dict[str, str] = {"daily": "1", "weekly": "7", "monthly": "monthly"}

# Budget objects (and the structure edge that exposes them) are keyed by level.
_BUDGET_EDGES: dict[str, str] = {"campaign": _CAMPAIGNS_EDGE, "adset": _ADSETS_EDGE}

# The metrics compared period-over-period, in report order. Additive counts/spend are always
# present; derived rates are compared only when defined in both periods.
_COMPARISON_METRICS: tuple[str, ...] = (
    "spend",
    "impressions",
    "clicks",
    "reach",
    "conversions",
    "conversion_value",
    "ctr",
    "cpc",
    "cpm",
    "cvr",
    "cac",
    "roas",
)

# Meta caps a single Insights query at 37 months; reject wider ranges up front for a clean error.
_MAX_PERIOD_DAYS = 1110
# Above this span (or for ad-set/ad level), route through an asynchronous Insights job, which
# Meta requires for large pulls. ~3 months of daily data is comfortably synchronous.
_ASYNC_SPAN_DAYS = 92
# Page size requested per Insights call.
_INSIGHTS_LIMIT = 500
# Meta budgets are integer minor units (e.g. cents) as strings; scale to the major currency unit.
_MINOR_UNIT_DIVISOR = 100.0
_BUDGET_MINOR_UNIT_NOTE = (
    "Budgets are converted from Meta's minor currency units assuming 2 decimal places; "
    "utilization is period spend over the active (lifetime, else daily) budget."
)


def _is_absolute_date(token: str) -> bool:
    """Return True when ``token`` parses as an absolute ISO date (``YYYY-MM-DD``)."""
    try:
        date.fromisoformat(token)
    except ValueError:
        return False
    return True


def _opt_str(value: object) -> str | None:
    """Return ``value`` when it is a non-empty string, else None (CS-016)."""
    return value if isinstance(value, str) and value else None


class MetaAdsService:
    """The sole orchestrator of the Meta client + metric math (the business tier)."""

    def __init__(
        self,
        client: MetaClient,
        registry: AccountRegistry,
        cfg: Config,
    ) -> None:
        """Wire the (already-built) client, registry, and config; holds no per-call state."""
        self._client = client
        self._registry = registry
        self._cfg = cfg

    # -- Account listing ------------------------------------------------------

    def list_accounts(self) -> ServiceResponse:
        """Return the configured account names + labels only (never ids or tokens)."""
        log.info("meta.list_accounts", account_count=len(self._registry.names()))
        data = {"accounts": self._registry.labels()}
        meta = ResponseMeta(account=None, period=None, graph_version=self._cfg.graph_version)
        return ServiceResponse(data=data, metadata=meta)

    # -- Campaign / entity performance ----------------------------------------

    def get_campaign_performance(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        campaign: str | None = None,
        level: str = "campaign",
    ) -> ServiceResponse:
        """Per-entity performance for an account over an absolute date range (BR-1/BR-2).

        Resolves ``account``, queries the Ads Insights edge at the requested ``level``
        (campaign by default; ad-set/ad for drill-down), derives every metric per Ads Manager
        definitions, and returns one flat row per entity. An optional ``campaign`` filters to a
        single entity id. Ad-level rows are enriched with the creative ``thumbnail_url`` and a
        ``permalink`` joined from the ad object.
        """
        resolved = self._registry.resolve(account)
        validated_level = self._validated_level(level)
        period = self._validated_period(start_date, end_date)
        params = self._insights_params(validated_level, period)

        rows, latency_ms = self._timed_insights(resolved, params, period, validated_level)
        creative_by_id = self._ad_creatives(resolved) if validated_level == "ad" else None
        shaped = self._performance_rows(
            rows, validated_level, resolved.conversion_action, campaign, creative_by_id
        )
        data = {
            "rows": [row.to_dict() for row in shaped],
            "row_count": len(shaped),
        }
        meta = self._meta(resolved, period, rows, latency_ms)
        return ServiceResponse(data=data, metadata=meta, warnings=(metrics.ATTRIBUTION_NOTE,))

    def get_account_totals(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
    ) -> ServiceResponse:
        """Account-wide rollup of every metric over a date range (BR-3).

        Queries the Insights edge at ``account`` level, which returns a single aggregated row,
        and shapes it into one account-level performance record.
        """
        resolved = self._registry.resolve(account)
        period = self._validated_period(start_date, end_date)
        params = self._insights_params("account", period)

        rows, latency_ms = self._timed_insights(resolved, params, period, "account")
        totals = self._account_total_row(rows, resolved.conversion_action)
        meta = self._meta(resolved, period, rows, latency_ms)
        return ServiceResponse(
            data=totals.to_dict(), metadata=meta, warnings=(metrics.ATTRIBUTION_NOTE,)
        )

    # -- Budgets / pacing -----------------------------------------------------

    def get_budgets(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        level: str = "campaign",
    ) -> ServiceResponse:
        """Campaign/ad-set budgets joined with period spend for pacing (BR-4).

        Reads budgets from the campaign/ad-set objects (not the Insights edge) and joins them
        with the entity's spend over the requested period; ``utilization`` is spend over the
        active budget (lifetime if set, else daily).
        """
        resolved = self._registry.resolve(account)
        budget_level = self._validated_budget_level(level)
        period = self._validated_period(start_date, end_date)

        objects = self._client.get_paginated(
            resolved.access_token,
            f"/{resolved.account_id}/{_BUDGET_EDGES[budget_level]}",
            {"fields": ",".join(_BUDGET_FIELDS), "limit": _INSIGHTS_LIMIT},
        )
        spend_by_id = self._spend_by_entity(resolved, period, budget_level)
        built = (self._budget_row(obj, budget_level, spend_by_id) for obj in objects)
        rows = [row for row in built if row is not None]
        data = {"rows": [row.to_dict() for row in rows], "row_count": len(rows)}
        meta = self._meta(resolved, period, [], None)
        return ServiceResponse(data=data, metadata=meta, warnings=(_BUDGET_MINOR_UNIT_NOTE,))

    # -- Over-time series -----------------------------------------------------

    def get_performance_over_time(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        interval: str = "daily",
        level: str = "account",
    ) -> ServiceResponse:
        """Metrics bucketed over time via ``time_increment`` (BR-5).

        Queries the Insights edge with the interval's ``time_increment`` and returns one metric
        block per time bucket, ordered by date.
        """
        resolved = self._registry.resolve(account)
        validated_level = self._validated_level(level)
        increment = self._validated_interval(interval)
        period = self._validated_period(start_date, end_date)
        params = self._insights_params(validated_level, period, time_increment=increment)

        rows, latency_ms = self._timed_insights(resolved, params, period, validated_level)
        points = self._series_points(rows, resolved.conversion_action)
        data = {
            "interval": interval,
            "level": validated_level,
            "points": [point.to_dict() for point in points],
            "point_count": len(points),
        }
        meta = self._meta(resolved, period, rows, latency_ms)
        return ServiceResponse(data=data, metadata=meta, warnings=(metrics.ATTRIBUTION_NOTE,))

    # -- Period-over-period ---------------------------------------------------

    def compare_periods(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        prior_start_date: str | None = None,
        prior_end_date: str | None = None,
    ) -> ServiceResponse:
        """Account totals for the current vs. prior period with deltas (BR-7).

        Resolves ``account``, computes account-level totals for the current window and the prior
        window (auto-derived as the equal-length window immediately before ``start_date`` when
        not supplied), and reports per-metric absolute and percent deltas.
        """
        resolved = self._registry.resolve(account)
        current = self._validated_period(start_date, end_date)
        prior = self._prior_period(current, prior_start_date, prior_end_date)

        current_metrics, latency_a = self._period_totals(resolved, current)
        prior_metrics, latency_b = self._period_totals(resolved, prior)
        comparisons = self._compare(current_metrics, prior_metrics)
        data = {
            "current_period": current.to_dict(),
            "prior_period": prior.to_dict(),
            "comparisons": [row.to_dict() for row in comparisons],
        }
        meta = ResponseMeta(
            account=resolved.name,
            period=current,
            graph_version=self._cfg.graph_version,
            attribution_basis=metrics.ATTRIBUTION_BASIS,
            latency_ms=latency_a + latency_b,
        )
        return ServiceResponse(data=data, metadata=meta, warnings=(metrics.ATTRIBUTION_NOTE,))

    # -- Breakdowns (demographics / placements / geography) -------------------

    def get_demographics(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        breakdown: str = "age,gender",
        level: str = "account",
    ) -> ServiceResponse:
        """Performance split by audience demographics (age, gender, or both)."""
        validated = self._validated_breakdown(breakdown, metrics.DEMOGRAPHIC_BREAKDOWNS)
        return self._breakdown_report(account, start_date, end_date, validated, level)

    def get_placements(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        breakdown: str = "publisher_platform",
        level: str = "account",
    ) -> ServiceResponse:
        """Performance split by placement (platform, position, or device)."""
        validated = self._validated_breakdown(breakdown, metrics.PLACEMENT_BREAKDOWNS)
        return self._breakdown_report(account, start_date, end_date, validated, level)

    def get_geography(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        breakdown: str = "country",
        level: str = "account",
    ) -> ServiceResponse:
        """Performance split by geography (country or region)."""
        validated = self._validated_breakdown(breakdown, metrics.GEOGRAPHY_BREAKDOWNS)
        return self._breakdown_report(account, start_date, end_date, validated, level)

    def _breakdown_report(
        self,
        account: str | None,
        start_date: str,
        end_date: str,
        breakdown: str,
        level: str,
    ) -> ServiceResponse:
        """Shared path for all breakdown tools: Insights split by ``breakdown`` at ``level``.

        ``breakdown`` is already validated by the calling public method. Resolves the account,
        validates the level, queries the Insights edge with the ``breakdowns`` parameter
        (auto-routed sync/async by ``_timed_insights``), and shapes one ``BreakdownRow`` per
        returned bucket.
        """
        resolved = self._registry.resolve(account)
        validated_level = self._validated_level(level)
        period = self._validated_period(start_date, end_date)
        params = self._insights_params(validated_level, period, breakdowns=breakdown)

        rows, latency_ms = self._timed_insights(resolved, params, period, validated_level)
        shaped = self._breakdown_rows(rows, validated_level, breakdown, resolved.conversion_action)
        data = {
            "breakdown": breakdown,
            "level": validated_level,
            "rows": [row.to_dict() for row in shaped],
            "row_count": len(shaped),
        }
        meta = self._meta(resolved, period, rows, latency_ms)
        return ServiceResponse(data=data, metadata=meta, warnings=(metrics.ATTRIBUTION_NOTE,))

    # -- Validation -----------------------------------------------------------

    def _validated_period(self, start_date: str, end_date: str) -> ReportPeriod:
        """Validate absolute ISO dates with start <= end within Meta's 37-month limit."""
        if not _is_absolute_date(start_date) or not _is_absolute_date(end_date):
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                "start_date and end_date must be absolute ISO dates (YYYY-MM-DD)",
                http_status=400,
            )
        if start_date > end_date:
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                f"date range start {start_date} is after end {end_date}",
                http_status=400,
            )
        span_days = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days
        if span_days > _MAX_PERIOD_DAYS:
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                f"date range spans {span_days} days; the maximum is {_MAX_PERIOD_DAYS}",
                http_status=400,
            )
        return ReportPeriod(start_date=start_date, end_date=end_date)

    def _validated_level(self, level: str) -> str:
        """Return ``level`` when it is a supported Insights level, else raise INVALID_ARGUMENT."""
        if level not in metrics.VALID_LEVELS:
            allowed = ", ".join(sorted(metrics.VALID_LEVELS))
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                f"level {level!r} is not one of: {allowed}",
                http_status=400,
            )
        return level

    def _validated_budget_level(self, level: str) -> str:
        """Return ``level`` when budgets are readable at it (campaign/adset), else raise."""
        if level not in _BUDGET_EDGES:
            allowed = ", ".join(sorted(_BUDGET_EDGES))
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                f"budget level {level!r} is not one of: {allowed}",
                http_status=400,
            )
        return level

    def _validated_interval(self, interval: str) -> str:
        """Return the ``time_increment`` for ``interval``, or raise INVALID_ARGUMENT."""
        increment = _INTERVAL_INCREMENTS.get(interval)
        if increment is None:
            allowed = ", ".join(sorted(_INTERVAL_INCREMENTS))
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                f"interval {interval!r} is not one of: {allowed}",
                http_status=400,
            )
        return increment

    def _validated_breakdown(self, breakdown: str, allowed: frozenset[str]) -> str:
        """Return ``breakdown`` when it is in the tool's allowed set, else raise an error."""
        if breakdown not in allowed:
            options = ", ".join(sorted(allowed))
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                f"breakdown {breakdown!r} is not one of: {options}",
                http_status=400,
            )
        return breakdown

    def _prior_period(
        self,
        current: ReportPeriod,
        prior_start: str | None,
        prior_end: str | None,
    ) -> ReportPeriod:
        """Resolve the prior window: explicit when both dates are given, else auto-derived.

        The auto-derived prior window has the same length as the current one and ends the day
        immediately before the current start, so the two windows abut without overlapping.
        """
        if prior_start is not None and prior_end is not None:
            return self._validated_period(prior_start, prior_end)
        if prior_start is not None or prior_end is not None:
            raise MetaAdsServiceError(
                "INVALID_ARGUMENT",
                "prior_start_date and prior_end_date must be provided together",
                http_status=400,
            )
        start = date.fromisoformat(current.start_date)
        end = date.fromisoformat(current.end_date)
        length = (end - start).days
        new_end = start - timedelta(days=1)
        new_start = new_end - timedelta(days=length)
        return ReportPeriod(start_date=new_start.isoformat(), end_date=new_end.isoformat())

    # -- Request building -----------------------------------------------------

    def _insights_params(
        self,
        level: str,
        period: ReportPeriod,
        *,
        time_increment: str | None = None,
        breakdowns: str | None = None,
    ) -> dict:
        """Build the Insights query params for a level/period (and optional bucketing/breakdown)."""
        params: dict = {
            "level": level,
            "time_range": json.dumps({"since": period.start_date, "until": period.end_date}),
            "fields": ",".join(metrics.insights_fields(level)),
            "limit": _INSIGHTS_LIMIT,
        }
        if time_increment is not None:
            params["time_increment"] = time_increment
        if breakdowns is not None:
            params["breakdowns"] = breakdowns
        return params

    def _should_run_async(self, level: str, period: ReportPeriod) -> bool:
        """Decide whether to route an Insights query through an asynchronous job (large pulls)."""
        if level in ("adset", "ad"):
            return True
        span = (date.fromisoformat(period.end_date) - date.fromisoformat(period.start_date)).days
        return span > _ASYNC_SPAN_DAYS

    def _timed_insights(
        self,
        account: AccountConfig,
        params: dict,
        period: ReportPeriod,
        level: str,
    ) -> tuple[list[dict], float]:
        """Fetch Insights rows (sync or async per ``_should_run_async``), timing the round-trip."""
        path = f"/{account.account_id}/{_INSIGHTS_EDGE}"
        started = time.perf_counter()
        if self._should_run_async(level, period):
            rows = self._client.run_insights_async(account.access_token, path, params)
        else:
            rows = self._client.get_paginated(account.access_token, path, params)
        latency_ms = (time.perf_counter() - started) * 1000
        return (rows, latency_ms)

    def _spend_by_entity(
        self,
        account: AccountConfig,
        period: ReportPeriod,
        level: str,
    ) -> dict[str, float]:
        """Return a ``{entity_id: spend}`` map for the period, used to compute budget pacing."""
        params = self._insights_params(level, period)
        rows, _ = self._timed_insights(account, params, period, level)
        identity = metrics.identity_fields(level)
        if identity is None:
            return {}
        id_field = identity[0]
        spend: dict[str, float] = {}
        for row in rows:
            entity_id = row.get(id_field)
            if isinstance(entity_id, str) and entity_id:
                spend[entity_id] = metrics.to_float(row.get(metrics.SPEND))
        return spend

    def _period_totals(
        self,
        account: AccountConfig,
        period: ReportPeriod,
    ) -> tuple[PerformanceMetrics, float]:
        """Return the account-level metric totals for a period and the call latency."""
        params = self._insights_params("account", period)
        rows, latency_ms = self._timed_insights(account, params, period, "account")
        return (self._account_total_row(rows, account.conversion_action).metrics, latency_ms)

    # -- Response shaping -----------------------------------------------------

    def _performance_rows(
        self,
        rows: list[dict],
        level: str,
        conversion_action: str | None,
        entity_filter: str | None,
        creative_by_id: dict[str, dict[str, str | None]] | None = None,
    ) -> list[PerformanceRow]:
        """Map Insights rows to ``PerformanceRow`` at the given level, optionally filtered by id.

        ``creative_by_id`` (ad level only) attaches each ad's creative links to its row.
        """
        identity = metrics.identity_fields(level)
        shaped = [
            self._performance_row(row, level, identity, conversion_action, creative_by_id)
            for row in rows
        ]
        result = [row for row in shaped if row is not None]
        if entity_filter is None:
            return result
        return [row for row in result if row.id == entity_filter]

    def _performance_row(
        self,
        row: dict,
        level: str,
        identity: tuple[str, str] | None,
        conversion_action: str | None,
        creative_by_id: dict[str, dict[str, str | None]] | None = None,
    ) -> PerformanceRow | None:
        """Build one ``PerformanceRow`` from an Insights row (None if it lacks an entity id)."""
        entity_id: str | None = None
        entity_name: str | None = None
        if identity is not None:
            entity_id = _opt_str(row.get(identity[0]))
            entity_name = _opt_str(row.get(identity[1]))
            if entity_id is None:
                return None
        block = metrics.build_performance_metrics(row, conversion_action)
        creative = creative_by_id.get(entity_id) if creative_by_id and entity_id else None
        return PerformanceRow(
            level=level, id=entity_id, name=entity_name, metrics=block, creative=creative
        )

    def _ad_creatives(self, account: AccountConfig) -> dict[str, dict[str, str | None]]:
        """Return ``{ad_id: {thumbnail_url, permalink}}`` for the account's ads (creative join).

        Reads the creative link fields from the account's ad objects so ad-level performance rows
        can carry a thumbnail and a viewable permalink. Best-effort: ads without a creative or id
        are skipped, and the join leaves a performance row's ``creative`` unset when absent.
        """
        objects = self._client.get_paginated(
            account.access_token,
            f"/{account.account_id}/{_ADS_EDGE}",
            {
                "fields": _AD_CREATIVE_FIELDS,
                "thumbnail_width": _AD_THUMBNAIL_SIZE,
                "thumbnail_height": _AD_THUMBNAIL_SIZE,
                "limit": _INSIGHTS_LIMIT,
            },
        )
        creatives: dict[str, dict[str, str | None]] = {}
        for obj in objects:
            ad_id = _opt_str(obj.get("id"))
            creative = obj.get("creative")
            if ad_id is None or not isinstance(creative, dict):
                continue
            creatives[ad_id] = {
                "thumbnail_url": _opt_str(creative.get("thumbnail_url")),
                "permalink": self._creative_permalink(creative),
            }
        return creatives

    def _creative_permalink(self, creative: dict) -> str | None:
        """Return a viewable ad permalink: Instagram link if present, else a Facebook post URL."""
        instagram = _opt_str(creative.get("instagram_permalink_url"))
        if instagram is not None:
            return instagram
        story_id = _opt_str(creative.get("effective_object_story_id"))
        if story_id is not None:
            return f"https://www.facebook.com/{story_id}"
        return None

    def _breakdown_rows(
        self,
        rows: list[dict],
        level: str,
        breakdown: str,
        conversion_action: str | None,
    ) -> list[BreakdownRow]:
        """Map Insights rows to ``BreakdownRow`` records, reading identity + dimension keys."""
        identity = metrics.identity_fields(level)
        keys = metrics.breakdown_keys(breakdown)
        shaped = [
            self._breakdown_row(row, level, identity, keys, conversion_action) for row in rows
        ]
        return [row for row in shaped if row is not None]

    def _breakdown_row(
        self,
        row: dict,
        level: str,
        identity: tuple[str, str] | None,
        keys: list[str],
        conversion_action: str | None,
    ) -> BreakdownRow | None:
        """Build one ``BreakdownRow`` (None if a non-account level row lacks its entity id)."""
        entity_id: str | None = None
        entity_name: str | None = None
        if identity is not None:
            entity_id = _opt_str(row.get(identity[0]))
            entity_name = _opt_str(row.get(identity[1]))
            if entity_id is None:
                return None
        dimensions = {key: str(row.get(key, "")) for key in keys}
        block = metrics.build_performance_metrics(row, conversion_action)
        return BreakdownRow(
            level=level,
            id=entity_id,
            name=entity_name,
            breakdowns=dimensions,
            metrics=block,
        )

    def _account_total_row(
        self,
        rows: list[dict],
        conversion_action: str | None,
    ) -> PerformanceRow:
        """Build the single account-level row; account Insights returns at most one row."""
        if not rows:
            block = metrics.build_performance_metrics({}, conversion_action)
        else:
            block = metrics.build_performance_metrics(rows[0], conversion_action)
        return PerformanceRow(level="account", id=None, name=None, metrics=block)

    def _series_points(
        self,
        rows: list[dict],
        conversion_action: str | None,
    ) -> list[TimeSeriesPoint]:
        """Map time-bucketed Insights rows to ``TimeSeriesPoint`` records, ordered by date."""
        points = [self._series_point(row, conversion_action) for row in rows]
        ordered = [point for point in points if point is not None]
        ordered.sort(key=lambda point: point.date_start)
        return ordered

    def _series_point(
        self,
        row: dict,
        conversion_action: str | None,
    ) -> TimeSeriesPoint | None:
        """Build one ``TimeSeriesPoint`` from a bucketed Insights row (None without a date)."""
        date_start = _opt_str(row.get(metrics.DATE_START))
        date_stop = _opt_str(row.get(metrics.DATE_STOP))
        if date_start is None or date_stop is None:
            return None
        block = metrics.build_performance_metrics(row, conversion_action)
        return TimeSeriesPoint(date_start=date_start, date_stop=date_stop, metrics=block)

    def _budget_row(
        self,
        obj: dict,
        level: str,
        spend_by_id: dict[str, float],
    ) -> BudgetPacingRow | None:
        """Build one ``BudgetPacingRow`` from a structure object joined with its period spend."""
        entity_id = _opt_str(obj.get("id"))
        if entity_id is None:
            return None
        daily = self._minor_units(obj.get("daily_budget"))
        lifetime = self._minor_units(obj.get("lifetime_budget"))
        spend = spend_by_id.get(entity_id, 0.0)
        active_budget = lifetime if lifetime is not None else daily
        return BudgetPacingRow(
            level=level,
            id=entity_id,
            name=_opt_str(obj.get("name")),
            status=_opt_str(obj.get("status")),
            daily_budget=daily,
            lifetime_budget=lifetime,
            spend=round(spend, 4),
            utilization=metrics.safe_rate(spend, active_budget) if active_budget else None,
        )

    def _minor_units(self, raw: object) -> float | None:
        """Convert a Meta minor-unit budget string to a major-unit float, or None when unset."""
        if raw is None or raw == "":
            return None
        return round(metrics.to_float(raw) / _MINOR_UNIT_DIVISOR, 2)

    def _compare(
        self,
        current: PerformanceMetrics,
        prior: PerformanceMetrics,
    ) -> list[PeriodComparisonRow]:
        """Build per-metric current-vs-prior comparison rows (skipping rates undefined here)."""
        rows: list[PeriodComparisonRow] = []
        for name in _COMPARISON_METRICS:
            cur = getattr(current, name)
            pri = getattr(prior, name)
            if cur is None or pri is None:
                continue
            rows.append(
                PeriodComparisonRow(
                    metric=name,
                    current=cur,
                    prior=pri,
                    absolute_delta=round(cur - pri, 4),
                    percent_delta=metrics.percent_delta(cur, pri),
                )
            )
        return rows

    def _meta(
        self,
        account: AccountConfig,
        period: ReportPeriod,
        rows: list[dict],
        latency_ms: float | None,
    ) -> ResponseMeta:
        """Build the response metadata, reading the account currency from the Insights rows."""
        return ResponseMeta(
            account=account.name,
            period=period,
            graph_version=self._cfg.graph_version,
            attribution_basis=metrics.ATTRIBUTION_BASIS,
            currency=self._currency(rows),
            latency_ms=latency_ms,
        )

    def _currency(self, rows: list[dict]) -> str | None:
        """Return the account currency reported on the first Insights row, if present."""
        if rows:
            return _opt_str(rows[0].get(metrics.ACCOUNT_CURRENCY))
        return None
