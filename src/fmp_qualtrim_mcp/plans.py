"""What each tool actually sends upstream.

The tool-to-request ratio is not 1:1 — `fmp_search` queries two endpoints,
`fmp_price_target` three, and `fmp_quote` on a free key falls back to one
request per symbol. This maps a tool call to the concrete (endpoint, params)
list it will issue, so cost can be quoted before anything runs and each leg
checked against the cache.

Params must mirror what the client actually sends: None and "" are dropped,
booleans lowercased, since those are what the cache key is built from.
"""

from __future__ import annotations

from typing import Any, Callable

Plan = list[tuple[str, dict[str, Any]]]


def _clean(**kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in kw.items():
        if v is None or v == "":
            continue
        out[k] = str(v).lower() if isinstance(v, bool) else v
    return out


def _sym(a: dict) -> str:
    return a.get("symbol", "")


def _quote_plan(a: dict) -> Plan:
    tickers = [s.strip().upper() for s in a.get("symbols", "").split(",") if s.strip()]
    single = "quote-short" if a.get("short") else "quote"
    if len(tickers) <= 1:
        return [(single, _clean(symbol=tickers[0] if tickers else ""))]
    batch = "batch-quote-short" if a.get("short") else "batch-quote"
    # Worst case on a free key: the batch route 402s and we fall back per symbol.
    return [(batch, _clean(symbols=",".join(tickers)))] + [
        (single, _clean(symbol=t)) for t in tickers
    ]


def _history_plan(a: dict) -> Plan:
    interval = a.get("interval", "1day")
    if interval == "1day":
        ep = "historical-price-eod/full" if a.get("full") else "historical-price-eod/light"
    else:
        ep = f"historical-chart/{interval}"
    return [(ep, _clean(symbol=_sym(a), **{"from": a.get("from_date"), "to": a.get("to_date")}))]


_REFERENCE = {
    "sectors": "available-sectors", "industries": "available-industries",
    "exchanges": "available-exchanges", "countries": "available-countries",
    "sp500": "sp500-constituent", "nasdaq": "nasdaq-constituent",
    "dowjones": "dowjones-constituent",
}
_MOVERS = {"gainers": "biggest-gainers", "losers": "biggest-losers", "actives": "most-actives"}


def _statement(ep: str) -> Callable[[dict], Plan]:
    return lambda a: [(ep, _clean(symbol=_sym(a), period=a.get("period", "annual"),
                                  limit=a.get("limit", 5)))]


def _ttm_or_periodic(base: str) -> Callable[[dict], Plan]:
    def build(a: dict) -> Plan:
        if a.get("ttm"):
            return [(f"{base}-ttm", _clean(symbol=_sym(a)))]
        return [(base, _clean(symbol=_sym(a), period=a.get("period", "annual"),
                              limit=a.get("limit", 5)))]
    return build


FMP_PLANS: dict[str, Callable[[dict], Plan]] = {
    "fmp_search": lambda a: [
        ("search-symbol", _clean(query=a.get("query"), limit=a.get("limit", 10),
                                 exchange=a.get("exchange"))),
        ("search-name", _clean(query=a.get("query"), limit=a.get("limit", 10),
                               exchange=a.get("exchange"))),
    ],
    "fmp_profile": lambda a: [("profile", _clean(symbol=_sym(a)))],
    "fmp_peers": lambda a: [("stock-peers", _clean(symbol=_sym(a)))],
    "fmp_quote": _quote_plan,
    "fmp_income_statement": _statement("income-statement"),
    "fmp_balance_sheet": _statement("balance-sheet-statement"),
    "fmp_cash_flow": _statement("cash-flow-statement"),
    "fmp_financial_growth": _statement("financial-growth"),
    "fmp_enterprise_values": _statement("enterprise-values"),
    "fmp_analyst_estimates": lambda a: [
        ("analyst-estimates", _clean(symbol=_sym(a), period=a.get("period", "annual"),
                                     limit=a.get("limit", 10)))],
    "fmp_key_metrics": _ttm_or_periodic("key-metrics"),
    "fmp_ratios": _ttm_or_periodic("ratios"),
    "fmp_financial_scores": lambda a: [("financial-scores", _clean(symbol=_sym(a)))],
    "fmp_revenue_segmentation": lambda a: [
        ("revenue-product-segmentation" if a.get("by", "product") == "product"
         else "revenue-geographic-segmentation", _clean(symbol=_sym(a)))],
    "fmp_price_target": lambda a: [
        ("price-target-summary", _clean(symbol=_sym(a))),
        ("price-target-consensus", _clean(symbol=_sym(a))),
        ("ratings-snapshot", _clean(symbol=_sym(a))),
    ],
    "fmp_grades": lambda a: [
        ("grades-historical" if a.get("historical") else "grades-consensus",
         _clean(symbol=_sym(a)))],
    "fmp_dcf": lambda a: [
        ("levered-discounted-cash-flow" if a.get("levered") else "discounted-cash-flow",
         _clean(symbol=_sym(a)))],
    "fmp_dividends": lambda a: [("dividends", _clean(symbol=_sym(a), limit=a.get("limit", 20)))],
    "fmp_earnings": lambda a: [("earnings", _clean(symbol=_sym(a), limit=a.get("limit", 12)))],
    "fmp_earnings_calendar": lambda a: [
        ("earnings-calendar", _clean(**{"from": a.get("from_date"), "to": a.get("to_date")}))],
    "fmp_historical_prices": _history_plan,
    "fmp_technical_indicator": lambda a: [
        (f"technical-indicators/{a.get('indicator', 'sma')}",
         _clean(symbol=_sym(a), periodLength=a.get("period_length", 20),
                timeframe=a.get("timeframe", "1day"),
                **{"from": a.get("from_date"), "to": a.get("to_date")}))],
    "fmp_reference": lambda a: [(_REFERENCE.get(a.get("kind", "sectors"), "available-sectors"), {})],
    "fmp_market_movers": lambda a: [(_MOVERS.get(a.get("kind", "actives"), "most-actives"), {})],
    "fmp_sector_performance": lambda a: [
        ("sector-pe-snapshot" if a.get("pe") else "sector-performance-snapshot",
         _clean(date=a.get("date")))],
    "fmp_insider_trading": lambda a: [
        ("insider-trading/statistics", _clean(symbol=_sym(a))) if a.get("statistics")
        else ("insider-trading/search", _clean(symbol=_sym(a), limit=a.get("limit", 50)))],
    "fmp_news": lambda a: [
        ("news/stock", _clean(symbols=a.get("symbols", "").upper(), limit=a.get("limit", 20)))],
    "fmp_screener": lambda a: [("company-screener", _clean(
        marketCapMoreThan=a.get("market_cap_more_than"),
        marketCapLowerThan=a.get("market_cap_lower_than"),
        priceMoreThan=a.get("price_more_than"), priceLowerThan=a.get("price_lower_than"),
        betaMoreThan=a.get("beta_more_than"), betaLowerThan=a.get("beta_lower_than"),
        volumeMoreThan=a.get("volume_more_than"), volumeLowerThan=a.get("volume_lower_than"),
        dividendMoreThan=a.get("dividend_more_than"),
        dividendLowerThan=a.get("dividend_lower_than"),
        sector=a.get("sector"), industry=a.get("industry"), country=a.get("country"),
        exchange=a.get("exchange"), isEtf=a.get("is_etf"), isFund=a.get("is_fund"),
        isActivelyTrading=a.get("is_actively_trading", True), limit=a.get("limit", 50)))],
    "fmp_request": lambda a: [(a.get("endpoint", ""), _clean(**(a.get("params") or {})))],
}

# Every Qualtrim tool is exactly one request; only the path varies.
QUALTRIM_PLANS: dict[str, Callable[[dict], Plan]] = {
    "qualtrim_overview": lambda a: [
        (f"/api/insights/{_sym(a)}/overview-flexible", {"format": "converted-only"})],
    "qualtrim_profile": lambda a: [(f"/api/insights/{_sym(a)}/profile", {})],
    "qualtrim_quote": lambda a: [
        (f"/api/quotes/{_sym(a)}/after-market-quote" if a.get("after_market")
         else f"/api/quotes/{_sym(a)}/quote", {})],
    "qualtrim_dcf": lambda a: [
        (f"/api/insights/{_sym(a)}/dcf-calculator-flexible", {"format": "converted-only"})],
    "qualtrim_kpi_charts": lambda a: [
        (f"/api/insights/{_sym(a)}/kpi-charts", _clean(range=a.get("range", "quarter")))],
    "qualtrim_ai_analysis": lambda a: [(f"/api/insights/{_sym(a)}/insights-analysis", {})],
    "qualtrim_analyst_estimates": lambda a: [
        (f"/api/insights/{_sym(a)}/analyst-estimates",
         _clean(period=a.get("period", "annual")))],
    "qualtrim_portfolios": lambda a: [("/api/portfolios", {})],
    "qualtrim_portfolio": lambda a: [(f"/api/portfolios/{a.get('portfolio_id')}", {})],
    "qualtrim_watchlists": lambda a: [("/api/watchlists", {})],
    "qualtrim_watchlist": lambda a: [
        (f"/api/watchlists/{a.get('watchlist_id')}",
         _clean(withQuotes=a.get("with_quotes", True)))],
    "qualtrim_portfolio_look_through_earnings": lambda a: [
        (f"/api/portfolios/{a.get('portfolio_id')}/look-through-earnings", {})],
    "qualtrim_portfolio_ai_analysis": lambda a: [
        (f"/api/portfolios/{a.get('portfolio_id')}/ai-analysis", {})],
    "qualtrim_portfolio_dividends": lambda a: [("/api/quotes/dividends", {})],
    "qualtrim_dip_finder": lambda a: [
        (f"/api/watchlists/{a.get('watchlist_id')}/dip-finder-sma",
         _clean(period=a.get("sma_period"))) if a.get("sma_period")
        else (f"/api/watchlists/{a.get('watchlist_id')}/dip-finder", {})],
    "qualtrim_watchlist_valuation_ranges": lambda a: [
        (f"/api/watchlists/{a.get('watchlist_id')}/stocks/{_sym(a)}/valuation-ranges", {})],
    # POSTs: counted, but never cache-checked because writes/queries by body
    # are not cached.
    "qualtrim_chart": lambda a: [(f"/api/insights/{_sym(a)}/chart", {})],
    "qualtrim_compare": lambda a: [("/api/compare/chart", {})],
    "qualtrim_available_kpis": lambda a: [("/api/compare/kpi-metrics", {})],
    "qualtrim_add_watchlist_stock": lambda a: [
        (f"/api/watchlists/{a.get('watchlist_id')}/stock", {})],
    "qualtrim_add_portfolio_holding": lambda a: [
        (f"/api/portfolios/{a.get('portfolio_id')}/holdings", {})],
}

PLANS: dict[str, Callable[[dict], Plan]] = {**FMP_PLANS, **QUALTRIM_PLANS}


def backend_of(tool: str) -> str:
    return "qualtrim" if tool.startswith("qualtrim_") else "fmp"


def plan_for(tool: str, args: dict[str, Any]) -> Plan | None:
    """The (endpoint, params) legs a tool call will issue, or None if unmapped."""
    builder = PLANS.get(tool)
    if builder is None:
        return None
    try:
        return builder(args or {})
    except Exception:
        return None
