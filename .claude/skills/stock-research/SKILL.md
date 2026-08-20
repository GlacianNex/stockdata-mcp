---
name: stock-research
description: Research stocks through the stockdata MCP server - fundamentals, valuation, screening, dividends, earnings, portfolio and watchlist review. Use whenever the user asks about a ticker or company's financials, wants stocks compared or screened, asks whether something looks cheap or expensive, wants dividend or earnings history, or asks about their own Qualtrim portfolios and watchlists.
---

# Stock research

Two backends behind one server. Picking the right one per question is most of
the skill.

**FMP (`fmp_*`)** — raw data. Statements, quotes, ratios, estimates, prices,
dividends. Documented API, generous limits, always available.

**Qualtrim (`qualtrim_*`)** — only what Qualtrim derives on top of FMP: their
own DCF, curated KPI charts, AI commentary, dip finder, and the user's real
portfolios and watchlists. Registers only when credentials are set.

Qualtrim buys its raw data from FMP. So a Qualtrim call for a plain financial
number is a slower path to the same figure, against a rate-limited private API.

> **Rule: reach for `fmp_*` first. Use `qualtrim_*` only for the derived layer,
> or when the user's own portfolio or watchlist is the subject.**

Call `backend_status` if unsure what is configured.

## Free tier

The FMP free key covers 22 of 29 tools. These need a paid plan and return a
clear error:

`fmp_screener`, `fmp_reference`, `fmp_news`, `fmp_insider_trading`,
`fmp_technical_indicator`

Do not retry a 402 with different arguments — the plan is the constraint, not
the request. Say which tool needs the upgrade and offer what is reachable
instead. For indicators specifically, pull `fmp_historical_prices` and compute
the series directly; that works on the free key.

Free tier is roughly 250 requests/day. Prefer one call with `limit=5` over five
calls, and pass `from_date`/`to_date` on price history — the default is the
entire history.

## Workflows

**"Tell me about X" / "is X a good buy"** — `fmp_profile`, `fmp_quote`,
`fmp_key_metrics(ttm=True)`, `fmp_ratios(ttm=True)`. Add `fmp_income_statement`
and `fmp_cash_flow` with `limit=5` when the question is about the business
rather than the price. Then `fmp_analyst_estimates` and `fmp_price_target` for
what the street expects.

**"Is it cheap?"** — never answer from a P/E alone. Get `fmp_key_metrics`
(multiples), `fmp_dcf` (FMP's intrinsic value), and `fmp_financial_growth`
(whether the multiple is earned). If Qualtrim is configured, `qualtrim_dcf`
gives a second, differently-built model — a disagreement between the two is
itself worth reporting.

**Comparing companies** — `fmp_quote` with comma-separated symbols for the
snapshot, then per-symbol `fmp_key_metrics` and `fmp_ratios`. `fmp_peers`
finds comparables when the user has not named them. With Qualtrim, `qualtrim_
available_kpis` then `qualtrim_compare` puts several names on the same KPI.

**Dividends** — `fmp_dividends` for history, `fmp_ratios` for payout ratio,
`fmp_cash_flow` to check the dividend is covered by free cash flow. A rising
yield with a rising payout ratio is a warning, not a bargain — say so.

**Screening** — paid-tier. `fmp_reference` for valid sector and industry
spellings is also paid, so on a free key guessing the string wastes the call;
prefer numeric filters (market cap, price, beta, volume, dividend).

**The user's portfolios** — `qualtrim_portfolios` for ids and names, then
`qualtrim_portfolio(id)` for holdings. `qualtrim_portfolio_look_through_
earnings` gives their proportional share of underlying earnings.
`qualtrim_watchlists` then `qualtrim_dip_finder` surfaces names off their highs.

Portfolio ids are UUIDs and the names are the user's own. List first; never
guess an id.

## Escape hatches

`fmp_request(endpoint, params)` reaches any of FMP's ~250 stable endpoints —
ETF holdings, 13F, senate trades, economic indicators, SEC filings, transcripts.
Use it rather than reporting a capability gap.

`qualtrim_request(path)` does the same for Qualtrim, GET only.

## Qualtrim: go carefully

Qualtrim publishes no API. These routes were read off their web bundle, they
carry no stability guarantee, and their terms restrict automated retrieval
without written consent. The user knows; a consent request is at
`docs/qualtrim-consent-request.md`.

Practically:

- Keep Qualtrim calls to interactive volumes. Never loop it over a symbol list.
- A 404 means the route moved, not that the ticker is wrong. Their deployed
  backend already diverges from their bundle — `/overview` and `/dcf-calculator`
  both 404 in favour of `-flexible` variants.
- Write tools (`qualtrim_add_watchlist_stock`, `qualtrim_add_portfolio_holding`)
  are disabled unless `QUALTRIM_ENABLE_WRITES=true`. Do not suggest turning that
  on unless the user asks to change their account.
- `qualtrim_dcf` returns the user's *saved* DCF inputs. Empty means none saved
  for that symbol, not a failure.

## Reporting

Give numbers with their period. "Revenue $416B (FY2025)" — not "revenue $416B".
Fiscal years drift from calendar years; `date` on a statement is the fiscal
period end.

State when a figure is TTM versus a fiscal period, and when data is stale
(markets closed, last close, weekend).

Neither backend guarantees accuracy, and none of this is financial advice. Do
not tell the user what to buy or sell. Lay out what the numbers say, including
what cuts against the thesis, and let them decide. If asked point-blank for a
recommendation, give the analysis and note you are not a licensed advisor.
