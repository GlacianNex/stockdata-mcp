"""Client for the Financial Modeling Prep 'stable' API.

FMP retired the /api/v3 and /api/v4 routes; everything here targets
https://financialmodelingprep.com/stable. Auth is a single API key, sent as
the `apikey` query parameter.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx

from . import cache
from .util import Throttle

BASE_URL = os.environ.get("FMP_BASE_URL", "https://financialmodelingprep.com/stable")


class FMPError(RuntimeError):
    """An FMP request failed in a way worth showing the user verbatim."""


class FMPClient:
    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or os.environ.get("FMP_API_KEY", "")
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self._throttle = Throttle(
            min_interval=float(os.environ.get("FMP_MIN_INTERVAL", "0.1")),
            max_concurrency=int(os.environ.get("FMP_MAX_CONCURRENCY", "6")),
        )

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    async def _http(self) -> httpx.AsyncClient:
        # A pooled client belongs to the loop that created it; if the host runs
        # us under a different loop, its sockets are dead. Rebuild in that case.
        loop = asyncio.get_running_loop()
        if self._client is not None and self._client_loop is not loop:
            self._client = None
        if self._client is None:
            self._client_loop = loop
            self._client = httpx.AsyncClient(
                base_url=BASE_URL,
                timeout=httpx.Timeout(30.0),
                headers={"Accept": "application/json"},
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._client_loop = None

    async def get(self, endpoint: str, **params: Any) -> Any:
        """GET one stable endpoint. `params` with a value of None are dropped."""
        if not self._api_key:
            raise FMPError(
                "FMP_API_KEY is not set. Create a free key at "
                "https://site.financialmodelingprep.com/developer/docs and set "
                "FMP_API_KEY in the server environment."
            )

        query = {k: v for k, v in params.items() if v is not None and v != ""}
        # Booleans must go over the wire lowercased, not as Python's True/False.
        for key, value in list(query.items()):
            if isinstance(value, bool):
                query[key] = str(value).lower()
        key = cache.make_key("fmp", endpoint, query)
        hit, payload = cache.store.get(key)
        if hit:
            cache.store.record("fmp", saved=1)
            return payload

        query["apikey"] = self._api_key

        client = await self._http()
        async with self._throttle:
            response = await client.get("/" + endpoint.lstrip("/"), params=query)
        cache.store.record("fmp", sent=1)

        if response.status_code == 401:
            raise FMPError("FMP rejected the API key (401). Check FMP_API_KEY.")
        if response.status_code in (402, 403):
            raise FMPError(
                f"FMP returned {response.status_code} for '{endpoint}'. This endpoint is "
                "usually not included in the free tier — it needs a paid plan."
            )
        if response.status_code == 429:
            raise FMPError(
                "FMP rate limit hit (429). The free tier allows roughly 250 requests "
                "per day; wait a bit or upgrade the plan."
            )
        if response.status_code >= 400:
            raise FMPError(
                f"FMP returned {response.status_code} for '{endpoint}': "
                f"{response.text[:400]}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise FMPError(f"FMP returned a non-JSON body for '{endpoint}'.") from exc

        # FMP signals some failures with a 200 and an error object.
        if isinstance(payload, dict) and "Error Message" in payload:
            raise FMPError(f"FMP error for '{endpoint}': {payload['Error Message']}")

        cache.store.put(key, "fmp", endpoint, payload,
                        cache.ttl_for("fmp", endpoint, query))
        return payload
