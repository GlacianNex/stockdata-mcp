"""Exercise every declared tool against a mocked upstream.

The point is coverage of the handlers themselves - argument plumbing, endpoint
construction, response shaping - without spending real requests. Any tool that
raises, or returns an error string when the upstream said 200, is a bug.
"""

from __future__ import annotations

import pytest

from fmp_qualtrim_mcp.server import mcp

# Plausible arguments per tool. Tools absent here take no arguments.
ARGS: dict[str, dict] = {
    "fmp_search": {"query": "apple", "limit": 3},
    "fmp_profile": {"symbol": "AAPL"},
    "fmp_quote": {"symbols": "AAPL"},
    "fmp_peers": {"symbol": "AAPL"},
    "fmp_income_statement": {"symbol": "AAPL", "limit": 2},
    "fmp_balance_sheet": {"symbol": "AAPL", "limit": 2},
    "fmp_cash_flow": {"symbol": "AAPL", "limit": 2},
    "fmp_key_metrics": {"symbol": "AAPL"},
    "fmp_ratios": {"symbol": "AAPL"},
    "fmp_financial_growth": {"symbol": "AAPL"},
    "fmp_financial_scores": {"symbol": "AAPL"},
    "fmp_revenue_segmentation": {"symbol": "AAPL"},
    "fmp_enterprise_values": {"symbol": "AAPL"},
    "fmp_analyst_estimates": {"symbol": "AAPL"},
    "fmp_price_target": {"symbol": "AAPL"},
    "fmp_grades": {"symbol": "AAPL"},
    "fmp_dcf": {"symbol": "AAPL"},
    "fmp_dividends": {"symbol": "KO"},
    "fmp_earnings": {"symbol": "AAPL"},
    "fmp_earnings_calendar": {"from_date": "2026-01-01", "to_date": "2026-01-31"},
    "fmp_historical_prices": {"symbol": "AAPL", "from_date": "2026-01-01",
                              "to_date": "2026-01-31"},
    "fmp_technical_indicator": {"symbol": "AAPL", "indicator": "rsi"},
    "fmp_screener": {"sector": "Technology", "limit": 5},
    "fmp_reference": {"kind": "sectors"},
    "fmp_market_movers": {"kind": "actives"},
    "fmp_sector_performance": {},
    "fmp_insider_trading": {"symbol": "AAPL"},
    "fmp_news": {"symbols": "AAPL"},
    "fmp_request": {"endpoint": "treasury-rates"},
    "qualtrim_overview": {"symbol": "AAPL"},
    "qualtrim_profile": {"symbol": "AAPL"},
    "qualtrim_quote": {"symbol": "AAPL"},
    "qualtrim_dcf": {"symbol": "AAPL"},
    "qualtrim_kpi_charts": {"symbol": "AAPL"},
    "qualtrim_chart": {"symbol": "AAPL"},
    "qualtrim_ai_analysis": {"symbol": "AAPL"},
    "qualtrim_analyst_estimates": {"symbol": "AAPL"},
    "qualtrim_compare": {"symbols": "AAPL,MSFT", "metrics": "revenue"},
    "qualtrim_available_kpis": {"symbols": "AAPL"},
    "qualtrim_portfolios": {},
    "qualtrim_portfolio": {"portfolio_id": "p-1"},
    "qualtrim_portfolio_look_through_earnings": {"portfolio_id": "p-1"},
    "qualtrim_portfolio_ai_analysis": {"portfolio_id": "p-1"},
    "qualtrim_portfolio_dividends": {},
    "qualtrim_watchlists": {},
    "qualtrim_watchlist": {"watchlist_id": "w-1"},
    "qualtrim_dip_finder": {"watchlist_id": "w-1"},
    "qualtrim_watchlist_valuation_ranges": {"watchlist_id": "w-1", "symbol": "AAPL"},
    "qualtrim_request": {"path": "/api/insights/AAPL/news"},
    "qualtrim_add_watchlist_stock": {"watchlist_id": "w-1", "symbol": "AAPL"},
    "qualtrim_add_portfolio_holding": {"portfolio_id": "p-1", "symbol": "AAPL",
                                       "shares": 1.0, "average_price": 100.0},
    "estimate_cost": {"calls": [{"tool": "fmp_profile", "args": {"symbol": "AAPL"}}]},
    "cache_clear": {"backend": "expired"},
    "usage_status": {},
    "backend_status": {},
}

WRITE_TOOLS = {"qualtrim_add_watchlist_stock", "qualtrim_add_portfolio_holding"}


async def test_every_tool_has_test_arguments():
    """Fail loudly when a tool is added without coverage here."""
    declared = {t.name for t in await mcp.list_tools()}
    assert declared - set(ARGS) == set(), "tools missing from ARGS"


@pytest.mark.parametrize("name", sorted(n for n in ARGS if n not in WRITE_TOOLS))
async def test_tool_returns_data(server, name):
    result = await getattr(server, name)(**ARGS[name])
    assert isinstance(result, str) and result
    assert not result.startswith("Error:"), f"{name} errored: {result[:200]}"


@pytest.mark.parametrize("name", sorted(WRITE_TOOLS))
async def test_write_tools_refuse_while_writes_disabled(server, name):
    """The guard is the safeguard; it must hold by default."""
    result = await getattr(server, name)(**ARGS[name])
    assert result.startswith("Error:")
    assert "QUALTRIM_ENABLE_WRITES" in result


async def test_qualtrim_request_rejects_non_api_paths(server):
    assert (await server.qualtrim_request("/etc/passwd")).startswith("Error:")


async def test_quote_with_several_symbols_falls_back_per_symbol(server, recorder):
    """On a free key the batch route is paid, so each symbol costs a request."""
    import httpx

    calls = {"n": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        recorder.requests.append(request)
        if "batch-quote" in request.url.path:
            calls["n"] += 1
            return httpx.Response(402, json={"Error Message": "paid plan required"})
        return httpx.Response(200, json=[{"symbol": "X", "price": 1.0}])

    server.fmp._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handle),
        base_url="https://financialmodelingprep.com/stable",
    )
    recorder.clear()
    result = await server.fmp_quote("AAPL,MSFT,NVDA")
    assert not result.startswith("Error:")
    assert calls["n"] == 1, "should try the batch route once"
    singles = [p for p in recorder.paths if p.endswith("/quote")]
    assert len(singles) == 3, "then one request per symbol"
