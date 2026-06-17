"""Environment configuration loading and fail-fast validation.

Loads all service configuration once at startup into an immutable ``Config`` and validates
its *shape* before any transport binds. Secrets are read from the environment only (NFR-S,
CS-009); this module never opens a Meta connection. The Graph API ``graph_version`` is pinned
centrally here so every request path the client builds carries the same API version.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import structlog
from dotenv import load_dotenv

from meta_ads.errors import MetaAdsServiceError
from meta_ads.paths import accounts_file_candidates, env_file_candidates

log = structlog.get_logger(__name__)

# Pinned Graph API version. Every request path is ``/{graph_version}/...`` so an upstream API
# change never silently alters our response shapes. Bumping it is a deliberate, reviewed change
# (track Meta's deprecation calendar), not a casual environment toggle. NOTE: verify this is a
# currently-supported version before release — Meta deprecates roughly two-year-old versions.
_DEFAULT_GRAPH_VERSION = "v23.0"
_DEFAULT_BASE_URL = "https://graph.facebook.com"
_DEFAULT_REST_HOST = "127.0.0.1"
_DEFAULT_REST_PORT = 8080
_DEFAULT_MAX_RETRIES = 3
# Async Insights jobs: how many times to poll the report run, and the base seconds between
# polls (the client adds exponential backoff). Bounded so a stuck job fails cleanly.
_DEFAULT_ASYNC_POLL_ATTEMPTS = 20
_DEFAULT_ASYNC_POLL_INTERVAL = 2


@dataclass(frozen=True)
class Config:
    """Immutable, validated service configuration."""

    graph_version: str
    base_url: str
    rest_api_key: str | None
    rest_host: str
    rest_port: int
    max_retries: int
    async_poll_attempts: int
    async_poll_interval: int
    accounts_file: Path | None


def _get_int(env: Mapping[str, str], key: str, default: int) -> int:
    """Parse an int env var, raising CONFIG_ERROR on a malformed value (never silent)."""
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise MetaAdsServiceError(
            "CONFIG_ERROR",
            f"{key} must be an integer",
            http_status=500,
        ) from None


def _resolve_accounts_file(env: Mapping[str, str]) -> Path | None:
    """Return the accounts manifest path: explicit ``ACCOUNTS_FILE`` else first candidate."""
    explicit = env.get("ACCOUNTS_FILE")
    if explicit and explicit.strip():
        return Path(explicit)
    for candidate in accounts_file_candidates():
        if candidate.is_file():
            return candidate
    return None


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Build ``Config`` from a mapping (defaults to ``os.environ``).

    Loads ``.env`` via python-dotenv (highest-priority existing candidate) when reading the
    real environment; tests inject ``env`` to avoid mutating the process environment. A real
    environment variable always wins over the ``.env`` (``override=False``).
    """
    if env is None:
        for candidate in env_file_candidates():
            if candidate.is_file():
                load_dotenv(candidate)
                break
        env = os.environ

    return Config(
        graph_version=(env.get("META_GRAPH_VERSION") or _DEFAULT_GRAPH_VERSION).strip(),
        base_url=(env.get("META_BASE_URL") or _DEFAULT_BASE_URL).strip().rstrip("/"),
        rest_api_key=env.get("REST_API_KEY"),
        rest_host=env.get("REST_HOST") or _DEFAULT_REST_HOST,
        rest_port=_get_int(env, "REST_PORT", _DEFAULT_REST_PORT),
        max_retries=_get_int(env, "META_MAX_RETRIES", _DEFAULT_MAX_RETRIES),
        async_poll_attempts=_get_int(env, "META_ASYNC_POLL_ATTEMPTS", _DEFAULT_ASYNC_POLL_ATTEMPTS),
        async_poll_interval=_get_int(env, "META_ASYNC_POLL_INTERVAL", _DEFAULT_ASYNC_POLL_INTERVAL),
        accounts_file=_resolve_accounts_file(env),
    )


def validate_config(cfg: Config, *, require_rest: bool = False) -> None:
    """Fail-fast validation of config shape.

    Raises ``MetaAdsServiceError(CONFIG_ERROR)`` on any violation so the caller can log a
    redacted message and exit non-zero before serving. ``require_rest`` makes the REST shared
    secret mandatory (the Flask adapter cannot start without it).
    """
    if not cfg.graph_version:
        raise MetaAdsServiceError(
            "CONFIG_ERROR", "Graph API version must be a non-empty string", http_status=500
        )
    if cfg.max_retries < 0:
        raise MetaAdsServiceError(
            "CONFIG_ERROR", "META_MAX_RETRIES must not be negative", http_status=500
        )
    if cfg.async_poll_attempts < 1:
        raise MetaAdsServiceError(
            "CONFIG_ERROR", "META_ASYNC_POLL_ATTEMPTS must be at least 1", http_status=500
        )
    if require_rest and not cfg.rest_api_key:
        raise MetaAdsServiceError(
            "CONFIG_ERROR",
            "REST_API_KEY environment variable is not set; REST API cannot start",
            http_status=500,
        )

    log.info(
        "config.validated",
        graph_version=cfg.graph_version,
        accounts_file=str(cfg.accounts_file) if cfg.accounts_file else None,
        max_retries=cfg.max_retries,
    )
