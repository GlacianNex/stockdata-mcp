"""Disk-backed response cache and upstream-request accounting.

Two jobs, one SQLite file:

* **Cache.** A hit costs zero upstream requests. TTL is chosen per endpoint —
  historical bars that lie wholly in the past never expire, because a close
  from last November is not going to change. Quotes get seconds.
* **Usage.** Every request that actually leaves the machine is counted against
  the day, so `usage_status` can say what is left before something 429s.

The store is **global, not per client**. Every server process for this user
opens the same file, so Claude Code and Claude Desktop share one cache and one
running total. That is required for correctness, not just efficiency: the FMP
quota belongs to the API key, and both apps use the same key. A per-process
cache would double the spend and give each app a different idea of what is
left.

WAL plus a busy timeout is what makes concurrent processes safe here.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_CACHE_HOME = Path.home() / ".cache" / "fmp-qualtrim-mcp"
_LEGACY_HOME = Path.home() / ".cache" / "stockdata-mcp"
_DEFAULT_DB = _CACHE_HOME / "cache.db"
DB_PATH = Path(os.environ.get("FMP_QUALTRIM_CACHE_DB", str(_DEFAULT_DB))).expanduser()

CACHE_ENABLED = os.environ.get("FMP_QUALTRIM_CACHE", "true").strip().lower() not in {
    "0", "false", "no", "off",
}

# FMP's free tier is ~250 requests/day. Override when on a paid plan.
FMP_DAILY_LIMIT = int(os.environ.get("FMP_DAILY_LIMIT", "250"))

MINUTE = 60
HOUR = 3600
DAY = 86400

# How long a response stays fresh, by endpoint. Longest matching prefix wins.
# `None` means it never expires.
TTL_RULES: list[tuple[str, int | None]] = [
    # Volatile — a price now is not a price in a minute.
    ("quote", MINUTE),
    ("quote-short", MINUTE),
    ("batch-quote", MINUTE),
    ("batch-quote-short", MINUTE),
    ("aftermarket-quote", 5 * MINUTE),
    ("aftermarket-trade", 5 * MINUTE),
    ("stock-price-change", 5 * MINUTE),
    ("biggest-gainers", 5 * MINUTE),
    ("biggest-losers", 5 * MINUTE),
    ("most-actives", 5 * MINUTE),
    # Daily-ish — moves with the market but not tick by tick.
    ("market-capitalization", HOUR),
    ("sector-performance-snapshot", HOUR),
    ("sector-pe-snapshot", HOUR),
    ("ratings-snapshot", 6 * HOUR),
    ("price-target-summary", 6 * HOUR),
    ("price-target-consensus", 6 * HOUR),
    ("grades", 6 * HOUR),
    ("grades-consensus", 6 * HOUR),
    ("news", HOUR),
    # Slow — restatements happen, but not between two questions.
    ("profile", 7 * DAY),
    ("stock-peers", 7 * DAY),
    ("income-statement", DAY),
    ("balance-sheet-statement", DAY),
    ("cash-flow-statement", DAY),
    ("key-metrics", DAY),
    ("ratios", DAY),
    ("financial-growth", DAY),
    ("financial-scores", DAY),
    ("enterprise-values", DAY),
    ("revenue-product-segmentation", DAY),
    ("revenue-geographic-segmentation", DAY),
    ("analyst-estimates", DAY),
    ("discounted-cash-flow", 12 * HOUR),
    ("levered-discounted-cash-flow", 12 * HOUR),
    ("dividends", DAY),
    ("earnings", 6 * HOUR),
    ("earnings-calendar", 6 * HOUR),
    # Reference data barely moves.
    ("available-sectors", 30 * DAY),
    ("available-industries", 30 * DAY),
    ("available-exchanges", 30 * DAY),
    ("available-countries", 30 * DAY),
    ("sp500-constituent", 7 * DAY),
    ("nasdaq-constituent", 7 * DAY),
    ("dowjones-constituent", 7 * DAY),
    ("search-symbol", 7 * DAY),
    ("search-name", 7 * DAY),
]

DEFAULT_TTL = 15 * MINUTE

# Qualtrim: everything short-lived except its own account data, which the user
# changes by hand and rarely.
QUALTRIM_TTL_RULES: list[tuple[str, int]] = [
    ("/api/quotes/", MINUTE),
    ("/api/portfolios", 10 * MINUTE),
    ("/api/watchlists", 10 * MINUTE),
    ("/api/insights/", 6 * HOUR),
    ("/api/compare/", 6 * HOUR),
]


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def next_reset() -> datetime:
    """Midnight UTC — when we roll our own daily counter over."""
    tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
    return datetime.combine(tomorrow, datetime.min.time(), tzinfo=timezone.utc)


def _range_is_closed(params: dict[str, Any]) -> bool:
    """True when a date range ends strictly before today.

    A historical window that runs up to today still has a moving edge — the
    latest bar changes until the close. Only a window that already ended is
    genuinely immutable.
    """
    end = params.get("to") or params.get("to_date")
    if not end:
        return False
    try:
        return date.fromisoformat(str(end)[:10]) < datetime.now(timezone.utc).date()
    except ValueError:
        return False


def ttl_for(backend: str, endpoint: str, params: dict[str, Any]) -> int | None:
    """Seconds this response stays fresh; None means forever."""
    if backend == "qualtrim":
        for prefix, ttl in QUALTRIM_TTL_RULES:
            if endpoint.startswith(prefix):
                return ttl
        return DEFAULT_TTL

    path = endpoint.lstrip("/")

    # The immutability case: past bars never change, so never expire them.
    if path.startswith(("historical-price-eod", "historical-chart", "technical-indicators")):
        return None if _range_is_closed(params) else 15 * MINUTE

    best: tuple[int, int | None] | None = None
    for prefix, ttl in TTL_RULES:
        if path.startswith(prefix) and (best is None or len(prefix) > best[0]):
            best = (len(prefix), ttl)
    return best[1] if best else DEFAULT_TTL


def make_key(backend: str, endpoint: str, params: dict[str, Any]) -> str:
    clean = {k: v for k, v in params.items() if k != "apikey" and v is not None}
    return json.dumps(
        {"b": backend, "e": endpoint.strip("/"), "p": clean}, sort_keys=True, default=str
    )


def _migrate_legacy_cache(path: Path) -> None:
    """Carry a pre-rename cache over, once.

    The old location was ~/.cache/stockdata-mcp. Its contents are still valid —
    notably the historical bars, which never expire — so move rather than
    orphan them. Only runs when the new database does not yet exist.
    """
    if path.exists() or path != _DEFAULT_DB:
        return
    legacy = _LEGACY_HOME / "cache.db"
    if not legacy.exists():
        return
    try:
        for suffix in ("", "-wal", "-shm"):
            src = legacy.with_name(legacy.name + suffix)
            if src.exists():
                shutil.copy2(src, path.with_name(path.name + suffix))
    except OSError:
        pass  # A failed migration just means a cold cache, not a broken one.


class Store:
    def __init__(self, path: Path = DB_PATH) -> None:
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        _migrate_legacy_cache(path)
        self._db = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
        # WAL lets other server processes read while one writes; busy_timeout
        # makes a concurrent writer wait its turn instead of raising "locked".
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=15000")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS cache (
                key        TEXT PRIMARY KEY,
                backend    TEXT NOT NULL,
                endpoint   TEXT NOT NULL,
                payload    TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL
            );
            CREATE TABLE IF NOT EXISTS usage (
                day     TEXT NOT NULL,
                backend TEXT NOT NULL,
                sent    INTEGER NOT NULL DEFAULT 0,
                saved   INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, backend)
            );
            """
        )
        self._db.commit()

    # -- cache ------------------------------------------------------------

    def get(self, key: str) -> tuple[bool, Any]:
        """Return (hit, payload). Expired rows are treated as misses."""
        if not CACHE_ENABLED:
            return False, None
        with self._lock:
            row = self._db.execute(
                "SELECT payload, expires_at FROM cache WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return False, None
        payload, expires_at = row
        if expires_at is not None and expires_at < time.time():
            return False, None
        return True, json.loads(payload)

    def put(self, key: str, backend: str, endpoint: str, payload: Any, ttl: int | None) -> None:
        if not CACHE_ENABLED:
            return
        expires_at = None if ttl is None else time.time() + ttl
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?,?)",
                (key, backend, endpoint, json.dumps(payload, default=str),
                 time.time(), expires_at),
            )
            self._db.commit()

    def has_fresh(self, key: str) -> bool:
        hit, _ = self.get(key)
        return hit

    def clear(self, backend: str | None = None, expired_only: bool = False) -> int:
        with self._lock:
            if expired_only:
                cur = self._db.execute(
                    "DELETE FROM cache WHERE expires_at IS NOT NULL AND expires_at < ?",
                    (time.time(),),
                )
            elif backend:
                cur = self._db.execute("DELETE FROM cache WHERE backend = ?", (backend,))
            else:
                cur = self._db.execute("DELETE FROM cache")
            self._db.commit()
            return cur.rowcount

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total, immortal = self._db.execute(
                "SELECT COUNT(*), SUM(expires_at IS NULL) FROM cache"
            ).fetchone()
            by_backend = dict(
                self._db.execute("SELECT backend, COUNT(*) FROM cache GROUP BY backend").fetchall()
            )
        return {
            "entries": total or 0,
            "never_expire": immortal or 0,
            "by_backend": by_backend,
            "enabled": CACHE_ENABLED,
        }

    # -- usage ------------------------------------------------------------

    def record(self, backend: str, sent: int = 0, saved: int = 0) -> None:
        """Atomic upsert — safe when several server processes count at once."""
        with self._lock:
            self._db.execute(
                "INSERT INTO usage (day, backend, sent, saved) VALUES (?,?,?,?) "
                "ON CONFLICT(day, backend) DO UPDATE SET sent = sent + ?, saved = saved + ?",
                (_today(), backend, sent, saved, sent, saved),
            )
            self._db.commit()

    def usage(self, backend: str, day: str | None = None) -> dict[str, int]:
        with self._lock:
            row = self._db.execute(
                "SELECT sent, saved FROM usage WHERE day = ? AND backend = ?",
                (day or _today(), backend),
            ).fetchone()
        return {"sent": row[0] if row else 0, "saved": row[1] if row else 0}


store = Store()
