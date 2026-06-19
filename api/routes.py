"""REST blueprint: the ``/v1`` endpoint table and handlers.

Handlers are deliberately thin — they translate JSON bodies / query params into typed service
calls and serialize the ``ServiceResponse`` back as JSON. All validation beyond "is this
request well-formed" lives in the service layer, so REST and MCP return identical data by
construction (AC-2).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog
from flask import Blueprint, Response, current_app, jsonify, request

from meta_ads.errors import MetaAdsServiceError

if TYPE_CHECKING:
    from meta_ads.service import MetaAdsService

log = structlog.get_logger(__name__)

# ``/health`` is registered at the app root (no ``/v1`` prefix) so the auth hook can exempt it
# by exact path. The API surface lives under ``/v1``.
HEALTH_PATH = "/health"

meta_bp = Blueprint("meta", __name__)


def _service() -> MetaAdsService:
    """Return the ``MetaAdsService`` wired onto the app at startup (or injected in tests)."""
    service: MetaAdsService = current_app.extensions["meta_service"]
    return service


def _ok(response: Any) -> tuple[Response, int]:
    """Serialize a ``ServiceResponse`` to ``(json, 200)``."""
    return jsonify(response.to_dict()), 200


def _json_body() -> dict[str, Any]:
    """Parse a required JSON object body, raising INVALID_ARGUMENT on malformed/empty input."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise MetaAdsServiceError(
            "INVALID_ARGUMENT", "request body must be a JSON object", http_status=400
        )
    return body


def _require(value: Any, name: str) -> str:
    """Return ``value`` as a non-empty string or raise INVALID_ARGUMENT naming the field."""
    if not isinstance(value, str) or not value:
        raise MetaAdsServiceError("INVALID_ARGUMENT", f"{name} is required", http_status=400)
    return value


# -- health (auth-exempt) ----------------------------------------------------


@meta_bp.get(HEALTH_PATH)
def health() -> tuple[Response, int]:
    """Liveness probe; returns 200 without auth."""
    return jsonify({"status": "ok"}), 200


# -- account listing ---------------------------------------------------------


@meta_bp.get("/v1/accounts")
def list_accounts() -> tuple[Response, int]:
    """List the configured Meta ad account names and labels."""
    return _ok(_service().list_accounts())


# -- performance -------------------------------------------------------------


@meta_bp.post("/v1/campaigns/performance")
def campaign_performance() -> tuple[Response, int]:
    """Per-entity performance for an account over an absolute date range."""
    body = _json_body()
    return _ok(
        _service().get_campaign_performance(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
            body.get("campaign"),
            body.get("level", "campaign"),
        )
    )


@meta_bp.post("/v1/account/totals")
def account_totals() -> tuple[Response, int]:
    """Account-wide totals for an account over an absolute date range."""
    body = _json_body()
    return _ok(
        _service().get_account_totals(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
        )
    )


# -- budgets -----------------------------------------------------------------


@meta_bp.post("/v1/budgets")
def budgets() -> tuple[Response, int]:
    """Campaign/ad-set budgets joined with period spend for pacing."""
    body = _json_body()
    return _ok(
        _service().get_budgets(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
            body.get("level", "campaign"),
        )
    )


# -- over-time series --------------------------------------------------------


@meta_bp.post("/v1/performance/timeseries")
def performance_timeseries() -> tuple[Response, int]:
    """Bucketed over-time series for an account over an absolute date range."""
    body = _json_body()
    return _ok(
        _service().get_performance_over_time(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
            body.get("interval", "daily"),
            body.get("level", "account"),
        )
    )


# -- period-over-period ------------------------------------------------------


@meta_bp.post("/v1/compare")
def compare_periods() -> tuple[Response, int]:
    """Compare account totals for a current period against a prior period."""
    body = _json_body()
    return _ok(
        _service().compare_periods(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
            body.get("prior_start_date"),
            body.get("prior_end_date"),
        )
    )


# -- breakdowns (demographics / placements / geography) ----------------------


@meta_bp.post("/v1/breakdown/demographics")
def breakdown_demographics() -> tuple[Response, int]:
    """Performance split by audience demographics (age/gender)."""
    body = _json_body()
    return _ok(
        _service().get_demographics(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
            body.get("breakdown", "age,gender"),
            body.get("level", "account"),
        )
    )


@meta_bp.post("/v1/breakdown/placements")
def breakdown_placements() -> tuple[Response, int]:
    """Performance split by placement (platform/position/device)."""
    body = _json_body()
    return _ok(
        _service().get_placements(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
            body.get("breakdown", "publisher_platform"),
            body.get("level", "account"),
        )
    )


@meta_bp.post("/v1/breakdown/geography")
def breakdown_geography() -> tuple[Response, int]:
    """Performance split by geography (country/region)."""
    body = _json_body()
    return _ok(
        _service().get_geography(
            body.get("account"),
            _require(body.get("start_date"), "start_date"),
            _require(body.get("end_date"), "end_date"),
            body.get("breakdown", "country"),
            body.get("level", "account"),
        )
    )
