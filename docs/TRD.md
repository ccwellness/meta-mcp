# Technical Requirements Document — Meta Ads MCP Tool

| | |
|---|---|
| **Component** | `meta-ads-api` |
| **Status** | **Delivered & live-verified** (as-built) |
| **Last updated** | 2026-06-19 |
| **Language / runtime** | Python 3.11+ (CI/dev on 3.14) |
| **Pinned Graph API** | v23.0 (`META_GRAPH_VERSION`) |
| **Tests / coverage** | 134 tests, 90.4% on `meta_ads`; ruff + mypy clean |

Maps to [BRD.md](BRD.md). This document records the architecture and technical decisions **as
built**, including the post-v1 breakdown tools and creative enrichment.

---

## 1. Architecture

One business core behind two transports — this is what makes MCP and REST identical (**AC-2**).

```
MCP client (AI assistant / IDE)         REST client (curl / service)
        │  stdio (JSON-RPC)                       │  HTTP + X-API-Key
        ▼                                         ▼
   server.py (MCP adapter)                  api/ (Flask adapter)
   9 tools → handlers                       11 endpoints → handlers
        └──────────────────┬────────────────────┘
                  MetaAdsService  (meta_ads/service.py)
        account resolution · validation · metric math · sync/async decision
        ┌──────────────────┼────────────────────┐
   MetaClient            metrics.py          AccountRegistry
   (client.py)           schemas.py          (registry.py)
   httpx → Graph API     errors.py           accounts.toml + env
```

**Layering rule:** only `MetaClient` knows Meta speaks HTTP; only `config`/`registry` read token
material; the adapters contain **no** business logic (they translate transport in/out only).
`schemas.py` has no httpx import, so models stay trivially serializable on both transports.

## 2. Components

| Module | Responsibility |
|---|---|
| `server.py` | MCP stdio adapter. Declares **9 tools**, dispatches to handlers, renders `ServiceResponse`/error as `TextContent` JSON. Blocking service calls run via `asyncio.to_thread`. |
| `api/__init__.py` | Flask app factory: wires the service onto `app.extensions`, installs `X-API-Key` auth hook (exempts `/health`) and the `MetaAdsServiceError` → JSON error handler. |
| `api/routes.py` | REST blueprint: **11 endpoints** (`/health`, `/v1/accounts`, 9 POST report routes), thin translators over the service. |
| `meta_ads/service.py` | `MetaAdsService` — the sole orchestrator. Resolves account → builds Insights params → calls client → computes metrics → returns `ServiceResponse`. Owns the sync-vs-async decision. |
| `meta_ads/client.py` | `MetaClient` — the only HTTP owner. Auth, cursor pagination, retry/backoff, BUC pacing, async Insights jobs. Returns plain dicts; no httpx object leaks upward. |
| `meta_ads/registry.py` | Canonical-name → `AccountConfig` (id, token, conversion action, label). Resolves token env vars at load (**fail-fast**). |
| `meta_ads/config.py` | Loads + validates immutable `Config` from env (`.env` via python-dotenv). Pins `graph_version`. |
| `meta_ads/paths.py` | Cross-platform discovery of `.env` and `accounts.toml` (per-user config dir → frozen → repo root). |
| `meta_ads/metrics.py` | Single source of truth for Insights field names, derived-metric math, and the breakdown vocabulary. |
| `meta_ads/schemas.py` | Frozen, JSON-serializable result dataclasses (the service↔adapter contract). |
| `meta_ads/errors.py` | `MetaAdsServiceError` + `map_exception` — the single, redacting translation point for failures. |

## 3. Data flow (a performance query)

1. Adapter receives a tool call / HTTP POST → translates args → `MetaAdsService` method.
2. Service `resolve(account)` → `AccountConfig` (id + token + conversion action).
3. Service validates level / period / breakdown; builds Insights params.
4. `_timed_insights` decides sync (`get_paginated`) vs async (`run_insights_async`) and times it.
5. `metrics.build_performance_metrics` computes the 13-metric block per row.
6. Rows shaped into `PerformanceRow` / `BreakdownRow`; ad-level rows enriched with creative.
7. `ServiceResponse(data, metadata, warnings)` → adapter serializes (`to_dict`).

## 4. Result schemas (`schemas.py`)

All frozen dataclasses with hand-written `to_dict()`; rate fields serialize as `null` when
undefined (**CS-016**).

- `PerformanceMetrics` — the 13-metric block (flattened into rows).
- `PerformanceRow` — `level, id, name, <metrics…>`; **optional `creative`** dict
  (`thumbnail_url`, `permalink`) merged in **only for ad-level rows**.
- `BreakdownRow` — `level, id, name, <dimension keys…>, <metrics…>` (one flat record per bucket).
- `BudgetPacingRow` — `level, id, name, status, daily_budget, lifetime_budget, spend, utilization`.
- `TimeSeriesPoint` — `date_start, date_stop, <metrics…>`.
- `PeriodComparisonRow` — `metric, current, prior, absolute_delta, percent_delta`.
- `ResponseMeta` — `account, period, graph_version, attribution_basis, currency, latency_ms`.
- `ServiceResponse` — `{ data, metadata, warnings[] }` (the success envelope).

## 5. Error model & taxonomy (`errors.py`)

`map_exception` is the single translation point; messages are **redacted by construction** — an
unclassified failure forwards only a static message, so no URL/token/stack trace escapes
(**NFR-S**). The two sanctioned broad-except boundaries (**CS-007**) are `server.py:call_tool`
and the Flask error handler; both log raw detail **server-side only**.

| Code | HTTP | Meaning |
|---|---|---|
| `INVALID_ARGUMENT` | 400 | Bad date/level/breakdown or missing required field. |
| `UNKNOWN_TOOL` | 400 | MCP tool name not registered. |
| `MISSING_API_KEY` / `INVALID_API_KEY` | 401 / 403 | REST auth. |
| `INVALID_TOKEN` | 401 | Meta token rejected. |
| `PERMISSION_DENIED` | 403 | Account/asset not accessible to the token. |
| `UNKNOWN_ACCOUNT` | 404 | Canonical name not configured (lists available names). |
| `NOT_FOUND` | 404 | Missing Meta object. |
| `RATE_LIMITED` | 429 | Throttling (Meta codes 4/17/32/613/80000+), after retries. |
| `UPSTREAM_ERROR` | 502 | Non-2xx / non-JSON upstream fault. |
| `UPSTREAM_TIMEOUT` | 504 | No response within budget / async job timeout. |
| `CONFIG_ERROR` | 500 | Bad/missing manifest or env at startup. |
| `INTERNAL_ERROR` | 500 | Unclassified (redacted). |

Envelope: `{"error": {"code": "...", "message": "...", "details": {…}?}}`.

## 6. Configuration & secrets

- **`accounts.toml`** — non-secret manifest (canonical name → `account_id`, `token_env`,
  `conversion_action`, `label`). Safe to commit; the repo ships **placeholders**.
- **`.env`** — git-ignored; holds `META_<NAME>_TOKEN` per account + `REST_API_KEY`. Secrets in
  the environment only (**CS-009 / NFR-S**).
- **Discovery priority** (`paths.py`): per-user config dir (`%APPDATA%\meta-mcp\` on Windows) →
  frozen dir → repo root. The first existing file wins (not merged). *Operational note:* the live
  CMHE manifest lives in the per-user dir so the repo stays generic.
- Tunables (env, defaults shown): `META_GRAPH_VERSION=v23.0`, `META_MAX_RETRIES=3`,
  `META_ASYNC_POLL_ATTEMPTS=20`, `META_ASYNC_POLL_INTERVAL=2`, `REST_HOST/PORT`.

## 7. Meta Graph API integration

- **Versioned root**: every request targets `/{graph_version}/…`; one pooled `httpx.Client` per
  token (never shared across accounts).
- **Pagination**: follows `paging.next` verbatim, bounded by `_MAX_PAGES=100`; page size 500.
- **Retry/backoff**: retries 429/5xx and throttling 4xx (by `error.code`) with exponential
  backoff + jitter, honoring `Retry-After`. Budget `META_MAX_RETRIES`.
- **Rate pacing**: reads `X-Business-Use-Case-Usage`; sleeps when peak usage ≥ 80%.
- **Async Insights jobs**: ad-set/ad level **or** span > 92 days → `run_async=true`, polled to
  completion (bounded), then results fetched paginated. Single-query cap 37 months.
- **Breakdowns** (post-v1): passed as the `breakdowns` query param; dimension values return as
  top-level row keys and flow through the client unmodified. `actions`/`action_values` remain
  split per bucket, so per-bucket conversions/ROAS need no special handling.
  - ⚠️ **Known constraint (discovered via live verification):** standalone `platform_position`
    is rejected with conversion data — `(#100) combination of (action_type, platform_position)
    is invalid`. The allowed set therefore offers `publisher_platform`, `impression_device`, and
    the `publisher_platform,platform_position` **pairing** (which is valid), not the standalone.
- **Creative join** (post-v1): at `level=ad`, one extra `/{account}/ads` read fetches
  `creative{thumbnail_url, instagram_permalink_url, effective_object_story_id}` (thumbnail sized
  400px), joined to performance rows by `ad_id`. Permalink = Instagram link if present, else a
  Facebook URL built from `effective_object_story_id`.

## 8. Coding standards (cited in source)

| ID | Standard |
|---|---|
| **CS-007** | Exactly two sanctioned broad-except boundaries (the two adapters); no exception escapes a transport. |
| **CS-009** | Secrets read from the environment only; never hardcoded. |
| **CS-016** | Undefined rates report `None` ("n/a"), never a misleading `0.0`. |
| **AC-2** | Both transports call the one service; no business logic in adapters. |
| **NFR-S** | Redaction, fail-fast credential resolution, no token in any output. |

Plus: guard clauses, explicit error handling, structured logging (`structlog` to **stderr** so
stdout stays a clean JSON-RPC channel), pinned + hash-locked dependencies.

## 9. Testing

| Suite | Covers |
|---|---|
| `test_service.py` | Metric math, account resolution, sync/async routing, breakdowns, creative enrichment. Uses a hand-written `FakeClient` returning raw Meta-shaped dicts. |
| `test_metrics.py` | Pure metric/field/breakdown-key functions. |
| `test_server.py` | MCP `list_tools` (9 tools) + dispatch + enum schemas + no-token-leak. |
| `test_api.py` | REST auth, every endpoint, error mapping, AC-2 parity, no-token-leak. |
| `test_client.py` | httpx via mock transport — pagination, retry, async jobs, pacing. |
| `test_{config,registry,paths,errors,logging,schemas}.py` | Their units. |
| `live_smoke.py` | Manual end-to-end against the real Graph API (requires real `.env`). |

**Gate:** `pytest -m "not integration" --cov=meta_ads` ≥ 80% (actual 90.4%), `ruff check/format`,
`mypy meta_ads server.py api` (strict on `meta_ads`).

## 10. Deployment

- **MCP**: `python server.py` (stdio); registered in the client's `.mcp.json`. Point the launcher
  at the project venv interpreter so dependencies resolve.
- **REST**: `flask --app api run` (dev) / `gunicorn "api:create_app()"` (prod, Linux/container).
  Requires `REST_API_KEY`.
