"""Client for Qualtrim's private web API.

Qualtrim publishes no API. These routes were read off the shipped Angular
bundle, so treat them as unstable: they can change without notice.

Auth is an Express session cookie, not a bearer token:
  POST /api/auth/login  {username, password}  -> Set-Cookie: connect.sid=...
  everything else       sends that cookie automatically

(The app's bundle also keeps an `authTokens` entry in localStorage, but that
path is only exercised by its refresh call; the session cookie is what actually
authorises normal requests.)

See the README before enabling this backend; their Terms of Service restrict
automated retrieval without prior written consent.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx

from . import cache
from .util import Throttle, env_flag

BASE_URL = os.environ.get("QUALTRIM_BASE_URL", "https://www.qualtrim.com")

_DEFAULT_CACHE = Path.home() / ".cache" / "fmp-qualtrim-mcp" / "qualtrim-session.json"
SESSION_CACHE = Path(os.environ.get("QUALTRIM_SESSION_CACHE", str(_DEFAULT_CACHE))).expanduser()

SESSION_COOKIE = "connect.sid"
COOKIE_DOMAIN = "www.qualtrim.com"

# The web app sends a browser UA; matching it avoids being treated as an oddity.
USER_AGENT = os.environ.get(
    "QUALTRIM_USER_AGENT",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)


class QualtrimError(RuntimeError):
    """A Qualtrim request failed."""


class QualtrimAuthError(QualtrimError):
    """Login failed."""


class QualtrimClient:
    def __init__(self, username: str | None = None, password: str | None = None) -> None:
        self._username = username or os.environ.get("QUALTRIM_USERNAME", "")
        self._password = password or os.environ.get("QUALTRIM_PASSWORD", "")
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self._logged_in = False
        self._auth_lock = asyncio.Lock()
        self._throttle = Throttle(
            min_interval=float(os.environ.get("QUALTRIM_MIN_INTERVAL", "1.0")),
            max_concurrency=int(os.environ.get("QUALTRIM_MAX_CONCURRENCY", "2")),
        )

    @property
    def configured(self) -> bool:
        return bool(self._username and self._password)

    @property
    def writes_enabled(self) -> bool:
        return env_flag("QUALTRIM_ENABLE_WRITES", False)

    async def _http(self) -> httpx.AsyncClient:
        # See FMPClient._http: a pooled client is tied to its creating loop.
        loop = asyncio.get_running_loop()
        if self._client is not None and self._client_loop is not loop:
            self._client = None
        if self._client is None:
            self._client_loop = loop
            self._client = httpx.AsyncClient(
                base_url=BASE_URL,
                timeout=httpx.Timeout(45.0),
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._client_loop = None
            self._logged_in = False

    # -- session handling -----------------------------------------------

    def _load_cached_cookies(self) -> dict[str, str]:
        try:
            data = json.loads(SESSION_CACHE.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _store_cookies(self, client: httpx.AsyncClient) -> None:
        try:
            SESSION_CACHE.parent.mkdir(parents=True, exist_ok=True)
            SESSION_CACHE.write_text(json.dumps(dict(client.cookies)))
            SESSION_CACHE.chmod(0o600)
        except OSError:
            pass  # An unwritable cache just means we log in again next time.

    def _clear_cookies(self) -> None:
        try:
            SESSION_CACHE.unlink()
        except OSError:
            pass

    async def _login(self) -> None:
        if not self.configured:
            raise QualtrimAuthError(
                "QUALTRIM_USERNAME and QUALTRIM_PASSWORD are not set. The Qualtrim "
                "backend is disabled; the FMP tools are unaffected."
            )
        client = await self._http()
        async with self._throttle:
            response = await client.post(
                "/api/auth/login",
                json={"username": self._username, "password": self._password},
            )
        if response.status_code >= 400:
            raise QualtrimAuthError(
                f"Qualtrim login failed ({response.status_code}): {response.text[:300]}"
            )
        if not client.cookies.get(SESSION_COOKIE):
            raise QualtrimAuthError(
                f"Qualtrim login returned {response.status_code} but set no "
                f"'{SESSION_COOKIE}' cookie. Their auth scheme has changed."
            )
        self._logged_in = True
        self._store_cookies(client)

    async def _ensure_session(self) -> None:
        """Make sure the client carries a session cookie, restoring or logging in."""
        if self._logged_in:
            return
        client = await self._http()
        if not client.cookies.get(SESSION_COOKIE):
            for name, value in self._load_cached_cookies().items():
                client.cookies.set(name, value, domain=COOKIE_DOMAIN)
        if client.cookies.get(SESSION_COOKIE):
            self._logged_in = True  # Optimistic; a 401 below triggers a fresh login.
            return
        await self._login()

    # -- requests ---------------------------------------------------------

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        read_only: bool = False,
    ) -> Any:
        """Call one Qualtrim API route, re-authenticating once on a 401.

        Args:
            read_only: Mark a POST that only reads (Qualtrim uses POST for some
                queries) so it is not blocked by the write guard.
        """
        if method.upper() != "GET" and not read_only and not self.writes_enabled:
            raise QualtrimError(
                f"Refusing to {method.upper()} {path}: write access to your Qualtrim "
                "account is off. Set QUALTRIM_ENABLE_WRITES=true to allow it."
            )

        clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        for key, value in list(clean.items()):
            if isinstance(value, bool):
                clean[key] = str(value).lower()

        # Reads may be served from cache; writes always go upstream.
        cacheable = method.upper() == "GET"
        key = cache.make_key("qualtrim", path, clean)
        if cacheable:
            hit, payload = cache.store.get(key)
            if hit:
                cache.store.record("qualtrim", saved=1)
                return payload

        client = await self._http()

        for attempt in range(2):
            await self._ensure_session()
            async with self._throttle:
                response = await client.request(
                    method.upper(),
                    "/" + path.lstrip("/"),
                    params=clean or None,
                    json=json_body,
                )

            if response.status_code == 401 and attempt == 0:
                # Session expired or the restored cookie was stale: log in again.
                async with self._auth_lock:
                    self._logged_in = False
                    self._clear_cookies()
                    client.cookies.clear()
                    await self._login()
                continue

            if response.status_code == 401:
                raise QualtrimAuthError(
                    "Qualtrim rejected the credentials (401). Check QUALTRIM_USERNAME "
                    "and QUALTRIM_PASSWORD, and that the subscription is active."
                )
            if response.status_code == 403:
                raise QualtrimError(
                    f"Qualtrim returned 403 for '{path}'. This usually means the "
                    "subscription tier does not cover it."
                )
            if response.status_code == 404:
                raise QualtrimError(
                    f"Qualtrim returned 404 for '{path}'. Their private API changed; "
                    "this route no longer exists."
                )
            if response.status_code >= 400:
                raise QualtrimError(
                    f"Qualtrim returned {response.status_code} for '{path}': "
                    f"{response.text[:300]}"
                )

            cache.store.record("qualtrim", sent=1)

            if not response.content:
                return {"ok": True}
            try:
                result = response.json()
            except ValueError:
                return {"raw": response.text[:2000]}

            if cacheable:
                cache.store.put(key, "qualtrim", path, result,
                                cache.ttl_for("qualtrim", path, clean))
            return result

        raise QualtrimError(f"Qualtrim request to '{path}' failed after re-authenticating.")

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params)

    async def post_read(self, path: str, body: Any) -> Any:
        """POST a query that reads rather than writes (Qualtrim's chart routes)."""
        return await self.request("POST", path, json_body=body, read_only=True)
