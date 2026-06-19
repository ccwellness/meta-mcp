"""Meta Ads reporting service — MCP stdio adapter.

The Claude-facing transport. Translates MCP tool calls into ``MetaAdsService`` calls and
renders the resulting ``ServiceResponse`` (or error envelope) as ``TextContent`` JSON. All Meta
logic lives in ``meta_ads.service``; this module only translates transport in/out (AC-2).
Blocking service calls run on a thread via ``asyncio.to_thread`` so concurrent tool calls do
not serialize.

Launch: ``python server.py`` (this file is the entry point).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import structlog
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from meta_ads.client import MetaClient
from meta_ads.config import Config, load_config, validate_config
from meta_ads.errors import MetaAdsServiceError, map_exception
from meta_ads.logging import configure_stderr_logging
from meta_ads.registry import load_registry
from meta_ads.schemas import ServiceResponse
from meta_ads.service import MetaAdsService

log = structlog.get_logger(__name__)

app: Server = Server("meta-ads-api")

# Injectable service seam (testability). ``main()`` sets this once at startup; tests patch
# ``get_service`` (or assign ``_service``) so they never build a real client.
_service: MetaAdsService | None = None

Handler = Callable[[MetaAdsService, dict], ServiceResponse]

_ACCOUNT_DESC = (
    "Meta ad account as a configured canonical name (e.g. 'acme'). Optional when exactly one "
    "account is configured; required when several are."
)
_DATE_DESC = "Inclusive boundary as an absolute ISO date (YYYY-MM-DD)."
_LEVEL_DESC = "Reporting level: account, campaign (default), adset, or ad."


# ---------------------------------------------------------------------------
# Service seam (bootstrap)
# ---------------------------------------------------------------------------


def build_service(cfg: Config) -> MetaAdsService:
    """Wire the client, account registry, and config into a ``MetaAdsService``.

    Fails fast: the registry resolves every referenced token var at load time, so a missing
    credential aborts startup rather than surfacing on the first query (NFR-S).
    """
    client = MetaClient(
        cfg.base_url,
        cfg.graph_version,
        cfg.max_retries,
        async_poll_attempts=cfg.async_poll_attempts,
        async_poll_interval=cfg.async_poll_interval,
    )
    registry = load_registry(cfg.accounts_file)
    return MetaAdsService(client, registry, cfg)


def get_service() -> MetaAdsService:
    """Return the process-wide service, or raise if startup never wired one."""
    if _service is None:
        raise MetaAdsServiceError(
            "INTERNAL_ERROR",
            "Meta Ads service is not initialized",
            http_status=500,
        )
    return _service


# ---------------------------------------------------------------------------
# Argument translation helpers
# ---------------------------------------------------------------------------


def _require(value: object, name: str) -> str:
    """Return ``value`` as a non-empty string or raise INVALID_ARGUMENT naming the field."""
    if not isinstance(value, str) or not value:
        raise MetaAdsServiceError("INVALID_ARGUMENT", f"{name} is required", http_status=400)
    return value


# ---------------------------------------------------------------------------
# Tool handlers (one per tool; each translates args -> service call)
# ---------------------------------------------------------------------------


def handle_list_accounts(service: MetaAdsService, args: dict) -> ServiceResponse:
    """List configured account canonical names and labels (no ids or tokens)."""
    return service.list_accounts()


def handle_campaign_performance(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Fetch per-entity performance for an account over an absolute date range."""
    return service.get_campaign_performance(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
        args.get("campaign"),
        args.get("level", "campaign"),
    )


def handle_account_totals(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Fetch account-wide totals for an account over an absolute date range."""
    return service.get_account_totals(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
    )


def handle_get_budgets(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Fetch campaign/ad-set budgets joined with period spend for pacing."""
    return service.get_budgets(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
        args.get("level", "campaign"),
    )


def handle_performance_over_time(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Fetch a bucketed over-time series for an account."""
    return service.get_performance_over_time(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
        args.get("interval", "daily"),
        args.get("level", "account"),
    )


def handle_compare_periods(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Compare account totals for the current vs. prior period."""
    return service.compare_periods(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
        args.get("prior_start_date"),
        args.get("prior_end_date"),
    )


def handle_demographics(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Fetch performance split by audience demographics (age/gender)."""
    return service.get_demographics(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
        args.get("breakdown", "age,gender"),
        args.get("level", "account"),
    )


def handle_placements(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Fetch performance split by placement (platform/position/device)."""
    return service.get_placements(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
        args.get("breakdown", "publisher_platform"),
        args.get("level", "account"),
    )


def handle_geography(service: MetaAdsService, args: dict) -> ServiceResponse:
    """Fetch performance split by geography (country/region)."""
    return service.get_geography(
        args.get("account"),
        _require(args.get("start_date"), "start_date"),
        _require(args.get("end_date"), "end_date"),
        args.get("breakdown", "country"),
        args.get("level", "account"),
    )


HANDLERS: dict[str, Handler] = {
    "meta_list_accounts": handle_list_accounts,
    "meta_get_campaign_performance": handle_campaign_performance,
    "meta_get_account_totals": handle_account_totals,
    "meta_get_budgets": handle_get_budgets,
    "meta_get_performance_over_time": handle_performance_over_time,
    "meta_compare_periods": handle_compare_periods,
    "meta_get_demographics": handle_demographics,
    "meta_get_placements": handle_placements,
    "meta_get_geography": handle_geography,
}


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

_METRICS_DESC = (
    "Metrics follow Ads Manager definitions: impressions, clicks, spend, reach, frequency, "
    "ctr, cpc, cpm, conversions, cvr, cac, conversion_value, and roas. Conversions use the "
    "account's configured conversion action; figures reflect the Ads Manager default "
    "attribution."
)


def _performance_tool() -> Tool:
    """Build the per-entity performance tool definition."""
    return Tool(
        name="meta_get_campaign_performance",
        description=(
            "Per-entity Meta ad performance for an account over a date range, at the chosen "
            f"level (campaign by default; adset/ad for drill-down). {_METRICS_DESC} At "
            "level=ad, each row also includes the creative thumbnail_url and a viewable permalink."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "account": {"type": "string", "description": _ACCOUNT_DESC},
                "start_date": {"type": "string", "description": _DATE_DESC},
                "end_date": {"type": "string", "description": _DATE_DESC},
                "campaign": {
                    "type": "string",
                    "description": "Optional entity id to filter to one campaign/ad-set/ad.",
                },
                "level": {
                    "type": "string",
                    "enum": ["account", "campaign", "adset", "ad"],
                    "description": _LEVEL_DESC,
                },
            },
            "required": ["start_date", "end_date"],
        },
    )


def _account_totals_tool() -> Tool:
    """Build the account-totals tool definition."""
    return Tool(
        name="meta_get_account_totals",
        description=(
            "Account-wide rollup of every metric over a date range (one aggregated record). "
            f"{_METRICS_DESC}"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "account": {"type": "string", "description": _ACCOUNT_DESC},
                "start_date": {"type": "string", "description": _DATE_DESC},
                "end_date": {"type": "string", "description": _DATE_DESC},
            },
            "required": ["start_date", "end_date"],
        },
    )


def _budgets_tool() -> Tool:
    """Build the budgets/pacing tool definition."""
    return Tool(
        name="meta_get_budgets",
        description=(
            "Campaign or ad-set daily/lifetime budgets joined with period spend for pacing. "
            "Returns level, id, name, status, daily_budget, lifetime_budget, spend, and "
            "utilization (spend over the active budget). Budgets are in the account currency."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "account": {"type": "string", "description": _ACCOUNT_DESC},
                "start_date": {"type": "string", "description": _DATE_DESC},
                "end_date": {"type": "string", "description": _DATE_DESC},
                "level": {
                    "type": "string",
                    "enum": ["campaign", "adset"],
                    "description": "Budget level: campaign (default) or adset.",
                },
            },
            "required": ["start_date", "end_date"],
        },
    )


def _over_time_tool() -> Tool:
    """Build the over-time series tool definition."""
    return Tool(
        name="meta_get_performance_over_time",
        description=(
            "Metrics bucketed over time for an account, one record per interval bucket. "
            "interval is daily (default), weekly, or monthly; level is account (default), "
            f"campaign, adset, or ad. {_METRICS_DESC}"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "account": {"type": "string", "description": _ACCOUNT_DESC},
                "start_date": {"type": "string", "description": _DATE_DESC},
                "end_date": {"type": "string", "description": _DATE_DESC},
                "interval": {
                    "type": "string",
                    "enum": ["daily", "weekly", "monthly"],
                    "description": "Bucket size for the series (default 'daily').",
                },
                "level": {
                    "type": "string",
                    "enum": ["account", "campaign", "adset", "ad"],
                    "description": _LEVEL_DESC,
                },
            },
            "required": ["start_date", "end_date"],
        },
    )


def _compare_tool() -> Tool:
    """Build the period-over-period comparison tool definition."""
    return Tool(
        name="meta_compare_periods",
        description=(
            "Compare account totals for a current period against a prior period, with absolute "
            "and percent deltas per metric. The prior period defaults to the equal-length window "
            "immediately before start_date; supply prior_start_date and prior_end_date together "
            "to override it."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "account": {"type": "string", "description": _ACCOUNT_DESC},
                "start_date": {"type": "string", "description": _DATE_DESC},
                "end_date": {"type": "string", "description": _DATE_DESC},
                "prior_start_date": {
                    "type": "string",
                    "description": "Optional prior-window start (with prior_end_date). "
                    + _DATE_DESC,
                },
                "prior_end_date": {
                    "type": "string",
                    "description": "Optional prior-window end (with prior_start_date). "
                    + _DATE_DESC,
                },
            },
            "required": ["start_date", "end_date"],
        },
    )


def _breakdown_tool(
    name: str,
    summary: str,
    breakdown_enum: list[str],
    default_breakdown: str,
) -> Tool:
    """Build a breakdown tool definition (demographics/placements/geography share this shape)."""
    return Tool(
        name=name,
        description=(
            f"{summary} {_METRICS_DESC} One row per breakdown bucket; rates are null when their "
            "denominator is zero."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "account": {"type": "string", "description": _ACCOUNT_DESC},
                "start_date": {"type": "string", "description": _DATE_DESC},
                "end_date": {"type": "string", "description": _DATE_DESC},
                "breakdown": {
                    "type": "string",
                    "enum": breakdown_enum,
                    "description": f"Dimension to split by (default '{default_breakdown}').",
                },
                "level": {
                    "type": "string",
                    "enum": ["account", "campaign", "adset", "ad"],
                    "description": _LEVEL_DESC,
                },
            },
            "required": ["start_date", "end_date"],
        },
    )


def _demographics_tool() -> Tool:
    """Build the demographics breakdown tool definition."""
    return _breakdown_tool(
        "meta_get_demographics",
        "Meta ad performance split by audience demographics (age, gender, or both).",
        ["age", "gender", "age,gender"],
        "age,gender",
    )


def _placements_tool() -> Tool:
    """Build the placements breakdown tool definition."""
    return _breakdown_tool(
        "meta_get_placements",
        (
            "Meta ad performance split by placement: publisher_platform (Facebook/Instagram/"
            "Messenger/Audience Network), impression_device, or 'publisher_platform,"
            "platform_position' for platform + position (feed/reels/stories/...). Standalone "
            "platform_position is unavailable alongside conversion data."
        ),
        [
            "publisher_platform",
            "impression_device",
            "publisher_platform,platform_position",
        ],
        "publisher_platform",
    )


def _geography_tool() -> Tool:
    """Build the geography breakdown tool definition."""
    return _breakdown_tool(
        "meta_get_geography",
        "Meta ad performance split by geography (country or region).",
        ["country", "region"],
        "country",
    )


@app.list_tools()
async def list_tools() -> list[Tool]:
    """Advertise the available tools with their JSON input schemas."""
    return [
        Tool(
            name="meta_list_accounts",
            description=(
                "List the configured Meta ad accounts by canonical name and label. Returns no "
                "account ids or access tokens. No arguments."
            ),
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        _performance_tool(),
        _account_totals_tool(),
        _budgets_tool(),
        _over_time_tool(),
        _compare_tool(),
        _demographics_tool(),
        _placements_tool(),
        _geography_tool(),
    ]


# ---------------------------------------------------------------------------
# Dispatcher + error boundary (CS-007)
# ---------------------------------------------------------------------------


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    """Dispatch a tool call to its handler and render the result/error as JSON.

    This is one of the two sanctioned broad-except boundaries (CS-007): no exception ever
    escapes. A ``MetaAdsServiceError`` is rendered from its envelope; any other exception is
    mapped through ``map_exception`` (redacted) first.
    """
    handler = HANDLERS.get(name)
    if handler is None:
        envelope = {"error": {"code": "UNKNOWN_TOOL", "message": f"Unknown tool: {name}"}}
        return [TextContent(type="text", text=json.dumps(envelope, indent=2, default=str))]

    try:
        service = get_service()
        result = await asyncio.to_thread(handler, service, arguments)
        payload = result.to_dict()
    except MetaAdsServiceError as exc:
        log.info("mcp.call_tool.error", operation=name, outcome=exc.code)
        payload = exc.to_envelope()
    except Exception as exc:  # noqa: BLE001 — sanctioned adapter boundary (CS-007)
        # Server-side only: keep the raw detail for debugging (NFR-S). The caller receives the
        # redacted message from map_exception; detail never leaves the process.
        log.error(
            "mcp.call_tool.unhandled",
            operation=name,
            error_type=type(exc).__name__,
            detail=str(exc),
        )
        payload = map_exception(exc).to_envelope()
    return [TextContent(type="text", text=json.dumps(payload, indent=2, default=str))]


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


async def main() -> None:
    """Bootstrap config + service, then serve the MCP protocol over stdio."""
    global _service
    configure_stderr_logging()  # keep stdout a clean JSON-RPC channel before anything logs
    cfg = load_config()
    validate_config(cfg)
    _service = build_service(cfg)
    log.info("mcp.startup", graph_version=cfg.graph_version, client_bound=True)
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
