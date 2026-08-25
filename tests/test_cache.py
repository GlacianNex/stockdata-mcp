"""Cache semantics: what is reused, for how long, and what it costs."""

from __future__ import annotations

from fmp_qualtrim_mcp import cache


def test_closed_date_range_never_expires():
    """A close that already happened cannot change, so it need never refetch."""
    ttl = cache.ttl_for("fmp", "historical-price-eod/light",
                        {"symbol": "AAPL", "from": "2020-01-01", "to": "2020-12-31"})
    assert ttl is None


def test_open_ended_range_still_expires():
    """A window running up to today has a moving edge - the latest bar changes."""
    assert cache.ttl_for("fmp", "historical-price-eod/light", {"symbol": "AAPL"}) == 900
    today = cache.datetime.now(cache.timezone.utc).date().isoformat()
    assert cache.ttl_for("fmp", "historical-chart/1day",
                         {"symbol": "AAPL", "to": today}) == 900


def test_quotes_are_short_lived_and_reference_data_is_not():
    assert cache.ttl_for("fmp", "quote", {"symbol": "AAPL"}) == 60
    assert cache.ttl_for("fmp", "available-sectors", {}) == 30 * cache.DAY
    assert cache.ttl_for("fmp", "profile", {"symbol": "AAPL"}) == 7 * cache.DAY


def test_longest_prefix_wins():
    """'quote' and 'quote-short' must not collide into the same rule."""
    assert cache.ttl_for("fmp", "quote-short", {}) == 60
    assert cache.ttl_for("fmp", "batch-quote", {}) == 60


def test_keys_ignore_the_api_key_and_argument_order():
    a = cache.make_key("fmp", "profile", {"symbol": "AAPL", "apikey": "secret-1"})
    b = cache.make_key("fmp", "profile", {"apikey": "secret-2", "symbol": "AAPL"})
    assert a == b, "the same query must hit regardless of key or ordering"


def test_keys_separate_backends_and_params():
    assert cache.make_key("fmp", "x", {}) != cache.make_key("qualtrim", "x", {})
    assert (cache.make_key("fmp", "profile", {"symbol": "AAPL"})
            != cache.make_key("fmp", "profile", {"symbol": "MSFT"}))


def test_store_round_trip_and_expiry():
    store = cache.store
    store.clear()
    key = cache.make_key("fmp", "test-endpoint", {"a": 1})

    assert store.get(key) == (False, None)
    store.put(key, "fmp", "test-endpoint", {"v": 1}, ttl=60)
    assert store.get(key) == (True, {"v": 1})

    expired = cache.make_key("fmp", "test-endpoint", {"a": 2})
    store.put(expired, "fmp", "test-endpoint", {"v": 2}, ttl=-1)
    assert store.get(expired) == (False, None), "past its TTL counts as a miss"

    store.clear()


def test_usage_counts_sent_and_saved_separately():
    store = cache.store
    day = cache.datetime.now(cache.timezone.utc).strftime("%Y-%m-%d")
    before = store.usage("fmp", day)
    store.record("fmp", sent=2)
    store.record("fmp", saved=3)
    after = store.usage("fmp", day)
    assert after["sent"] == before["sent"] + 2
    assert after["saved"] == before["saved"] + 3


async def test_second_identical_call_sends_nothing(server, recorder):
    """The whole point: a repeat costs zero upstream requests."""
    recorder.clear()
    await server.fmp_profile("AAPL")
    first = len(recorder.requests)
    assert first == 1

    await server.fmp_profile("AAPL")
    assert len(recorder.requests) == first, "second call must be served from cache"


async def test_multi_leg_tool_caches_every_leg(server, recorder):
    recorder.clear()
    await server.fmp_price_target("AAPL")
    assert len(recorder.requests) == 3, "summary + consensus + ratings"

    recorder.clear()
    await server.fmp_price_target("AAPL")
    assert recorder.requests == []


async def test_writes_are_never_served_from_cache(server, recorder):
    """A POST must always reach upstream, even repeated."""
    import os

    os.environ["QUALTRIM_ENABLE_WRITES"] = "true"
    try:
        recorder.clear()
        await server.qualtrim_add_watchlist_stock("w-1", "AAPL")
        await server.qualtrim_add_watchlist_stock("w-1", "AAPL")
        posts = [r for r in recorder.requests if r.method == "POST"
                 and "login" not in r.url.path]
        assert len(posts) == 2, "writes must not be cached"
    finally:
        os.environ.pop("QUALTRIM_ENABLE_WRITES", None)
