"""Claude keys paused for billing: one persisted pause per key, one Telegram alert per pause window (#297, #291).

The router (claude_primary) pauses a key that is out of credit or at its usage limit until the provider's resume time and stores that
in `cooldowns` of its own `router.sqlite3`. The speech corrector used its own in-memory cooldown capped at 10 minutes, so it kept
probing a key the router had paused for days. This module is the one view both read: a key's pause is the row's `until_time`, it
survives a restart, and a pause the corrector discovers is written back so the router honours it too.

The owner is told once per window: `pause_alerts` (a file of its own, next to the router's) remembers the `until_time` of the window
that was announced for a key. A skipped key announces nothing; a key that failed again after its pause ended has a new `until_time`
and so a new window. The table schema of `cooldowns` is the router's (backend/yandex/claude_primary.py State).
"""
from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Callable

LOG = logging.getLogger("aisis.key_pause")

BILLING_BACKOFF = (3600, 10800, 43200, 86400)   # the router's backoff for a billing failure that names no resume time: 1, 3, 12, 24 h
MAX_PAUSE_S = 62 * 86400                        # a resume time further away than any monthly usage limit is not believed
_COOLDOWNS = "CREATE TABLE IF NOT EXISTS cooldowns (keyhash TEXT PRIMARY KEY, until_time REAL NOT NULL, strikes INTEGER NOT NULL DEFAULT 0)"
_ALERTS = "CREATE TABLE IF NOT EXISTS pause_alerts (keyhash TEXT PRIMARY KEY, until_time REAL NOT NULL)"


def state_dir() -> Path:
    return Path(os.environ.get("AISIS_CLAUDE_STATE_DIR", str(Path.home() / ".local/state/aisis-yandex/claude")))


def tg_notify(text: str) -> None:
    """The owner's Telegram through the `tg` CLI (as bluegreen/failover.py does); never waits for it, never raises."""
    try:
        subprocess.Popen(["tg", "--subagent", "aisis-claude-keys", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as exc:
        LOG.warning("key_pause_alert_failed class=%s", type(exc).__name__)


def pause_until(now: float, cooldown_s: float, resume_at: float | None, escalate: bool, strikes: int) -> tuple[float, int | None]:
    """(when the key may be used again, the new strike count or None): the provider's own resume time when believable, else the failure's
    cooldown, grown along BILLING_BACKOFF for a billing failure."""
    if resume_at is not None and now < resume_at <= now + MAX_PAUSE_S:
        return resume_at, None
    if escalate:
        return now + max(cooldown_s, BILLING_BACKOFF[min(strikes, len(BILLING_BACKOFF) - 1)]), strikes + 1
    return now + cooldown_s, None


class KeyPause:
    def __init__(self, directory: Path | None = None, clock: Callable[[], float] = time.time,
                 notify: Callable[[str], None] = tg_notify):
        self.directory = directory or state_dir()
        self.clock = clock
        self.notify = notify

    def _connect(self, name: str, create: bool) -> sqlite3.Connection | None:
        path = self.directory / name
        if not create and not path.exists():
            return None
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return sqlite3.connect(path, timeout=1.0)

    def _router_row(self, column: str, fingerprint: str):
        db = self._connect("router.sqlite3", create=False)
        if db is None:
            return None
        try:
            return db.execute("SELECT %s FROM cooldowns WHERE keyhash=?" % column, (fingerprint,)).fetchone()
        finally:
            db.close()

    def paused_until(self, fingerprint: str) -> float | None:
        """The persisted resume time of a key that is paused now, else None (no file, no table or a failed read mean no pause)."""
        try:
            row = self._router_row("until_time", fingerprint)
        except sqlite3.Error as exc:
            LOG.warning("key_pause_read_failed class=%s", type(exc).__name__)
            return None
        return row[0] if row and row[0] > self.clock() else None

    def strikes(self, fingerprint: str) -> int:
        try:
            row = self._router_row("strikes", fingerprint)
        except sqlite3.Error:
            return 0
        return row[0] if row else 0

    def pause(self, fingerprint: str, until: float, strikes: int | None = None) -> None:
        """Pause a key until `until` (never shortening a longer pause), as the router's State.cooldown does."""
        try:
            db = self._connect("router.sqlite3", create=True)
            try:
                with db:
                    db.execute(_COOLDOWNS)
                    db.execute("INSERT INTO cooldowns(keyhash,until_time,strikes) VALUES(?,?,?) ON CONFLICT(keyhash) DO UPDATE SET "
                               "until_time=MAX(until_time,excluded.until_time), strikes=COALESCE(?,strikes)", (fingerprint, until, strikes or 0, strikes))
            finally:
                db.close()
        except sqlite3.Error as exc:
            LOG.warning("key_pause_write_failed class=%s", type(exc).__name__)

    def alert_once(self, fingerprint: str, slot: str, reason: str, until: float) -> bool:
        """Tell the owner that the key `slot` is paused until `until`, once per pause window; True when the message went out."""
        try:
            db = self._connect("key-pause-alerts.sqlite3", create=True)
            try:
                with db:
                    db.execute(_ALERTS)
                    row = db.execute("SELECT until_time FROM pause_alerts WHERE keyhash=?", (fingerprint,)).fetchone()
                    if row and row[0] > self.clock():   # the window announced for this key is still running: its skips and re-failures say nothing
                        return False
                    db.execute("INSERT INTO pause_alerts(keyhash,until_time) VALUES(?,?) ON CONFLICT(keyhash) DO UPDATE SET until_time=excluded.until_time",
                               (fingerprint, until))
            finally:
                db.close()
        except sqlite3.Error as exc:
            LOG.warning("key_pause_alert_state_failed class=%s", type(exc).__name__)
            return False
        self.notify("Claude-ключ %s на паузе до %s: %s" % (slot, time.strftime("%d.%m %H:%M", time.localtime(until)), reason))
        return True
