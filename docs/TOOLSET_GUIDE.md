# Toolset Guide — Meta Ads MCP Tool

A practical guide to every tool: what each toolset does, how to call it (MCP **and** REST), what
it returns, and **which metrics are available from each**. Companion to [BRD](BRD.md) /
[TRD](TRD.md).

| | |
|---|---|
| **Tools** | 9 MCP tools / 11 REST endpoints |
| **Status** | Delivered & live-verified (2026-06-19) |
| **Pinned Graph API** | v23.0 |

---

## How to read this guide

- Every reporting tool takes an optional **`account`** (canonical name). It's optional when one
  account is configured (defaults to it), **required** when several are.
- Dates are absolute ISO (`YYYY-MM-DD`), inclusive.
- **`level`** ∈ `account` · `campaign` · `adset` · `ad`.
- Every successful response is the same envelope:
  ```json
  { "data": { … }, "metadata": { "account", "period", "graph_version",
    "attribution_basis", "currency", "latency_ms" }, "warnings": [ … ] }
  ```
- Figures reflect the **Ads Manager default attribution** (recorded in `attribution_basis`,
  surfaced as a warning). Conversions/ROAS use each account's configured **conversion action**.

---

## The metric block (shared by all performance tools)

All performance and breakdown tools return this same 13-field block per row. Rate fields are
**`null`** when their denominator is zero (undefined, not `0`).

| Metric | Definition | Type |
|---|---|---|
| `impressions` | Times ads were shown | count |
| `clicks` | Clicks | count |
| `spend` | Amount spent (account currency) | money |
| `reach` | Unique people reached | count |
| `frequency` | impressions ÷ reach | ratio |
| `ctr` | clicks ÷ impressions | rate |
| `cpc` | spend ÷ clicks | money |
| `cpm` | spend ÷ impressions × 1000 | money |
| `conversions` | Count of the account's conversion action | count |
| `cvr` | conversions ÷ clicks | rate |
| `cac` | spend ÷ conversions (cost to acquire) | money |
| `conversion_value` | Value of the conversion action | money |
| `roas` | conversion_value ÷ spend (return on ad spend) | ratio |

> `conversions`, `conversion_value`, `cvr`, `cac`, `roas` are **`0`/`null` for accounts or
> campaigns with no purchase pixel** (e.g. traffic/engagement campaigns) — expected, not a bug.

---

## Toolset matrix

| Toolset | Tool(s) | Returns | Metric block? |
|---|---|---|---|
| **1. Account Discovery** | `meta_list_accounts` | Names + labels | — |
| **2. Performance** | `meta_get_campaign_performance`, `meta_get_account_totals` | Per-entity rows / one rollup | ✅ full 13 |
| **3. Budget & Pacing** | `meta_get_budgets` | Budget vs spend per entity | budget fields (not the metric block) |
| **4. Trends** | `meta_get_performance_over_time` | One row per time bucket | ✅ full 13 |
| **5. Comparison** | `meta_compare_periods` | Current vs prior per metric | ✅ 12 compared |
| **6. Breakdowns** | `meta_get_demographics`, `meta_get_placements`, `meta_get_geography` | One row per dimension bucket | ✅ full 13 |

---

## 1. Account Discovery

### `meta_list_accounts` · `GET /v1/accounts`
**What it does:** lists the configured ad accounts by canonical name + human label. **Never**
returns account IDs or tokens.
**Args:** none.
**Returns:** `{ "accounts": [ { "name", "label" } ] }`.
**Metrics:** none — this is the entry point to discover what `account` values you can pass.

---

## 2. Performance

### `meta_get_campaign_performance` · `POST /v1/campaigns/performance`
**What it does:** per-entity performance over a date range, at the chosen `level` (campaign by
default; ad-set / ad for drill-down).
**Args:** `start_date`, `end_date` (required) · `account`, `campaign` (filter to one entity id),
`level` (optional).
**Returns:** `{ "rows": [ { level, id, name, …metrics } ], "row_count" }`.
**Metrics available:** the **full 13-metric block** per entity.
**Creative links (✨ `level=ad` only):** each ad row also includes
- `thumbnail_url` — direct creative image (≈400px)
- `permalink` — viewable ad link (Instagram permalink, else a Facebook post URL)

### `meta_get_account_totals` · `POST /v1/account/totals`
**What it does:** one aggregated rollup of every metric for the whole account over the range.
Spend/clicks/impressions/conversions/value are summed; **reach is non-additive** (reported
conservatively); rates are recomputed from the summed counts.
**Args:** `start_date`, `end_date` (required) · `account`.
**Returns:** a single `{ level: "account", id: null, name: null, …metrics }` record.
**Metrics available:** the **full 13-metric block** (account-wide).

---

## 3. Budget & Pacing

### `meta_get_budgets` · `POST /v1/budgets`
**What it does:** reads campaign or ad-set **budgets** (from the objects, not Insights) and joins
them with period **spend** for pacing.
**Args:** `start_date`, `end_date` (required) · `account`, `level` (`campaign` default, or
`adset`).
**Returns:** `{ "rows": [ { level, id, name, status, daily_budget, lifetime_budget, spend,
utilization } ], "row_count" }`.
**Metrics available (budget fields, not the standard block):**

| Field | Meaning |
|---|---|
| `daily_budget` / `lifetime_budget` | Configured budget (account currency; minor units ÷ 100). |
| `status` | Entity delivery status. |
| `spend` | Spend over the requested period. |
| `utilization` | spend ÷ active budget (lifetime if set, else daily); `null` if no budget. |

---

## 4. Trends

### `meta_get_performance_over_time` · `POST /v1/performance/timeseries`
**What it does:** the metric block **bucketed over time** — one row per interval.
**Args:** `start_date`, `end_date` (required) · `account`, `interval`
(`daily` default · `weekly` · `monthly`), `level`.
**Returns:** `{ interval, level, "points": [ { date_start, date_stop, …metrics } ], point_count }`
ordered by date.
**Metrics available:** the **full 13-metric block** per time bucket.

---

## 5. Comparison

### `meta_compare_periods` · `POST /v1/compare`
**What it does:** account totals for a current period vs a prior period, per-metric absolute and
percent deltas. Prior window **auto-derives** to the equal-length window immediately before
`start_date`, or supply `prior_start_date` + `prior_end_date` together to override.
**Args:** `start_date`, `end_date` (required) · `account`, `prior_start_date`, `prior_end_date`.
**Returns:** `{ current_period, prior_period, "comparisons": [ { metric, current, prior,
absolute_delta, percent_delta } ] }`.
**Metrics available (12 compared):** `spend`, `impressions`, `clicks`, `reach`, `conversions`,
`conversion_value`, `ctr`, `cpc`, `cpm`, `cvr`, `cac`, `roas` (a rate is compared only when
defined in both periods; `percent_delta` is `null` when the prior value is 0).

---

## 6. Breakdowns

Same 13-metric block as Performance, **split by a dimension** — one row per bucket, with the
dimension value(s) prepended. Conversions/ROAS are attributed **per bucket**. Use `level` to
break a single campaign/ad-set/ad down rather than the whole account (ad-set/ad routes through
async Insights jobs automatically).

> Only **combinations verified valid against the live Insights edge with conversion data** are
> offered. Meta rejects some breakdown/level/metric combos; any rejection surfaces as a normal
> upstream error.

### `meta_get_demographics` · `POST /v1/breakdown/demographics`
**What it does:** performance split by audience demographics.
**`breakdown` (default `age,gender`):** `age` · `gender` · `age,gender`.
**Row dimensions:** `age` and/or `gender` keys + full metric block.

### `meta_get_placements` · `POST /v1/breakdown/placements`
**What it does:** performance split by where the ad ran.
**`breakdown` (default `publisher_platform`):**
- `publisher_platform` — Facebook · Instagram · Messenger · Audience Network · Threads
- `impression_device` — device type
- `publisher_platform,platform_position` — platform **+** position (feed / reels / stories / …)
> ⚠️ Standalone `platform_position` is **not** offered — Meta rejects it alongside conversion
> data (`#100`). Use the `publisher_platform,platform_position` pairing for position.
**Row dimensions:** the chosen placement key(s) + full metric block.

### `meta_get_geography` · `POST /v1/breakdown/geography`
**What it does:** performance split by location.
**`breakdown` (default `country`):** `country` · `region`.
**Row dimensions:** `country` or `region` key + full metric block.

**Args (all three):** `start_date`, `end_date` (required) · `account`, `breakdown`, `level`.
**Returns (all three):** `{ breakdown, level, "rows": [ { level, id, name, <dimensions…>,
…metrics } ], "row_count" }`.

---

## Quick reference — MCP tool ↔ REST route

| MCP tool | REST | Toolset |
|---|---|---|
| `meta_list_accounts` | `GET /v1/accounts` | Discovery |
| `meta_get_campaign_performance` | `POST /v1/campaigns/performance` | Performance |
| `meta_get_account_totals` | `POST /v1/account/totals` | Performance |
| `meta_get_budgets` | `POST /v1/budgets` | Budget & Pacing |
| `meta_get_performance_over_time` | `POST /v1/performance/timeseries` | Trends |
| `meta_compare_periods` | `POST /v1/compare` | Comparison |
| `meta_get_demographics` | `POST /v1/breakdown/demographics` | Breakdowns |
| `meta_get_placements` | `POST /v1/breakdown/placements` | Breakdowns |
| `meta_get_geography` | `POST /v1/breakdown/geography` | Breakdowns |
| — | `GET /health` | (liveness, no auth) |

REST: every request needs `X-API-Key: <REST_API_KEY>` except `/health`.

---

## Worked examples (questions → tool)

| You want to know… | Use |
|---|---|
| "Which campaigns/ads perform, and a link to each creative?" | `meta_get_campaign_performance` (`level=ad`) |
| "What's my overall spend / ROAS this month?" | `meta_get_account_totals` |
| "Am I pacing to budget?" | `meta_get_budgets` |
| "Is spend/ROAS trending up week over week?" | `meta_get_performance_over_time` (`interval=weekly`) |
| "How does this month compare to last?" | `meta_compare_periods` |
| "Who is buying — which age/gender?" | `meta_get_demographics` |
| "Facebook vs Instagram? Feed vs Reels?" | `meta_get_placements` (`publisher_platform` / `…,platform_position`) |
| "Which regions convert?" | `meta_get_geography` |
