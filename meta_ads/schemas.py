"""HTTP-free, JSON-serializable internal models shared by the service and both adapters.

These dataclasses are the contract between the service layer and the MCP/REST adapters. They
contain no httpx imports so they stay trivially testable and serializable on both interfaces
(AC-2). The metric definitions follow Ads Manager so the numbers reconcile; rate fields are
``None`` when their denominator is zero (undefined rather than a misleading ``0.0``).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ReportPeriod:
    """An inclusive reporting window expressed as absolute ISO dates (``YYYY-MM-DD``)."""

    start_date: str
    end_date: str

    def to_dict(self) -> dict:
        """Return a plain dict for JSON serialization on both interfaces."""
        return {"start_date": self.start_date, "end_date": self.end_date}


@dataclass(frozen=True)
class PerformanceMetrics:
    """The core ad metric block: raw counts/spend plus derived rates (BRD BR-2/BR-2a).

    Counts and spend come straight from the Ads Insights edge; the rates are computed in
    ``metrics.py`` per Ads Manager definitions (CTR = clicks/impressions, CPC = spend/clicks,
    CPM = spend/impressions x 1000, CVR = conversions/clicks, CAC = spend/conversions,
    ROAS = conversion_value/spend). ``conversions`` and ``conversion_value`` are derived from
    the account's configured conversion action; when no action is configured they are ``0`` and
    the dependent rates are ``None``.
    """

    impressions: float
    clicks: float
    spend: float
    reach: float
    frequency: float | None
    ctr: float | None
    cpc: float | None
    cpm: float | None
    conversions: float
    cvr: float | None
    cac: float | None
    conversion_value: float
    roas: float | None

    def to_dict(self) -> dict:
        """Return a plain dict for JSON serialization on both interfaces."""
        return {
            "impressions": self.impressions,
            "clicks": self.clicks,
            "spend": self.spend,
            "reach": self.reach,
            "frequency": self.frequency,
            "ctr": self.ctr,
            "cpc": self.cpc,
            "cpm": self.cpm,
            "conversions": self.conversions,
            "cvr": self.cvr,
            "cac": self.cac,
            "conversion_value": self.conversion_value,
            "roas": self.roas,
        }


@dataclass(frozen=True)
class PerformanceRow:
    """One entity's identity (campaign/ad-set/ad, or account total) plus its metric block.

    ``level`` is one of ``account``/``campaign``/``adset``/``ad``. ``id`` and ``name`` identify
    the entity for campaign/ad-set/ad rows; for an account-level total they are ``None`` (the
    account is named in the response metadata). The metric block is flattened into the row dict
    so a caller reads a single flat record per entity.
    """

    level: str
    id: str | None
    name: str | None
    metrics: PerformanceMetrics
    # Creative links (``thumbnail_url``/``permalink``), present only for ad-level rows that were
    # enriched from the ad object; ``None`` (omitted from the dict) at every other level.
    creative: dict[str, str | None] | None = None

    def to_dict(self) -> dict:
        """Return a flat dict: identity fields, the metric block, then any creative links."""
        row = {"level": self.level, "id": self.id, "name": self.name, **self.metrics.to_dict()}
        if self.creative:
            row.update(self.creative)
        return row


@dataclass(frozen=True)
class BudgetPacingRow:
    """A campaign or ad-set budget joined with its spend for pacing (BR-4).

    Budgets are read from the campaign/ad-set objects (not the Insights edge) and are in the
    account currency. Exactly one of ``daily_budget``/``lifetime_budget`` is typically set;
    ``utilization`` is spend divided by the active budget (``None`` when no budget is set, since
    pacing is then undefined).
    """

    level: str
    id: str
    name: str | None
    status: str | None
    daily_budget: float | None
    lifetime_budget: float | None
    spend: float
    utilization: float | None

    def to_dict(self) -> dict:
        """Return a plain dict for JSON serialization on both interfaces."""
        return {
            "level": self.level,
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "daily_budget": self.daily_budget,
            "lifetime_budget": self.lifetime_budget,
            "spend": self.spend,
            "utilization": self.utilization,
        }


@dataclass(frozen=True)
class TimeSeriesPoint:
    """One bucket of an over-time series: its date window plus the metric block (BR-5).

    ``date_start``/``date_stop`` are the bucket bounds Meta returns for each ``time_increment``
    step (daily/weekly/monthly). The metric block is computed identically to a performance row
    so a bucket's numbers reconcile with a same-window point query.
    """

    date_start: str
    date_stop: str
    metrics: PerformanceMetrics

    def to_dict(self) -> dict:
        """Return a flat dict: the bucket window then the metric block."""
        return {
            "date_start": self.date_start,
            "date_stop": self.date_stop,
            **self.metrics.to_dict(),
        }


@dataclass(frozen=True)
class BreakdownRow:
    """One breakdown bucket: its dimension value(s) plus the metric block (demographics etc.).

    ``level`` is one of ``account``/``campaign``/``adset``/``ad``; ``id``/``name`` identify the
    entity for non-account levels (``None`` at account level). ``breakdowns`` maps each requested
    dimension to its value for this row (e.g. ``{"age": "25-34", "gender": "female"}``). The
    dimension values and the metric block are flattened into the row dict so a caller reads a
    single flat record per bucket, identical in shape to a performance row plus the dimensions.
    """

    level: str
    id: str | None
    name: str | None
    breakdowns: dict[str, str]
    metrics: PerformanceMetrics

    def to_dict(self) -> dict:
        """Return a flat dict: identity fields, the breakdown dimensions, then the metric block."""
        return {
            "level": self.level,
            "id": self.id,
            "name": self.name,
            **self.breakdowns,
            **self.metrics.to_dict(),
        }


@dataclass(frozen=True)
class PeriodComparisonRow:
    """One metric's current vs. prior value with absolute and percent deltas (BR-7).

    ``percent_delta`` is the relative change rounded to 4 dp, or ``None`` when the prior value
    is zero (an undefined ratio rather than a misleading number).
    """

    metric: str
    current: float
    prior: float
    absolute_delta: float
    percent_delta: float | None

    def to_dict(self) -> dict:
        """Return a plain dict for JSON serialization on both interfaces."""
        return {
            "metric": self.metric,
            "current": self.current,
            "prior": self.prior,
            "absolute_delta": self.absolute_delta,
            "percent_delta": self.percent_delta,
        }


@dataclass(frozen=True)
class ResponseMeta:
    """Per-response metadata envelope.

    ``graph_version`` records the pinned Graph API version the data was fetched under, so a
    caller can tell which API contract produced the numbers. ``attribution_basis`` documents the
    attribution the figures reflect (Ads Manager default), and ``currency`` is the account
    currency the monetary fields are expressed in. ``latency_ms`` is the measured upstream
    round-trip; ``period`` and ``account`` echo the resolved request scope.
    """

    account: str | None
    period: ReportPeriod | None
    graph_version: str
    attribution_basis: str | None = None
    currency: str | None = None
    latency_ms: float | None = None

    def to_dict(self) -> dict:
        """Return a plain dict for JSON serialization on both interfaces."""
        return {
            "account": self.account,
            "period": self.period.to_dict() if self.period else None,
            "graph_version": self.graph_version,
            "attribution_basis": self.attribution_basis,
            "currency": self.currency,
            "latency_ms": self.latency_ms,
        }


@dataclass(frozen=True)
class ServiceResponse:
    """Success envelope returned by every service call (AC-2)."""

    data: dict | list
    metadata: ResponseMeta
    # Non-fatal notices surfaced to the caller, e.g. the attribution-basis note on performance.
    # Tuple keeps the frozen dataclass hashable.
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        """Return the success envelope as plain JSON-serializable data."""
        return {
            "data": self.data,
            "metadata": self.metadata.to_dict(),
            "warnings": list(self.warnings),
        }
