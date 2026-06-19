# Business Requirements Document — Meta Ads MCP Tool

| | |
|---|---|
| **Product** | Meta Ads MCP Tool (`meta-ads-api`) |
| **Status** | **Delivered & live-verified** |
| **Document state** | Actuals — reflects the system as built |
| **Last updated** | 2026-06-19 |
| **Pinned Graph API** | v23.0 |

> This is the "as-built" BRD. Requirement IDs (`BR-*`, `AC-*`, `NFR-*`) match the citations in
> the source code. The **Status** column records what was actually delivered, not just intended.

---

## 1. Purpose & vision

Let an AI assistant (or any MCP client) and internal services **retrieve and analyze Meta
(Facebook / Instagram) advertising performance** across one or more ad accounts — without anyone
logging into Ads Manager or handling raw account IDs and access tokens in the conversation.

The same business logic is exposed two ways from a single core: an **MCP stdio server** for
AI assistants and a **Flask REST API** for hosted/team use. Both return identical data by
construction.

## 2. Background & problem

The operator is an **agency** (SoCal Gemini, LLC) reporting on **client** ad accounts (first live
client: Christian Michael Hair Extensions / "CMHE"). Pulling performance manually from Ads
Manager per client is slow and error-prone, and exposing account IDs / tokens in prompts or code
is unacceptable. This tool addresses both: short canonical account names in the conversation,
tokens only in a local environment file, and one consistent metric definition set that reconciles
with Ads Manager.

## 3. Users & stakeholders

| Role | Need |
|---|---|
| **Agency analyst (AI-assisted)** | Ask natural-language questions; get reconciled metrics, breakdowns, and creative links per client. |
| **Agency operator (SoCal Gemini)** | Add/maintain client accounts via a non-secret manifest; keep tokens out of git. |
| **Internal services / dashboards** | Pull the same numbers over authenticated HTTP (REST). |
| **Client (e.g. CMHE)** | Grants read-only Partner access to its ad account; data never leaves the agency boundary unexpectedly. |

## 4. Scope

**In scope (delivered):** read-only reporting — performance, account totals, budgets/pacing,
over-time trends, period-over-period comparison, demographic/placement/geography breakdowns, and
ad-level creative links. Multi-account by canonical name. Both MCP and REST transports.

**Out of scope:** any **write** to Meta (campaign creation, budget edits, pausing). Audience
*targeting definitions* (interests, lookalikes, custom audiences). Cross-channel (Google, TikTok).
Long-term storage / a database — the tool is a live query layer.

## 5. Business requirements (as built)

Each account is addressed by a **canonical name**; the metric block follows Ads Manager
definitions so numbers reconcile (see [TOOLSET_GUIDE](TOOLSET_GUIDE.md) for the full metric list).

| ID | Requirement | Delivered as | Status |
|---|---|---|---|
| **BR-1** | Per-entity performance over an absolute date range, at campaign / ad-set / ad level. | `meta_get_campaign_performance` | ✅ Delivered, live-verified |
| **BR-2** | All metrics follow Ads Manager definitions (impressions, clicks, spend, reach, frequency, CTR, CPC, CPM, conversions, CVR, CAC, conversion value, ROAS). | `meta_ads/metrics.py` | ✅ |
| **BR-2a** | Derived rates are `null` (not `0`) when their denominator is zero. | `safe_rate` | ✅ |
| **BR-3** | Account-wide rollup of every metric (reach is non-additive — reported conservatively, rates recomputed from summed counts). | `meta_get_account_totals`, `aggregate_rows` | ✅ |
| **BR-4** | Campaign / ad-set budgets joined with period spend for pacing (daily + lifetime, utilization). | `meta_get_budgets` | ✅ |
| **BR-5** | Metrics bucketed over time (daily / weekly / monthly). | `meta_get_performance_over_time` | ✅ |
| **BR-6** | Account discovery — list configured accounts by canonical name + label, **never** IDs or tokens. | `meta_list_accounts` | ✅ |
| **BR-7** | Period-over-period comparison with absolute and percent deltas; prior window auto-derived or explicit. | `meta_compare_periods` | ✅ |
| **BR-8** | Performance split by **demographics** (age, gender, age+gender), with per-bucket conversions/ROAS. | `meta_get_demographics` | ✅ Delivered (added post-v1), live-verified |
| **BR-9** | Performance split by **placement** (publisher platform, device, platform+position). | `meta_get_placements` | ✅ Delivered (post-v1), live-verified |
| **BR-10** | Performance split by **geography** (country, region). | `meta_get_geography` | ✅ Delivered (post-v1), live-verified |
| **BR-11** | Ad-level rows carry the creative **thumbnail image URL** and a **viewable permalink**. | `meta_get_campaign_performance` (`level=ad`) | ✅ Delivered (post-v1), live-verified |

**Business rules embedded in the above**
- Conversions / conversion value / CVR / CAC / ROAS derive from **each account's configured
  conversion action** (`conversion_action` in the manifest). CMHE uses
  `offsite_conversion.fb_pixel_purchase`.
- `account` is **optional when exactly one account is configured** (defaults to it) and
  **required when several are**.
- Breakdowns expose only **combinations verified valid against the live Insights edge with
  conversion data** — standalone `platform_position` is intentionally excluded (Meta rejects it
  alongside the action breakdown; the `publisher_platform,platform_position` pairing is offered
  instead). See [TRD §7](TRD.md#7-meta-graph-api-integration).

## 6. Acceptance criteria

| ID | Criterion | Status |
|---|---|---|
| **AC-2** | MCP and REST return **identical data by construction** — both call the one `MetaAdsService`; neither transport contains business logic. | ✅ Enforced by architecture; covered by parity tests (`test_server.py` / `test_api.py` assert the same positional service calls). |
| **AC-Attribution** | Every performance response records `attribution_basis = ads_manager_default` and surfaces an attribution warning so the reader knows the basis. | ✅ |
| **AC-Reconcile** | Figures reconcile with Ads Manager within normal attribution variance. | ✅ Live-verified against CMHE (2026-06-19). |

## 7. Non-functional requirements

| ID | Requirement | Status |
|---|---|---|
| **NFR-S (Security)** | Access tokens live **only** in the environment (a git-ignored `.env`), never in chat, code, logs, responses, or the MCP host config. Account IDs and tokens are never returned by any tool. Errors are redacted so no URL/token/stack trace reaches a caller. | ✅ Verified by no-token-leak tests on both adapters. |
| **NFR-S (Fail-fast)** | A missing credential or malformed manifest **aborts startup**, not the first query. | ✅ `registry` resolves every token var at load. |
| **NFR-Auth (REST)** | Every REST request requires `X-API-Key` except `/health`. | ✅ |
| **NFR-Reliability** | Transient/throttled Meta responses retried with backoff; usage paced against the Business-Use-Case budget; large pulls routed through async Insights jobs. | ✅ `meta_ads/client.py` |
| **NFR-Quality** | ≥80% test coverage on the business core; lint + strict type-check gates. | ✅ **134 tests, 90.4% coverage**; ruff + mypy clean. |

## 8. Assumptions & constraints

- **Read-only Meta access** via a Business Manager **system-user token** (`ads_read` +
  `read_insights`), with the client's ad account shared to the agency BM via **Partner** access.
- The app needs **Advanced Access** (App Review + Business Verification) for sustained
  production volume against client-owned accounts; Standard Access suffices for testing.
- Graph API version is **pinned** (v23.0); bumping it is a deliberate, reviewed change.
- Budgets assume Meta's **minor currency units, 2 decimals**.
- Single Insights query capped at **37 months**; ranges over ~92 days (or ad-set/ad level) route
  through async jobs.

## 9. Future / not-yet-built

- Audience **targeting definitions** (interests, lookalikes, custom audiences).
- Time-of-day / hourly and platform (FB vs IG) action breakdowns.
- Creative **content** beyond thumbnail + permalink (full asset, copy, A/B variant lineage).
- Optional optimization: filter the ad-creative join to ad IDs present in the report (currently
  fetches all account ads on ad-level queries).
