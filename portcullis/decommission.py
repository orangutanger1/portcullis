"""A sanctioned exit that costs time instead of a fight.

An uninstaller you can run on impulse is not a speed bump, and a tool with no
exit at all is one you eventually take apart with a hammer — and then never
reinstall. So there is exactly one supported way out: file a request, wait out
the delay, and the supervisor decommissions itself.

The delay is enforced by the SYSTEM process, not by the account asking. Filing is
free and cancelling is free; only the waiting is not.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from .config import Store

DEFAULT_DELAY_HOURS = 48
MARKER = "decommission.json"


def _now(clock) -> dt.datetime:
    return clock() if clock else dt.datetime.now()


def marker_path(store: Store) -> Path:
    return store.paths.root / MARKER


def delay_hours(store: Store) -> float:
    rules, _ = store.raw()
    try:
        hours = float(rules.get("decommission_delay_hours", DEFAULT_DELAY_HOURS))
    except (TypeError, ValueError):
        return float(DEFAULT_DELAY_HOURS)
    return max(0.0, hours)


def _read(store: Store) -> dict | None:
    try:
        data = json.loads(marker_path(store).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def request(store: Store, reason: str = "", clock=None) -> dict:
    """File a decommission request. Filing again does not restart the clock."""
    existing = _read(store)
    if existing:
        return status(store, clock)
    now = _now(clock)
    payload = {
        "requested": now.isoformat(timespec="seconds"),
        "reason": (reason or "").strip()[:500],
        "delay_hours": delay_hours(store),
    }
    marker_path(store).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return status(store, clock)


def cancel(store: Store) -> dict:
    """Always permitted. Changing your mind about leaving is not a bypass."""
    try:
        marker_path(store).unlink()
    except OSError:
        pass
    return {"pending": False, "cancelled": True}


def status(store: Store, clock=None) -> dict:
    data = _read(store)
    if not data:
        return {"pending": False, "matured": False, "delay_hours": delay_hours(store)}
    try:
        requested = dt.datetime.fromisoformat(str(data.get("requested")))
    except ValueError:
        # An unreadable marker must not become an instant exit.
        return {"pending": False, "matured": False, "delay_hours": delay_hours(store)}
    hours = float(data.get("delay_hours") or delay_hours(store))
    matures = requested + dt.timedelta(hours=hours)
    now = _now(clock)
    remaining = matures - now
    return {
        "pending": True,
        "matured": now >= matures,
        "requested": requested.isoformat(timespec="seconds"),
        "matures_at": matures.isoformat(timespec="seconds"),
        "remaining_seconds": max(0, int(remaining.total_seconds())),
        "reason": data.get("reason", ""),
        "delay_hours": hours,
    }


def describe(state: dict) -> str:
    if not state.get("pending"):
        return "none pending"
    if state.get("matured"):
        return "matured — the gate will remove itself"
    seconds = state.get("remaining_seconds", 0)
    hours, minutes = divmod(seconds // 60, 60)
    return f"pending, {hours}h {minutes:02d}m remaining (matures {state['matures_at']})"
