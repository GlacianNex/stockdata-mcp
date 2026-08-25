"""Every declared tool must carry all four behaviour hints, as booleans.

Directories reject tools where any hint is missing or non-boolean, and hosts
use them to warn before invoking. A hint that disagrees with the handler is
worse than no hint, so the values are asserted against known behaviour too.
"""

from __future__ import annotations

import pytest

from fmp_qualtrim_mcp.server import mcp

HINTS = ("read_only_hint", "destructive_hint", "idempotent_hint", "open_world_hint")


async def _tools():
    return {t.name: t for t in await mcp.list_tools()}


async def test_every_tool_declares_all_four_hints():
    for name, tool in (await _tools()).items():
        assert tool.annotations is not None, f"{name} has no annotations"
        for hint in HINTS:
            value = getattr(tool.annotations, hint)
            assert isinstance(value, bool), f"{name}.{hint} is {value!r}, expected a bool"


async def test_hints_serialise_to_camel_case():
    """The wire format uses camelCase; directories look for those names."""
    tool = (await _tools())["fmp_profile"]
    dumped = tool.annotations.model_dump(by_alias=True, exclude_none=True)
    assert set(dumped) == {
        "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint",
    }


async def test_write_tools_are_not_marked_read_only():
    """Mislabelling a write as read-only would defeat the host's warning."""
    tools = await _tools()
    for name in ("qualtrim_add_watchlist_stock", "qualtrim_add_portfolio_holding"):
        a = tools[name].annotations
        assert a.read_only_hint is False
        assert a.open_world_hint is True
        assert a.idempotent_hint is False, "adding twice can create two entries"


async def test_cache_clear_is_destructive_but_idempotent():
    a = (await _tools())["cache_clear"].annotations
    assert a.read_only_hint is False
    assert a.destructive_hint is True
    assert a.idempotent_hint is True, "clearing twice leaves the same empty state"
    assert a.open_world_hint is False, "touches local state only"


@pytest.mark.parametrize("name", ["usage_status", "estimate_cost", "backend_status"])
async def test_local_tools_are_not_open_world(name):
    a = (await _tools())[name].annotations
    assert a.open_world_hint is False
    assert a.read_only_hint is True


async def test_remote_reads_are_read_only_and_open_world():
    tools = await _tools()
    local = {"usage_status", "estimate_cost", "backend_status", "cache_clear"}
    writes = {"qualtrim_add_watchlist_stock", "qualtrim_add_portfolio_holding"}
    for name, tool in tools.items():
        if name in local or name in writes:
            continue
        a = tool.annotations
        assert a.read_only_hint is True, f"{name} should be read-only"
        assert a.destructive_hint is False, f"{name} should not be destructive"
        assert a.open_world_hint is True, f"{name} reaches an external API"
