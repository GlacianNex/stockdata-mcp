"""MCP server exposing stock research tools.

Two backends:

* Financial Modeling Prep (`fmp_*`) — the primary source. Documented public
  API, always registered.
* Qualtrim (`qualtrim_*`) — optional, registered only when Qualtrim credentials
  are present. Covers the derived analysis Qualtrim builds on top of FMP: their
  DCF, KPI charts, AI commentary, portfolios and watchlists.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .util import as_text, load_env_file

# Must run before the clients read their configuration out of the environment.
_LOADED_ENV_KEYS = load_env_file()

from . import cache, plans  # noqa: E402
from .fmp import FMPClient, FMPError  # noqa: E402
from .qualtrim import QualtrimClient, QualtrimError  # noqa: E402

mcp = MCPServer(
    "stockdata",
    instructions=(
        "Stock research over two backends.\n\n"
        "BACKEND CHOICE. Use fmp_* for anything raw: statements, quotes, ratios, "
        "estimates, prices, dividends, screening. Use qualtrim_* only for what "
        "Qualtrim derives on top of that (their DCF, curated KPI charts, AI "
        "commentary, dip finder) or when the user's own portfolio or watchlist is "
        "the subject. Qualtrim buys its raw data from FMP, so routing a plain "
        "financial number through it is a slower path to the same figure against a "
        "rate-limited private API. Call backend_status if unsure what is configured.\n\n"
        "BUDGET. Responses are cached in a store shared by every client on this "
        "machine, so a repeat call costs nothing upstream — past price bars never "
        "expire, since a close that already happened cannot change. Re-running an "
        "analysis is free; do not avoid it. Before a plan that touches many symbols "
        "or many tools, call estimate_cost with the list of intended calls: the "
        "tool-to-request ratio is not 1:1 (fmp_search is 2 requests, "
        "fmp_price_target is 3, fmp_quote is one per symbol on a free key) and it "
        "reports how many legs are already cached. usage_status gives spend today, "
        "what remains, and the reset time.\n\n"
        "FMP FREE TIER. fmp_screener, fmp_reference, fmp_news, fmp_insider_trading "
        "and fmp_technical_indicator need a paid plan; everything else works free. "
        "Do not retry a plan error with different arguments — the plan is the "
        "constraint, not the request. For indicators, pull fmp_historical_prices and "
        "compute the series directly. Roughly 250 requests/day: pass limit, and pass "
        "from_date/to_date on price history or you get the entire series.\n\n"
        "QUALTRIM. Undocumented private API; keep calls to interactive volumes and "
        "never loop it over a symbol list. A 404 means the route moved, not that the "
        "ticker is wrong. qualtrim_dcf returning empty means no DCF is saved for that "
        "symbol, not a failure. Portfolio and watchlist ids are UUIDs — list them "
        "first, never guess. The write tools are disabled unless the operator sets "
        "QUALTRIM_ENABLE_WRITES; do not suggest enabling them unless the user asks to "
        "change their account.\n\n"
        "REPORTING. Give every figure its period — 'revenue $416B (FY2025)', not "
        "'revenue $416B'; the date on a statement is the fiscal period end and drifts "
        "from the calendar year. Say when a number is TTM rather than a fiscal period, "
        "and when a quote is stale. Never answer 'is it cheap' from a single multiple: "
        "pair valuation with growth and a DCF, and report it when two models disagree.\n\n"
        "Nothing returned here is investment advice. Present what the numbers say, "
        "including what cuts against the thesis, and let the user decide."
    ),
)

fmp = FMPClient()
qualtrim = QualtrimClient()


# Behaviour hints, declared on every tool. Hosts use these to warn before
# invoking, and directories reject tools that leave any of the four unset.
#
#   read_only   - does not modify anything
#   destructive - may remove or overwrite existing state
#   idempotent  - repeating the call leaves the same state
#   open_world  - talks to something outside this machine
#
# The values must match what the handler actually does, not what would look
# best; a wrong hint is worse than a missing one.


def _annotate(read_only: bool, destructive: bool, idempotent: bool, open_world: bool):
    return mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=read_only,
            destructive_hint=destructive,
            idempotent_hint=idempotent,
            open_world_hint=open_world,
        )
    )


def remote_read():
    """Fetches from FMP or Qualtrim. Changes nothing; safe to repeat."""
    return _annotate(True, False, True, True)


def local_read():
    """Reads local state only — cache, counters, configuration."""
    return _annotate(True, False, True, False)


def remote_write():
    """Modifies the user's Qualtrim account. Not idempotent: calling twice
    can add a second holding rather than leaving one."""
    return _annotate(False, False, False, True)


def local_destructive():
    """Deletes cached data. Destructive but idempotent — clearing twice
    leaves the same empty state."""
    return _annotate(False, True, True, False)


Period = Literal["annual", "quarter"]


def _run(coro_result: Any) -> str:
    return as_text(coro_result)


# =====================================================================
# Financial Modeling Prep — search and reference
# =====================================================================


@remote_read()
async def fmp_search(query: str, limit: int = 10, exchange: str | None = None) -> str:
    """Find a ticker symbol by symbol fragment or company name.

    Args:
        query: A symbol fragment ("AAP") or company name ("Apple").
        limit: Max results.
        exchange: Optional exchange filter, e.g. "NASDAQ".
    """
    try:
        by_symbol = await fmp.get("search-symbol", query=query, limit=limit, exchange=exchange)
        by_name = await fmp.get("search-name", query=query, limit=limit, exchange=exchange)
    except FMPError as exc:
        return f"Error: {exc}"

    seen: set[str] = set()
    merged: list[Any] = []
    for row in list(by_symbol or []) + list(by_name or []):
        symbol = row.get("symbol") if isinstance(row, dict) else None
        if symbol and symbol in seen:
            continue
        if symbol:
            seen.add(symbol)
        merged.append(row)
    return _run(merged[:limit])


@remote_read()
async def fmp_profile(symbol: str) -> str:
    """Company profile: sector, industry, market cap, description, exchange, CEO."""
    try:
        return _run(await fmp.get("profile", symbol=symbol))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_quote(symbols: str, short: bool = False) -> str:
    """Current quote for one or more symbols.

    Args:
        symbols: One symbol, or several comma-separated ("AAPL,MSFT,NVDA").
        short: Return only price/volume rather than the full quote.
    """
    tickers = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    if not tickers:
        return "Error: no symbols given."

    single = "quote-short" if short else "quote"
    try:
        if len(tickers) == 1:
            return _run(await fmp.get(single, symbol=tickers[0]))

        batch = "batch-quote-short" if short else "batch-quote"
        try:
            return _run(await fmp.get(batch, symbols=",".join(tickers)))
        except FMPError as exc:
            # The batch routes are paid-tier. On the free key, fall back to
            # one request per symbol so the tool still works.
            if "not included in the free tier" not in str(exc):
                raise
            if len(tickers) > 20:
                return (
                    f"Error: {len(tickers)} symbols requested, but the batch quote "
                    "endpoint needs a paid FMP plan and the per-symbol fallback is "
                    "capped at 20 to protect the free tier's daily quota."
                )
            rows: list[Any] = []
            for ticker in tickers:
                row = await fmp.get(single, symbol=ticker)
                rows.extend(row if isinstance(row, list) else [row])
            return _run(rows)
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_peers(symbol: str) -> str:
    """Comparable companies for a symbol, as identified by FMP."""
    try:
        return _run(await fmp.get("stock-peers", symbol=symbol))
    except FMPError as exc:
        return f"Error: {exc}"


# =====================================================================
# Financial Modeling Prep — statements and fundamentals
# =====================================================================


@remote_read()
async def fmp_income_statement(symbol: str, period: Period = "annual", limit: int = 5) -> str:
    """Income statements. Use limit to control how many periods come back."""
    try:
        return _run(await fmp.get("income-statement", symbol=symbol, period=period, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_balance_sheet(symbol: str, period: Period = "annual", limit: int = 5) -> str:
    """Balance sheet statements."""
    try:
        return _run(
            await fmp.get("balance-sheet-statement", symbol=symbol, period=period, limit=limit)
        )
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_cash_flow(symbol: str, period: Period = "annual", limit: int = 5) -> str:
    """Cash flow statements."""
    try:
        return _run(
            await fmp.get("cash-flow-statement", symbol=symbol, period=period, limit=limit)
        )
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_key_metrics(
    symbol: str, period: Period = "annual", limit: int = 5, ttm: bool = False
) -> str:
    """Per-share and valuation metrics: P/E, EV/EBITDA, ROIC, FCF per share, etc.

    Args:
        ttm: Return trailing-twelve-month values instead of discrete periods.
    """
    try:
        if ttm:
            return _run(await fmp.get("key-metrics-ttm", symbol=symbol))
        return _run(await fmp.get("key-metrics", symbol=symbol, period=period, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_ratios(
    symbol: str, period: Period = "annual", limit: int = 5, ttm: bool = False
) -> str:
    """Financial ratios: margins, liquidity, leverage, returns, payout."""
    try:
        if ttm:
            return _run(await fmp.get("ratios-ttm", symbol=symbol))
        return _run(await fmp.get("ratios", symbol=symbol, period=period, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_financial_growth(symbol: str, period: Period = "annual", limit: int = 5) -> str:
    """Period-over-period growth rates across the three statements."""
    try:
        return _run(await fmp.get("financial-growth", symbol=symbol, period=period, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_financial_scores(symbol: str) -> str:
    """Altman Z-score and Piotroski F-score for a symbol."""
    try:
        return _run(await fmp.get("financial-scores", symbol=symbol))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_revenue_segmentation(
    symbol: str, by: Literal["product", "geographic"] = "product"
) -> str:
    """Revenue split by product line or by geography."""
    endpoint = (
        "revenue-product-segmentation" if by == "product" else "revenue-geographic-segmentation"
    )
    try:
        return _run(await fmp.get(endpoint, symbol=symbol))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_enterprise_values(symbol: str, period: Period = "annual", limit: int = 5) -> str:
    """Enterprise value, market cap, and net debt over time."""
    try:
        return _run(await fmp.get("enterprise-values", symbol=symbol, period=period, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


# =====================================================================
# Financial Modeling Prep — analysts, valuation, events
# =====================================================================


@remote_read()
async def fmp_analyst_estimates(symbol: str, period: Period = "annual", limit: int = 10) -> str:
    """Forward analyst estimates for revenue, EPS, EBITDA and net income."""
    try:
        return _run(
            await fmp.get("analyst-estimates", symbol=symbol, period=period, limit=limit)
        )
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_price_target(symbol: str) -> str:
    """Analyst price-target summary and consensus, plus the current rating snapshot."""
    try:
        return _run(
            {
                "summary": await fmp.get("price-target-summary", symbol=symbol),
                "consensus": await fmp.get("price-target-consensus", symbol=symbol),
                "ratings": await fmp.get("ratings-snapshot", symbol=symbol),
            }
        )
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_grades(symbol: str, historical: bool = False) -> str:
    """Analyst upgrades and downgrades, or the consensus grade distribution."""
    try:
        endpoint = "grades-historical" if historical else "grades-consensus"
        return _run(await fmp.get(endpoint, symbol=symbol))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_dcf(symbol: str, levered: bool = False) -> str:
    """FMP's discounted cash flow valuation for a symbol.

    Args:
        levered: Use the levered (post-debt) DCF instead of the standard one.
    """
    endpoint = "levered-discounted-cash-flow" if levered else "discounted-cash-flow"
    try:
        return _run(await fmp.get(endpoint, symbol=symbol))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_dividends(symbol: str, limit: int = 20) -> str:
    """Dividend history for a symbol: declaration, record, payment dates and amounts."""
    try:
        return _run(await fmp.get("dividends", symbol=symbol, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_earnings(symbol: str, limit: int = 12) -> str:
    """Earnings history and upcoming dates: actual vs estimated EPS and revenue."""
    try:
        return _run(await fmp.get("earnings", symbol=symbol, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_earnings_calendar(from_date: str, to_date: str) -> str:
    """Market-wide earnings calendar over a date range (YYYY-MM-DD)."""
    try:
        return _run(await fmp.get("earnings-calendar", **{"from": from_date, "to": to_date}))
    except FMPError as exc:
        return f"Error: {exc}"


# =====================================================================
# Financial Modeling Prep — prices, screening, market state
# =====================================================================


@remote_read()
async def fmp_historical_prices(
    symbol: str,
    from_date: str | None = None,
    to_date: str | None = None,
    interval: Literal["1day", "1min", "5min", "15min", "30min", "1hour", "4hour"] = "1day",
    full: bool = False,
) -> str:
    """Historical OHLCV data.

    Args:
        symbol: Ticker, index (^GSPC), crypto (BTCUSD) or FX pair (EURUSD).
        from_date: Start date, YYYY-MM-DD. Strongly recommended — without it you
            get the full history, which is large.
        to_date: End date, YYYY-MM-DD.
        interval: "1day" for end-of-day, otherwise an intraday bar size.
        full: For daily data, include change/VWAP columns rather than the light form.
    """
    try:
        if interval == "1day":
            endpoint = "historical-price-eod/full" if full else "historical-price-eod/light"
        else:
            endpoint = f"historical-chart/{interval}"
        return _run(
            await fmp.get(endpoint, symbol=symbol, **{"from": from_date, "to": to_date})
        )
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_technical_indicator(
    symbol: str,
    indicator: Literal["sma", "ema", "wma", "dema", "tema", "rsi", "standarddeviation", "williams", "adx"] = "sma",
    period_length: int = 20,
    timeframe: Literal["1day", "1min", "5min", "15min", "30min", "1hour", "4hour"] = "1day",
    from_date: str | None = None,
    to_date: str | None = None,
) -> str:
    """A technical indicator series — useful for backtesting signal ideas."""
    try:
        return _run(
            await fmp.get(
                f"technical-indicators/{indicator}",
                symbol=symbol,
                periodLength=period_length,
                timeframe=timeframe,
                **{"from": from_date, "to": to_date},
            )
        )
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_screener(
    market_cap_more_than: float | None = None,
    market_cap_lower_than: float | None = None,
    price_more_than: float | None = None,
    price_lower_than: float | None = None,
    beta_more_than: float | None = None,
    beta_lower_than: float | None = None,
    volume_more_than: float | None = None,
    volume_lower_than: float | None = None,
    dividend_more_than: float | None = None,
    dividend_lower_than: float | None = None,
    sector: str | None = None,
    industry: str | None = None,
    country: str | None = None,
    exchange: str | None = None,
    is_etf: bool | None = None,
    is_fund: bool | None = None,
    is_actively_trading: bool | None = True,
    limit: int = 50,
) -> str:
    """Screen for stocks matching fundamental and market filters.

    Call fmp_reference("sectors") or fmp_reference("industries") first if you
    need the exact spelling of a sector or industry value.
    """
    try:
        return _run(
            await fmp.get(
                "company-screener",
                marketCapMoreThan=market_cap_more_than,
                marketCapLowerThan=market_cap_lower_than,
                priceMoreThan=price_more_than,
                priceLowerThan=price_lower_than,
                betaMoreThan=beta_more_than,
                betaLowerThan=beta_lower_than,
                volumeMoreThan=volume_more_than,
                volumeLowerThan=volume_lower_than,
                dividendMoreThan=dividend_more_than,
                dividendLowerThan=dividend_lower_than,
                sector=sector,
                industry=industry,
                country=country,
                exchange=exchange,
                isEtf=is_etf,
                isFund=is_fund,
                isActivelyTrading=is_actively_trading,
                limit=limit,
            )
        )
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_reference(
    kind: Literal["sectors", "industries", "exchanges", "countries", "sp500", "nasdaq", "dowjones"],
) -> str:
    """Look up the valid values for screener filters, or an index's constituents."""
    endpoints = {
        "sectors": "available-sectors",
        "industries": "available-industries",
        "exchanges": "available-exchanges",
        "countries": "available-countries",
        "sp500": "sp500-constituent",
        "nasdaq": "nasdaq-constituent",
        "dowjones": "dowjones-constituent",
    }
    try:
        return _run(await fmp.get(endpoints[kind]))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_market_movers(kind: Literal["gainers", "losers", "actives"] = "actives") -> str:
    """Today's biggest gainers, biggest losers, or most actively traded names."""
    endpoints = {"gainers": "biggest-gainers", "losers": "biggest-losers", "actives": "most-actives"}
    try:
        return _run(await fmp.get(endpoints[kind]))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_sector_performance(date: str | None = None, pe: bool = False) -> str:
    """Sector performance, or sector P/E ratios, as of a date (YYYY-MM-DD)."""
    endpoint = "sector-pe-snapshot" if pe else "sector-performance-snapshot"
    try:
        return _run(await fmp.get(endpoint, date=date))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_insider_trading(symbol: str, limit: int = 50, statistics: bool = False) -> str:
    """Insider transactions for a symbol, or aggregate insider buy/sell statistics."""
    try:
        if statistics:
            return _run(await fmp.get("insider-trading/statistics", symbol=symbol))
        return _run(await fmp.get("insider-trading/search", symbol=symbol, limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_news(symbols: str, limit: int = 20) -> str:
    """Recent news articles for one or more comma-separated symbols."""
    try:
        return _run(await fmp.get("news/stock", symbols=symbols.upper(), limit=limit))
    except FMPError as exc:
        return f"Error: {exc}"


@remote_read()
async def fmp_request(endpoint: str, params: dict[str, Any] | None = None) -> str:
    """Call any FMP stable endpoint directly — an escape hatch for the ~250
    endpoints without a dedicated tool here (ETF holdings, 13F, senate trades,
    economic indicators, SEC filings, transcripts, and so on).

    Args:
        endpoint: Path after /stable/, e.g. "etf/holdings" or "treasury-rates".
        params: Query parameters, e.g. {"symbol": "SPY"}. The API key is added
            automatically.
    """
    try:
        return _run(await fmp.get(endpoint, **(params or {})))
    except FMPError as exc:
        return f"Error: {exc}"


# =====================================================================
# Qualtrim — registered only when credentials are configured
#
# These routes are undocumented and read off Qualtrim's web bundle. They can
# break without notice. See the README on their Terms of Service before use.
# =====================================================================

QualtrimRange = Literal["day", "month", "quarter", "quarterTTM", "annual"]
QualtrimChart = Literal[
    "price",
    "revenue",
    "revenueBySegment",
    "ebitda",
    "freeCashFlow",
    "netIncome",
    "eps",
    "cashAndDebt",
    "dividend",
    "sharedOutstanding",
    "ratios",
    "valuation",
    "expenses",
    "employeeCount",
    "ReturnOfCapital",
]


if qualtrim.configured:

    @remote_read()
    async def qualtrim_overview(symbol: str) -> str:
        """Qualtrim's dashboard overview for a symbol: their headline metrics,
        valuation summary and quality signals, as shown on the stock page.

        Uses the '-flexible' route; the plain /overview route 404s on the
        deployed backend even though their bundle still references it.
        """
        try:
            return _run(
                await qualtrim.get(
                    f"/api/insights/{symbol}/overview-flexible", format="converted-only"
                )
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_profile(symbol: str) -> str:
        """Qualtrim's company profile record for a symbol."""
        try:
            return _run(await qualtrim.get(f"/api/insights/{symbol}/profile"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_quote(symbol: str, after_market: bool = False) -> str:
        """Qualtrim's live quote for a symbol, optionally the after-hours print."""
        path = (
            f"/api/quotes/{symbol}/after-market-quote"
            if after_market
            else f"/api/quotes/{symbol}/quote"
        )
        try:
            return _run(await qualtrim.get(path))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_dcf(symbol: str) -> str:
        """Qualtrim's DCF calculator output — their fair-value model and its inputs.

        This is Qualtrim's own model, not FMP's; use fmp_dcf for FMP's version.
        The plain /dcf-calculator route returns only a saved calculator (empty
        unless you configured one in the app), so this uses the computed
        '-flexible' route instead.
        """
        try:
            return _run(
                await qualtrim.get(
                    f"/api/insights/{symbol}/dcf-calculator-flexible",
                    format="converted-only",
                )
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_kpi_charts(symbol: str, range: QualtrimRange = "quarter") -> str:
        """Qualtrim's curated KPI charts for a symbol — the company-specific
        operating metrics they track beyond the standard financials."""
        try:
            return _run(
                await qualtrim.get(f"/api/insights/{symbol}/kpi-charts", range=range)
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_chart(
        symbol: str, chart_type: QualtrimChart = "revenue", range: QualtrimRange = "quarter"
    ) -> str:
        """A Qualtrim financial chart series for a symbol.

        Args:
            chart_type: Which series — revenue, freeCashFlow, eps, valuation, etc.
            range: Periodicity. "quarterTTM" gives trailing-twelve-month values.
        """
        try:
            return _run(
                await qualtrim.post_read(
                    f"/api/insights/{symbol}/chart",
                    {"range": range, "type": chart_type, "payload": None},
                )
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_ai_analysis(symbol: str) -> str:
        """Qualtrim's AI-written analysis of a symbol."""
        try:
            return _run(await qualtrim.get(f"/api/insights/{symbol}/insights-analysis"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_analyst_estimates(symbol: str, period: Period = "annual") -> str:
        """Analyst estimates as Qualtrim presents them."""
        try:
            return _run(
                await qualtrim.get(f"/api/insights/{symbol}/analyst-estimates", period=period)
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_compare(
        symbols: str,
        metrics: str,
        frequency: QualtrimRange = "quarter",
        range: str | None = None,
    ) -> str:
        """Compare several symbols on the same metrics using Qualtrim's compare view.

        Args:
            symbols: Comma-separated tickers, e.g. "AAPL,MSFT,GOOGL".
            metrics: Comma-separated metric keys, e.g. "revenue,freeCashFlow".
            frequency: Periodicity of the series.
            range: Optional preset date range.
        """
        try:
            return _run(
                await qualtrim.get(
                    "/api/compare/chart",
                    symbols=symbols.upper(),
                    metrics=metrics,
                    frequency=frequency,
                    range=range,
                )
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_available_kpis(symbols: str) -> str:
        """List the KPI metric keys Qualtrim has for these symbols.

        Run this before qualtrim_compare to learn valid `metrics` values.
        """
        tickers = [s.strip().upper() for s in symbols.split(",") if s.strip()]
        try:
            return _run(await qualtrim.post_read("/api/compare/kpi-metrics", {"symbols": tickers}))
        except QualtrimError as exc:
            return f"Error: {exc}"

    # -- your own account: portfolios and watchlists ----------------------

    @remote_read()
    async def qualtrim_portfolios() -> str:
        """List your Qualtrim portfolios, with their ids."""
        try:
            return _run(await qualtrim.get("/api/portfolios"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_portfolio(portfolio_id: str) -> str:
        """One portfolio in full, including its holdings."""
        try:
            return _run(await qualtrim.get(f"/api/portfolios/{portfolio_id}"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_portfolio_look_through_earnings(portfolio_id: str) -> str:
        """Look-through earnings for a portfolio — your proportional share of the
        underlying companies' earnings."""
        try:
            return _run(await qualtrim.get(f"/api/portfolios/{portfolio_id}/look-through-earnings"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_portfolio_ai_analysis(portfolio_id: str) -> str:
        """Qualtrim's AI analysis of a portfolio: diversification and concentration."""
        try:
            return _run(await qualtrim.get(f"/api/portfolios/{portfolio_id}/ai-analysis"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_portfolio_dividends() -> str:
        """Projected dividend income across your portfolios."""
        try:
            return _run(await qualtrim.get("/api/quotes/dividends"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_watchlists() -> str:
        """List your Qualtrim watchlists, with their ids."""
        try:
            return _run(await qualtrim.get("/api/watchlists"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_watchlist(watchlist_id: str, with_quotes: bool = True) -> str:
        """One watchlist and its symbols, optionally with live quotes attached."""
        try:
            return _run(
                await qualtrim.get(f"/api/watchlists/{watchlist_id}", withQuotes=with_quotes)
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_dip_finder(watchlist_id: str, sma_period: int | None = None) -> str:
        """Qualtrim's dip finder over a watchlist — names trading below their norms.

        Args:
            sma_period: If given, use the simple-moving-average variant with this period.
        """
        try:
            if sma_period:
                return _run(
                    await qualtrim.get(
                        f"/api/watchlists/{watchlist_id}/dip-finder-sma", period=sma_period
                    )
                )
            return _run(await qualtrim.get(f"/api/watchlists/{watchlist_id}/dip-finder"))
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_watchlist_valuation_ranges(watchlist_id: str, symbol: str) -> str:
        """Qualtrim's valuation ranges for one symbol in a watchlist."""
        try:
            return _run(
                await qualtrim.get(
                    f"/api/watchlists/{watchlist_id}/stocks/{symbol}/valuation-ranges"
                )
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_read()
    async def qualtrim_request(path: str, params: dict[str, Any] | None = None) -> str:
        """Call any Qualtrim API route directly (GET only) — an escape hatch for
        routes without a dedicated tool.

        Args:
            path: Full API path, e.g. "/api/insights/AAPL/insider-trades".
            params: Optional query parameters.
        """
        if not path.lstrip("/").startswith("api/"):
            return "Error: path must start with /api/."
        try:
            return _run(await qualtrim.request("GET", path, params=params))
        except QualtrimError as exc:
            return f"Error: {exc}"

    # -- writes: off unless QUALTRIM_ENABLE_WRITES is set -----------------

    @remote_write()
    async def qualtrim_add_watchlist_stock(watchlist_id: str, symbol: str) -> str:
        """Add a symbol to one of your watchlists.

        Modifies your Qualtrim account. Requires QUALTRIM_ENABLE_WRITES=true.
        """
        try:
            return _run(
                await qualtrim.request(
                    "POST",
                    f"/api/watchlists/{watchlist_id}/stock",
                    json_body={"symbol": symbol.upper()},
                )
            )
        except QualtrimError as exc:
            return f"Error: {exc}"

    @remote_write()
    async def qualtrim_add_portfolio_holding(
        portfolio_id: str, symbol: str, shares: float, average_price: float
    ) -> str:
        """Add a holding to one of your portfolios.

        Modifies your Qualtrim account. Requires QUALTRIM_ENABLE_WRITES=true.
        """
        try:
            return _run(
                await qualtrim.request(
                    "POST",
                    f"/api/portfolios/{portfolio_id}/holdings",
                    json_body={
                        "symbol": symbol.upper(),
                        "numberOfShares": shares,
                        "averagePricePaid": average_price,
                    },
                )
            )
        except QualtrimError as exc:
            return f"Error: {exc}"


# =====================================================================
# Budget: what a call will cost, and what is left
# =====================================================================


@local_read()
async def usage_status() -> str:
    """Upstream requests spent today, what remains, and when the budget resets.

    Counts requests that actually left this machine — cache hits are free and
    are reported separately as `saved`. The count is shared by every client on
    this machine (Claude Code and Claude Desktop use the same store and the
    same API key), so it reflects total spend, not this session's.
    """
    fmp_usage = cache.store.usage("fmp")
    qt_usage = cache.store.usage("qualtrim")
    reset = cache.next_reset()
    remaining = max(0, cache.FMP_DAILY_LIMIT - fmp_usage["sent"])

    return _run(
        {
            "fmp": {
                "sent_today": fmp_usage["sent"],
                "daily_limit": cache.FMP_DAILY_LIMIT,
                "remaining": remaining,
                "served_from_cache": fmp_usage["saved"],
                "resets_at": reset.isoformat(),
                "hours_until_reset": round(
                    (reset - datetime.now(timezone.utc)).total_seconds() / 3600, 1
                ),
            },
            "qualtrim": {
                "sent_today": qt_usage["sent"],
                "served_from_cache": qt_usage["saved"],
                "daily_limit": None,
                "note": (
                    "No published quota. The limit is behavioural: keep to "
                    "interactive volumes and never iterate over a symbol list."
                ),
            },
            "cache": cache.store.stats(),
            "caveat": (
                "This counts what this machine sent. If the same FMP key is used "
                "elsewhere, the real remaining budget is lower."
            ),
        }
    )


@local_read()
async def estimate_cost(calls: list[dict[str, Any]]) -> str:
    """Say what a set of tool calls will cost upstream before running them.

    The tool-to-request ratio is not 1:1 — fmp_search issues two requests,
    fmp_price_target three, and fmp_quote falls back to one per symbol on a
    free key. Cached legs cost nothing. Use this before a multi-step analysis,
    or whenever a plan touches many symbols.

    Args:
        calls: Tool calls to price, e.g.
            [{"tool": "fmp_profile", "args": {"symbol": "AAPL"}},
             {"tool": "fmp_quote", "args": {"symbols": "AAPL,MSFT,NVDA"}}]

    Returns per-call worst-case requests, how many legs are already cached, and
    the net spend against today's remaining budget.
    """
    if not isinstance(calls, list) or not calls:
        return "Error: pass a non-empty list of {tool, args} objects."

    breakdown: list[dict[str, Any]] = []
    net_by_backend = {"fmp": 0, "qualtrim": 0}

    for call in calls:
        tool = (call or {}).get("tool", "")
        args = (call or {}).get("args") or {}
        backend = plans.backend_of(tool)
        plan = plans.plan_for(tool, args)

        if plan is None:
            breakdown.append(
                {"tool": tool, "backend": backend, "requests": 1, "cached": 0, "net": 1,
                 "note": "not in the cost registry — assuming one request"}
            )
            net_by_backend[backend] += 1
            continue

        cached = 0
        for endpoint, params in plan:
            if cache.store.has_fresh(cache.make_key(backend, endpoint, params)):
                cached += 1
        net = len(plan) - cached
        entry = {
            "tool": tool,
            "backend": backend,
            "requests": len(plan),
            "cached": cached,
            "net": net,
        }
        if tool == "fmp_quote" and len(plan) > 1:
            entry["note"] = (
                "worst case: the batch route is paid, so a free key falls back to "
                "one request per symbol. On a paid key this is 1."
            )
        breakdown.append(entry)
        net_by_backend[backend] += net

    sent = cache.store.usage("fmp")["sent"]
    remaining = max(0, cache.FMP_DAILY_LIMIT - sent)

    return _run(
        {
            "breakdown": breakdown,
            "total_requests": sum(b["requests"] for b in breakdown),
            "total_cached": sum(b["cached"] for b in breakdown),
            "net_upstream": {k: v for k, v in net_by_backend.items() if v},
            "fmp_budget": {
                "remaining_now": remaining,
                "remaining_after": max(0, remaining - net_by_backend["fmp"]),
                "would_exceed": net_by_backend["fmp"] > remaining,
            },
        }
    )


@local_destructive()
async def cache_clear(
    backend: Literal["all", "fmp", "qualtrim", "expired"] = "expired",
) -> str:
    """Drop cached responses. Use when data looks stale despite its TTL.

    "expired" (the default) only removes entries already past their TTL and is
    always safe. Clearing live entries means paying for those requests again —
    note that past price bars never expire by design, because they cannot change.
    """
    if backend == "expired":
        removed = cache.store.clear(expired_only=True)
    elif backend == "all":
        removed = cache.store.clear()
    else:
        removed = cache.store.clear(backend=backend)
    return _run({"removed": removed, "remaining": cache.store.stats()})


@local_read()
async def backend_status() -> str:
    """Report which backends are configured and how this server is set up."""
    return _run(
        {
            "fmp": {
                "configured": fmp.configured,
                "note": "Set FMP_API_KEY to enable." if not fmp.configured else "ready",
            },
            "qualtrim": {
                "configured": qualtrim.configured,
                "writes_enabled": qualtrim.writes_enabled if qualtrim.configured else False,
                "note": (
                    "Set QUALTRIM_USERNAME and QUALTRIM_PASSWORD to enable."
                    if not qualtrim.configured
                    else "ready (undocumented API — see README on their Terms of Service)"
                ),
            },
        }
    )


def main() -> None:
    # httpx logs every request at INFO; on a stdio server that is just noise.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    mcp.run()


if __name__ == "__main__":
    main()
