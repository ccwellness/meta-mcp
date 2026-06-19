# Meta Ads MCP Tool

A Python [Model Context Protocol](https://modelcontextprotocol.io) server that lets an AI
assistant (or any MCP client) retrieve and analyze **Meta (Facebook / Instagram) advertising
performance** across one or more ad accounts — without anyone logging into Ads Manager or
handling raw account IDs and tokens. The same logic is also exposed as a Flask REST API for
hosted/team use.

Accounts are addressed by short **canonical names** (e.g. `acme`); access tokens live only in a
local `.env`, never in chat, code, logs, or responses.

## Documentation

- **[docs/TOOLSET_GUIDE.md](docs/TOOLSET_GUIDE.md)** — every tool, what it does, and the metrics
  available from each (start here to use the tools).
- **[docs/BRD.md](docs/BRD.md)** — business requirements, as built.
- **[docs/TRD.md](docs/TRD.md)** — technical architecture and decisions, as built.

## Architecture

```
MCP client (AI assistant / IDE)        REST client (curl / service)
            │  stdio (JSON-RPC)                    │  HTTP + X-API-Key
            ▼                                      ▼
      server.py (MCP)                        api/ (Flask)
            └──────────────────┬───────────────────┘
                        MetaAdsService            ← account resolution, metric math,
                        (meta_ads/service.py)        budget pacing, period-over-period
            ┌──────────────────┴───────────────────┐
     MetaClient (client.py)                AccountRegistry (registry.py)
     httpx → graph.facebook.com/<version>/   accounts.toml → {account_id, token, ...}
```

Both transports call the **one** `MetaAdsService`, so REST and MCP return identical data by
construction. The service has no HTTP knowledge; only `MetaClient` speaks to the Graph API, and
only `config`/`registry` read token material.

## Prerequisites

- **Python 3.11+**.
- A **Meta app** with Marketing API access (Standard/Advanced tier via App Review for
  production query volume).
- A **Business Manager system user token** (non-expiring) per ad account, with the
  `ads_read` and `read_insights` scopes. (Read-only — this tool never writes to Meta.)
- The account IDs (`act_<digits>`) you want to report on.

## Install

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows ;  source .venv/bin/activate on macOS/Linux
pip install --require-hashes -r requirements.txt
```

For development (editing dependencies), edit `requirements.in` then recompile the lockfile:

```bash
pip-compile --generate-hashes --output-file=requirements.txt requirements.in
```

## Configure

Two files. **`accounts.toml`** is the non-secret manifest (safe to commit); **`.env`** holds the
tokens (git-ignored). Both are auto-discovered from your per-user config dir or the repo root —
see `meta_ads/paths.py`.

`accounts.toml`:

```toml
[acme]
account_id = "act_1234567890"
token_env = "META_ACME_TOKEN"                              # name of the env var, not the token
conversion_action = "offsite_conversion.fb_pixel_purchase" # used for conversions/CVR/CAC/ROAS
label = "Acme Storefront"
```

`.env` (copy from `.env.example`):

```bash
META_ACME_TOKEN=EAAG...your_system_user_token...
REST_API_KEY=a_long_random_string        # only needed for the REST API
```

| Variable | Default | Purpose |
|---|---|---|
| `META_<NAME>_TOKEN` | — | Access token for an account (name referenced by `token_env`). |
| `REST_API_KEY` | — | Shared secret for the Flask REST API (required only for REST). |
| `META_GRAPH_VERSION` | `v23.0` | Pinned Graph API version. |
| `META_BASE_URL` | `https://graph.facebook.com` | Graph API base URL. |
| `META_MAX_RETRIES` | `3` | Retry budget for transient/throttled responses. |
| `META_ASYNC_POLL_ATTEMPTS` | `20` | Poll budget for asynchronous Insights jobs. |
| `META_ASYNC_POLL_INTERVAL` | `2` | Base seconds between async polls (grows exponentially). |
| `REST_HOST` / `REST_PORT` | `127.0.0.1` / `8080` | REST bind address. |
| `ACCOUNTS_FILE` | auto | Explicit path to `accounts.toml`. |

> The default `META_GRAPH_VERSION` is pinned; verify it is a currently-supported Graph API
> version before deploying, and bump it deliberately per Meta's deprecation calendar.

## Run the MCP server

```bash
python server.py
```

Register it with your MCP client (`.mcp.json`):

```json
{
  "mcpServers": {
    "meta-ads-api": {
      "command": "python",
      "args": ["C:\\Users\\jodom\\projects\\meta-mcp\\server.py"]
    }
  }
}
```

### Tools

| Tool | Required args | Optional args | Returns |
|---|---|---|---|
| `meta_list_accounts` | — | — | Canonical names + labels (no ids/tokens). |
| `meta_get_campaign_performance` | `start_date`, `end_date` | `account`, `campaign`, `level` | Per-entity metrics (campaign default; adset/ad drill-down). At `level=ad`, rows also carry `thumbnail_url` + `permalink`. |
| `meta_get_account_totals` | `start_date`, `end_date` | `account` | Account-wide rollup of every metric. |
| `meta_get_budgets` | `start_date`, `end_date` | `account`, `level` | Daily/lifetime budgets + spend-vs-budget utilization. |
| `meta_get_performance_over_time` | `start_date`, `end_date` | `account`, `interval`, `level` | Metrics bucketed by `daily`/`weekly`/`monthly`. |
| `meta_compare_periods` | `start_date`, `end_date` | `account`, `prior_start_date`, `prior_end_date` | Per-metric current vs. prior with abs/% deltas. |
| `meta_get_demographics` | `start_date`, `end_date` | `account`, `breakdown`, `level` | Metrics split by `age`, `gender`, or `age,gender`. |
| `meta_get_placements` | `start_date`, `end_date` | `account`, `breakdown`, `level` | Metrics split by `publisher_platform`, `impression_device`, or `publisher_platform,platform_position` (position needs the pairing; standalone `platform_position` is rejected with conversion data). |
| `meta_get_geography` | `start_date`, `end_date` | `account`, `breakdown`, `level` | Metrics split by `country` or `region`. |

`account` is optional when exactly one account is configured; required when several are. Dates
are absolute ISO (`YYYY-MM-DD`). `level` is one of `account`/`campaign`/`adset`/`ad`.

### Metrics

All figures follow Ads Manager definitions so they reconcile: `impressions`, `clicks`, `spend`,
`reach`, `frequency`, `ctr` (= clicks/impressions), `cpc` (= spend/clicks), `cpm`
(= spend/impressions × 1000), `conversions`, `cvr` (= conversions/clicks), `cac`
(= spend/conversions), `conversion_value`, and `roas` (= conversion_value/spend). Rate fields are
`null` when their denominator is zero. `conversions`/`conversion_value` come from each account's
configured `conversion_action`.

### Breakdowns

`meta_get_demographics`, `meta_get_placements`, and `meta_get_geography` return the same metric
block split by a `breakdown` dimension — one flat row per bucket (e.g. one row per `age`×`gender`
combination), with the dimension values prepended to each row. Conversions/ROAS are attributed
per bucket. Use `level` to break a single campaign/ad-set/ad down rather than the whole account
(ad-set/ad level is routed through async Insights jobs automatically). Only known-valid
breakdown values are offered per tool; Meta rejects some breakdown/level/metric combinations, and
any such rejection surfaces as a normal upstream error.

## Run the REST API

```bash
# Development
flask --app api run --host 127.0.0.1 --port 8080
# Production (Linux/container)
gunicorn --workers 2 "api:create_app()"
```

Every request needs an `X-API-Key: <REST_API_KEY>` header except `/health`.

| Method & path | Body / behavior |
|---|---|
| `GET /health` | Liveness probe (no auth). |
| `GET /v1/accounts` | List configured accounts. |
| `POST /v1/campaigns/performance` | `{account?, start_date, end_date, campaign?, level?}` |
| `POST /v1/account/totals` | `{account?, start_date, end_date}` |
| `POST /v1/budgets` | `{account?, start_date, end_date, level?}` |
| `POST /v1/performance/timeseries` | `{account?, start_date, end_date, interval?, level?}` |
| `POST /v1/compare` | `{account?, start_date, end_date, prior_start_date?, prior_end_date?}` |
| `POST /v1/breakdown/demographics` | `{account?, start_date, end_date, breakdown?, level?}` |
| `POST /v1/breakdown/placements` | `{account?, start_date, end_date, breakdown?, level?}` |
| `POST /v1/breakdown/geography` | `{account?, start_date, end_date, breakdown?, level?}` |

```bash
curl http://127.0.0.1:8080/health
curl -H "X-API-Key: $REST_API_KEY" http://127.0.0.1:8080/v1/accounts
curl -X POST -H "X-API-Key: $REST_API_KEY" -H "Content-Type: application/json" \
     -d '{"account":"acme","start_date":"2025-01-01","end_date":"2025-01-31"}' \
     http://127.0.0.1:8080/v1/campaigns/performance
```

### Response envelope

```json
{
  "data": { "...": "..." },
  "metadata": {
    "account": "acme",
    "period": {"start_date": "2025-01-01", "end_date": "2025-01-31"},
    "graph_version": "v23.0",
    "attribution_basis": "ads_manager_default",
    "currency": "USD",
    "latency_ms": 412.3
  },
  "warnings": ["..."]
}
```

Errors return `{"error": {"code": "...", "message": "...", "details": {...}}}` with a matching
HTTP status (REST) or the same envelope as tool output (MCP).

## Attribution, quotas, and large pulls

- **Attribution**: figures mirror the Ads Manager default presentation (recorded as
  `attribution_basis` and surfaced as a warning). Numbers reconcile with Ads Manager within
  normal attribution variance.
- **Budgets** are read from campaign/ad-set objects (not the Insights edge), converted from
  Meta's minor currency units (assumes 2 decimals), and joined with period spend for pacing.
- **Rate limits**: the client reads `X-Business-Use-Case-Usage` and paces above ~80%, retries
  throttling errors (codes 17/4/32/613/80000+) with backoff, and surfaces `RATE_LIMITED` when
  exhausted.
- **Large reports**: ad-set/ad level or ranges over ~92 days are routed through asynchronous
  Insights jobs (`run_async`), polled to completion.

## Development

```bash
ruff check .            # lint
ruff format .           # format
mypy meta_ads server.py api   # type-check (strict on meta_ads)
pytest -m "not integration" --cov=meta_ads --cov-report=term-missing   # tests + coverage gate (>=80%)
python live_smoke.py [account]   # live connectivity check (requires real .env + accounts.toml)
pre-commit install --hook-type commit-msg --hook-type pre-commit
```

Held to the 10QReview coding standards (guard clauses, explicit error handling, no hardcoded
secrets, structured logging, pinned/hashed dependencies, ≥80% coverage on the business core).
