"""The cost registry must agree with what the tools actually send.

`estimate_cost` is only useful if its request plan matches reality. The
registry lives apart from the handlers, so it can drift; these tests run each
tool for real (against the mock) and check the preflight then reports the work
as already cached - which is only true if the keys line up exactly.
"""

from __future__ import annotations

import json

import pytest

from fmp_qualtrim_mcp import plans
from fmp_qualtrim_mcp.server import mcp

from tests.test_tools import ARGS

# POSTs are never cached, so a plan for them cannot be validated this way.
# The write tools are also refused while QUALTRIM_ENABLE_WRITES is unset.
NOT_CACHEABLE = {
    "qualtrim_chart", "qualtrim_compare", "qualtrim_available_kpis",
    "qualtrim_add_watchlist_stock", "qualtrim_add_portfolio_holding",
}
# Multi-symbol quoting is a worst-case estimate by design, not an exact count.
INEXACT = {"fmp_quote"}


async def test_every_remote_tool_has_a_plan():
    """A missing plan silently degrades estimate_cost to a guess of 1."""
    declared = {t.name for t in await mcp.list_tools()}
    # Only the pass-through escape hatches may lack a plan: their endpoint is
    # whatever the caller supplies, so there is nothing static to register.
    dynamic = {"fmp_request", "qualtrim_request"}
    remote = {n for n in declared
              if n.startswith(("fmp_", "qualtrim_")) and n not in dynamic}
    missing = sorted(n for n in remote if plans.plan_for(n, ARGS.get(n, {})) is None)
    assert missing == [], f"tools with no cost plan: {missing}"


def test_backend_routing():
    assert plans.backend_of("fmp_profile") == "fmp"
    assert plans.backend_of("qualtrim_overview") == "qualtrim"


def test_known_multi_request_tools():
    """These are the reason the tool-to-request ratio is not 1:1."""
    assert len(plans.plan_for("fmp_search", {"query": "x"})) == 2
    assert len(plans.plan_for("fmp_price_target", {"symbol": "AAPL"})) == 3
    assert len(plans.plan_for("fmp_profile", {"symbol": "AAPL"})) == 1
    # One symbol is one request; three fall back to three plus the batch attempt.
    assert len(plans.plan_for("fmp_quote", {"symbols": "AAPL"})) == 1
    assert len(plans.plan_for("fmp_quote", {"symbols": "A,B,C"})) == 4


@pytest.mark.parametrize(
    "name",
    sorted(n for n in ARGS
           if plans.PLANS.get(n) and n not in NOT_CACHEABLE and n not in INEXACT),
)
async def test_plan_matches_what_the_tool_actually_requests(server, name):
    """Run the tool, then assert the preflight sees its work as cached.

    This is the drift check: if the registry builds a different endpoint or
    different params than the handler, the cache keys differ and `cached`
    comes back short.
    """
    args = ARGS[name]
    await getattr(server, name)(**args)

    est = json.loads(await server.estimate_cost([{"tool": name, "args": args}]))
    entry = est["breakdown"][0]
    assert entry["cached"] == entry["requests"], (
        f"{name}: registry and handler disagree - "
        f"{entry['cached']}/{entry['requests']} legs matched"
    )
    assert entry["net"] == 0


async def test_estimate_flags_a_plan_that_would_exceed_the_budget(server, monkeypatch):
    from fmp_qualtrim_mcp import cache

    monkeypatch.setattr(cache, "FMP_DAILY_LIMIT", 1)
    est = json.loads(await server.estimate_cost([
        {"tool": "fmp_price_target", "args": {"symbol": "ZZZZ"}},
    ]))
    assert est["fmp_budget"]["would_exceed"] is True


async def test_unknown_tool_is_costed_conservatively(server):
    est = json.loads(await server.estimate_cost([{"tool": "not_a_tool", "args": {}}]))
    entry = est["breakdown"][0]
    assert entry["net"] == 1 and "registry" in entry["note"]
