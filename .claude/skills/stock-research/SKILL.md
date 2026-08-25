---
name: stock-research
description: Complete guide to the stockdata MCP server - stock fundamentals, valuation, screening, dividends, earnings, price history, and the user's own Qualtrim portfolios and watchlists. Covers the full tool inventory, which backend to use for which level of data, rate limits and daily budgets, account safeguards, failure modes, and reporting rules. Use whenever the user asks about a ticker or company's financials, wants stocks compared or screened, asks whether something looks cheap or expensive, wants dividend, earnings or price history, backtests an idea, or asks about their own portfolios and watchlists.
---

# stockdata MCP server

Everything needed to use this server well: what it is, which backend answers
what, how much you may call, what must not be touched, and how failures read.

## What it is

An MCP server exposing **55 tools** over two backends: **Financial Modeling
Prep** (required) and **Qualtrim** (optional).

Qualtrim is optional and often absent. When its credentials are not set, the 22
`qualtrim_*` tools are not registered at all and the other 33 work normally —
so never tell the user a question cannot be answered because Qualtrim is
missing. Answer it from FMP, which holds the raw data either way.

| | FMP (`fmp_*`, 29 tools) | Qualtrim (`qualtrim_*`, 22 tools) |
|---|---|---|
| What | Financial Modeling Prep, a documented public API | Qualtrim's private API, read off their shipped web bundle |
| Holds | Raw data — statements, quotes, ratios, estimates, prices, dividends | A derived layer built on FMP, plus the user's own holdings |
| Auth | API key | Session cookie from the user's paid account |
| Budget | ~250 requests/day on the free key | Interactive volumes only — a social limit, not a quota |
| Stability | Versioned, documented | None; routes change without notice |
| Cost of abuse | Rate-limit error | The user's paid account can be terminated |

**Qualtrim is an FMP customer.** It buys the same raw data and adds a layer on
top. So every plain financial number Qualtrim returns is also available from
FMP — through a slower, more fragile, more consequential path.

> **Rule: FMP by default. Qualtrim only for what Qualtrim itself computes, or
> when the user's own portfolio or watchlist is the subject.**

`backend_status` reports which backends are configured and whether writes are
enabled. Call it when a `qualtrim_*` tool is missing or behaving oddly.

## Configuration

Set by the operator, not adjustable at runtime. Useful for explaining failures.

| Variable | Default | Effect |
|---|---|---|
| `FMP_API_KEY` | — | Without it, every `fmp_*` tool errors |
| `QUALTRIM_USERNAME` / `QUALTRIM_PASSWORD` | — | Absent means the 22 `qualtrim_*` tools are not registered at all |
| `QUALTRIM_ENABLE_WRITES` | `false` | The two write tools refuse to run while false |
| `QUALTRIM_MIN_INTERVAL` | `1.0` | Seconds between Qualtrim requests |
| `FMP_MIN_INTERVAL` | `0.1` | Seconds between FMP requests |
| `MAX_RESPONSE_CHARS` | `50000` | Oversized payloads are trimmed with a truncation note — narrow the request rather than re-calling |

Credentials live in a `0600` `.env` beside the server. Qualtrim auth is an
Express session cookie (`connect.sid`), cached and re-established automatically
on expiry.

## Tool inventory

**FMP — identity and search**
`fmp_search`, `fmp_profile`, `fmp_peers`, `fmp_reference`

**FMP — market data**
`fmp_quote`, `fmp_historical_prices`, `fmp_market_movers`,
`fmp_sector_performance`, `fmp_technical_indicator`

**FMP — fundamentals**
`fmp_income_statement`, `fmp_balance_sheet`, `fmp_cash_flow`,
`fmp_key_metrics`, `fmp_ratios`, `fmp_financial_growth`,
`fmp_financial_scores`, `fmp_enterprise_values`, `fmp_revenue_segmentation`

**FMP — forward looking**
`fmp_analyst_estimates`, `fmp_price_target`, `fmp_grades`, `fmp_dcf`

**FMP — events**
`fmp_dividends`, `fmp_earnings`, `fmp_earnings_calendar`, `fmp_news`,
`fmp_insider_trading`

**FMP — screening and escape hatch**
`fmp_screener`, `fmp_request`

`fmp_request(endpoint, params)` reaches any of FMP's ~250 stable endpoints —
ETF holdings, 13F filings, senate trades, economic indicators, SEC filings,
earnings transcripts, treasury rates. Use it instead of reporting a capability
gap.

**Qualtrim — per symbol**
`qualtrim_overview`, `qualtrim_profile`, `qualtrim_quote`, `qualtrim_dcf`,
`qualtrim_kpi_charts`, `qualtrim_chart`, `qualtrim_ai_analysis`,
`qualtrim_analyst_estimates`

**Qualtrim — comparison**
`qualtrim_available_kpis`, `qualtrim_compare`

**Qualtrim — the user's account**
`qualtrim_portfolios`, `qualtrim_portfolio`,
`qualtrim_portfolio_look_through_earnings`, `qualtrim_portfolio_ai_analysis`,
`qualtrim_portfolio_dividends`, `qualtrim_watchlists`, `qualtrim_watchlist`,
`qualtrim_dip_finder`, `qualtrim_watchlist_valuation_ranges`

**Budget and cache**
`usage_status`, `estimate_cost`, `cache_clear`

**Qualtrim — escape hatch and writes**
`qualtrim_request` (GET only), `qualtrim_add_watchlist_stock`,
`qualtrim_add_portfolio_holding`

## Which API for which data

Read down and take the first row that matches.

| What is being asked for | Use | Notes |
|---|---|---|
| Ticker lookup, company identity | `fmp_search`, `fmp_profile` | |
| Current price | `fmp_quote` | Comma-separate for several |
| Income / balance / cash flow | `fmp_income_statement`, `fmp_balance_sheet`, `fmp_cash_flow` | Always pass `limit` |
| Multiples, margins, returns | `fmp_key_metrics`, `fmp_ratios` | `ttm=True` for current |
| Growth rates | `fmp_financial_growth` | Don't hand-compute from statements |
| Bankruptcy / quality scores | `fmp_financial_scores` | Altman Z, Piotroski F |
| Forward estimates | `fmp_analyst_estimates` | |
| Street targets, ratings | `fmp_price_target`, `fmp_grades` | |
| Intrinsic value | `fmp_dcf` | Qualtrim's model is a *second* opinion, not the first |
| Dividend history and safety | `fmp_dividends` + `fmp_ratios` + `fmp_cash_flow` | |
| Earnings history / calendar | `fmp_earnings`, `fmp_earnings_calendar` | |
| Price history, backtests | `fmp_historical_prices` | Always bound with dates |
| Revenue by product / region | `fmp_revenue_segmentation` | |
| Comparable companies | `fmp_peers` | |
| Anything else FMP publishes | `fmp_request` | |
| **Qualtrim's own fair value** | `qualtrim_dcf` | Differently built from FMP's |
| **Qualtrim's curated KPIs** | `qualtrim_kpi_charts`, `qualtrim_chart` | Operating metrics FMP does not track |
| **Qualtrim's written analysis** | `qualtrim_ai_analysis` | |
| **Their dashboard framing** | `qualtrim_overview` | |
| **The user's portfolios** | `qualtrim_portfolios` → `qualtrim_portfolio` | Only source |
| **The user's watchlists** | `qualtrim_watchlists` → `qualtrim_watchlist` | Only source |
| **Names off their highs** | `qualtrim_dip_finder` | Operates over a watchlist |
| **Look-through earnings** | `qualtrim_portfolio_look_through_earnings` | |

If a question could be answered either way, it goes to FMP.

## How to use it well

**"Tell me about X" / "is X worth owning"** — `fmp_profile`, `fmp_quote`,
`fmp_key_metrics(ttm=True)`, `fmp_ratios(ttm=True)`. Add
`fmp_income_statement` and `fmp_cash_flow` with `limit=5` when the question is
about the business rather than the price, then `fmp_analyst_estimates` and
`fmp_price_target` for what the street expects.

**"Is it cheap?"** — never from one multiple. Combine `fmp_key_metrics`
(multiples), `fmp_dcf` (intrinsic value) and `fmp_financial_growth` (whether
the multiple is earned). If Qualtrim is configured, `qualtrim_dcf` adds a
second, independently built model.

**Comparing companies** — `fmp_quote` with comma-separated symbols for the
snapshot, then per-symbol `fmp_key_metrics` and `fmp_ratios`. `fmp_peers` finds
comparables when the user hasn't named them. With Qualtrim,
`qualtrim_available_kpis` then `qualtrim_compare` puts several names on one KPI.

**Dividend safety** — `fmp_dividends` for history, `fmp_ratios` for payout
ratio, `fmp_cash_flow` to confirm free cash flow covers the dividend. A rising
yield alongside a rising payout ratio is a warning, not a bargain. Say so.

**Backtesting an idea** — `fmp_historical_prices` with an explicit date range.
`fmp_technical_indicator` is paid-tier, so compute SMA / EMA / RSI from the
OHLCV series directly; that works on the free key.

**Reviewing the user's holdings** — `qualtrim_portfolios` for ids and names,
then `qualtrim_portfolio(id)`. `qualtrim_portfolio_look_through_earnings` gives
their proportional share of underlying earnings. For per-symbol detail on names
in a portfolio, switch to FMP rather than looping Qualtrim.

## Limits and rate discipline

**Check the budget before spending it.** `usage_status` reports requests sent
today, what remains, and when it resets. `estimate_cost` prices a set of planned
calls before any of them run — pass the list of `{tool, args}` you intend to
make. Use it before any plan touching several symbols or several tools, because
the tool-to-request ratio is not 1:1 and is not visible from the tool signature:

- `fmp_search` → 2 requests
- `fmp_price_target` → 3 requests
- `fmp_quote` → 1 per symbol on a free key (the batch route is paid)
- everything else → 1

**Cached calls are free.** Responses are cached in a store shared by every
client on this machine, so a repeat call costs zero upstream requests.
**Re-running an analysis is free — do not avoid repeating work to save budget.**
Historical price bars whose range ended before today never expire, because a
close that already happened cannot change. Quotes last a minute, profiles a
week, reference data a month.

This changes the right instinct: don't ration re-reads, ration *new* reads.
Fetching the same statement twice in a conversation is free; fetching fifty
symbols you don't need is not. If data looks wrong rather than stale, `cache_clear`
with the default `expired` argument is always safe.

**FMP: roughly 250 requests/day on the free key, shared across every tool.**

- Pass `limit`. `limit=5` answers most questions.
- Bound price history with `from_date`/`to_date`. Unbounded returns the entire
  series — one call can cover decades.
- Comma-separated symbols beat one call per symbol. But note `fmp_quote` falls
  back to per-symbol requests on the free key, so ten symbols is ten requests.
- Don't re-fetch within a conversation. Statements and profiles don't change
  between two questions; reuse what's in context.
- Plan the whole answer before the first call. Speculative "might as well grab
  it" calls are how a day's budget disappears.

**Paid-tier only on the free key:** `fmp_screener`, `fmp_reference`,
`fmp_news`, `fmp_insider_trading`, `fmp_technical_indicator`. Everything else
works. `fmp_screener` being paid means filtering a universe isn't available —
work from `fmp_peers`, an index constituent list via `fmp_request`, or the
user's own watchlist instead.

**Qualtrim: no published quota, and that is the danger, not the licence.**

- The server throttles to 1 request/second, 2 concurrent. Do not work around it.
- **Never iterate Qualtrim over a list of symbols.** Not a watchlist, not a
  portfolio's holdings, not screener output. If a per-symbol loop seems
  necessary, run the loop against FMP.
- One symbol at a time, driven by what was actually asked.
- Account-level calls return everything in one request. Call once, reuse.

If a request would need more than a handful of Qualtrim calls, say so and
propose the FMP route rather than quietly running it.

## Safeguards

**The Qualtrim account is what's at risk.** Qualtrim publishes no API. Their
terms prohibit automated retrieval without prior written consent and prohibit
reverse engineering the platform. The user is aware and has requested consent.
Until it arrives, every Qualtrim call spends real risk.

**Writes are off.** The two write tools refuse to run unless the operator sets
`QUALTRIM_ENABLE_WRITES=true`. Don't suggest enabling it unless the user
explicitly asks to change their account, and never to work around an error.

**Portfolio data is personal.** Holdings, cost basis and position sizes are
private financial information. Use them for the question asked; don't restate a
full position list when a summary suffices, and don't pass holdings to other
tools or services.

**Never guess an id.** Portfolio and watchlist ids are UUIDs. List first.

**Read-only by default.** `qualtrim_request` is GET-only by design. If a task
appears to need a write, stop and ask.

**Not investment advice.** Neither backend guarantees accuracy. Present what the
numbers say — including what cuts against the thesis — and let the user decide.
If asked point-blank what to buy, give the analysis and note you are not a
licensed advisor.

## Reading failures correctly

| Symptom | Meaning | Do |
|---|---|---|
| FMP "not included in the free tier" | Plan limit, not a bad request | Don't retry with different arguments. Name the tool needing the upgrade, offer what's reachable |
| FMP 429 | Daily budget spent | Stop calling. Say the budget is gone |
| Qualtrim 404 | Route moved — their backend drifts from the bundle | Not a bad ticker. Report it; don't retry variants |
| Qualtrim 401 | Session expired | Client re-logs in automatically. A second 401 means credentials or subscription |
| Qualtrim 403 | Subscription tier doesn't cover it | Don't retry |
| `qualtrim_dcf` empty | No DCF saved for that symbol in the account | Not a failure. Say so, offer `fmp_dcf` |
| Truncation note in a payload | Response exceeded the size cap | Narrow the request — fewer periods, a date range, a lower `limit` |
| Data looks stale | Served from cache within its TTL | `cache_clear("expired")` is safe; clearing live entries means paying again |
| `estimate_cost` says `would_exceed` | The plan overruns today's budget | Trim the plan or say so before running it |
| `qualtrim_*` tools absent entirely | Credentials not configured | `backend_status` confirms; FMP is unaffected |

Known drift: Qualtrim's deployed backend already differs from the bundle these
routes came from. `/overview` and `/dcf-calculator` both 404 in favour of
`-flexible` variants, which the tools already use. Expect more over time.

## Reporting

Give every figure its period — "revenue $416B (FY2025)", never "revenue $416B".
The `date` on a statement is the fiscal period end and drifts from the calendar
year. Say when a number is TTM rather than a fiscal period, and when a quote is
stale because markets are closed.

Name the source when it matters. "Qualtrim's DCF" and "FMP's DCF" are different
models; don't blend them into one number. When they disagree, the disagreement
is the finding — report it rather than picking one.
