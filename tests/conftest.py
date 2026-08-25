"""Test fixtures.

Everything here runs against a throwaway cache and a mocked transport, so the
suite exercises real tool code paths without spending a single upstream
request or touching the user's Qualtrim account.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

# Must be set before fmp_qualtrim_mcp is imported: the cache opens its database
# and reads its limits at import time.
_TMP = Path(tempfile.mkdtemp(prefix="stockdata-tests-"))
os.environ["FMP_QUALTRIM_CACHE_DB"] = str(_TMP / "cache.db")
os.environ["FMP_QUALTRIM_ENV_FILE"] = str(_TMP / "absent.env")  # never load the real .env
os.environ.setdefault("FMP_API_KEY", "test-key")
os.environ.setdefault("QUALTRIM_USERNAME", "test@example.com")
os.environ.setdefault("QUALTRIM_PASSWORD", "test-password")
os.environ.pop("QUALTRIM_ENABLE_WRITES", None)

import httpx  # noqa: E402
import pytest  # noqa: E402


class Recorder:
    """Captures every request the clients actually make."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    @property
    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def endpoints(self, prefix: str = "/") -> list[str]:
        return [p[len(prefix):] if p.startswith(prefix) else p for p in self.paths]

    def clear(self) -> None:
        self.requests.clear()


def _fmp_payload(path: str) -> object:
    """A plausible response for any FMP endpoint."""
    if "screener" in path or "constituent" in path or path.endswith("-list"):
        return [{"symbol": "AAPL", "companyName": "Apple Inc.", "marketCap": 1}]
    if "available-" in path:
        return [{"sector": "Technology"}]
    return [{"symbol": "AAPL", "date": "2025-09-27", "price": 100.0, "value": 1}]


def _qualtrim_payload(path: str) -> object:
    if path.startswith("/api/portfolios") and path.count("/") == 2:
        return [{"id": "p-1", "name": "Main", "holdings": []}]
    if path.startswith("/api/watchlists") and path.count("/") == 2:
        return [{"id": "w-1", "name": "Passive", "stocks": []}]
    return {"data": {"info": {}}, "meta": {}}


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
async def server(recorder: Recorder):
    """The real server module, with both clients wired to a mock transport."""
    from fmp_qualtrim_mcp import cache
    from fmp_qualtrim_mcp import server as S

    def handle(request: httpx.Request) -> httpx.Response:
        recorder.requests.append(request)
        path = request.url.path
        if path.startswith("/api/auth/login"):
            return httpx.Response(
                200, json={"email": "test@example.com"},
                headers={"set-cookie": "connect.sid=fake-session; Path=/; HttpOnly"},
            )
        if path.startswith("/api/"):
            return httpx.Response(200, json=_qualtrim_payload(path))
        return httpx.Response(200, json=_fmp_payload(path))

    transport = httpx.MockTransport(handle)
    import asyncio

    loop = asyncio.get_running_loop()
    for client, base in ((S.fmp, "https://financialmodelingprep.com/stable"),
                         (S.qualtrim, "https://www.qualtrim.com")):
        client._client = httpx.AsyncClient(transport=transport, base_url=base)
        client._client_loop = loop
    S.qualtrim._logged_in = False

    cache.store.clear()
    yield S

    for client in (S.fmp, S.qualtrim):
        await client.aclose()
    cache.store.clear()
