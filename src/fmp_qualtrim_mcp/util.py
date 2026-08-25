"""Shared helpers: request throttling and response-size control."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

MAX_RESPONSE_CHARS = int(os.environ.get("MAX_RESPONSE_CHARS", "50000"))


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class Throttle:
    """Serialises requests to one host and enforces a minimum gap between them.

    Keeps us to a browsing-like request rate rather than a scraping-like one,
    which matters for the Qualtrim backend in particular.
    """

    def __init__(self, min_interval: float, max_concurrency: int = 4) -> None:
        self._min_interval = min_interval
        self._sem = asyncio.Semaphore(max_concurrency)
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def __aenter__(self) -> "Throttle":
        await self._sem.acquire()
        async with self._lock:
            gap = time.monotonic() - self._last
            if gap < self._min_interval:
                await asyncio.sleep(self._min_interval - gap)
            self._last = time.monotonic()
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._sem.release()


def as_text(payload: Any, limit: int | None = None) -> str:
    """Serialise a tool result, trimming it if it would flood the context.

    Lists are trimmed by dropping trailing items (so the newest/first rows
    survive); anything else is trimmed by character count.
    """
    limit = limit or MAX_RESPONSE_CHARS
    text = json.dumps(payload, indent=2, default=str)
    if len(text) <= limit:
        return text

    if isinstance(payload, list) and payload:
        kept = list(payload)
        while kept:
            kept.pop()
            trimmed = json.dumps(kept, indent=2, default=str)
            if len(trimmed) <= limit - 200:
                note = (
                    f"\n\n[truncated: showing {len(kept)} of {len(payload)} items. "
                    "Narrow the request (fewer periods, a date range, or a limit) "
                    "to see the rest.]"
                )
                return trimmed + note
    return text[:limit] + "\n\n[truncated: response exceeded the size limit.]"


def load_env_file(path: "Path | None" = None) -> list[str]:
    """Load KEY=VALUE pairs from a .env file into os.environ.

    Existing environment variables always win, so an MCP client that passes
    credentials via `-e` overrides whatever is on disk. Returns the names of
    the keys that were loaded — never the values.
    """
    if path is None:
        env_override = os.environ.get("FMP_QUALTRIM_ENV_FILE")
        path = Path(env_override) if env_override else Path(__file__).resolve().parents[2] / ".env"

    try:
        raw = path.read_text()
    except OSError:
        return []

    loaded: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded
