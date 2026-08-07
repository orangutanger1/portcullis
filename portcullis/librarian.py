"""Library mutations, and the one rule that makes an allowlist mean anything:
you cannot extend it while the gate is down.
"""

from __future__ import annotations

import datetime as dt
import re

from .config import Store
from .rules import _PLAYLIST_ID, _VIDEO_ID, Library


class Refused(Exception):
    """A mutation the policy will not perform."""


def _now(clock) -> dt.datetime:
    return clock() if clock else dt.datetime.now()


def state(store: Store, clock=None) -> dict:
    now = _now(clock)
    ruleset = store.ruleset()
    _, raw = store.raw()
    meta = raw.get("meta") or {}
    videos = []
    for video_id in raw.get("videos", ()):
        if not _VIDEO_ID.match(str(video_id)):
            continue
        info = meta.get(video_id) or {}
        videos.append(
            {
                "id": video_id,
                "title": info.get("title") or "",
                "channel": info.get("channel") or "",
                "added": info.get("added") or "",
            }
        )
    videos.sort(key=lambda v: v["added"], reverse=True)
    focus = ruleset.is_focus(now)
    return {
        "focus": focus,
        "open_at": ruleset.open_at(now),
        "videos": videos,
        "playlists": sorted(ruleset.library.playlists),
        "channels": sorted(ruleset.library.channels),
        "locked": focus,
    }


def _require_open(store: Store, clock) -> None:
    ruleset = store.ruleset()
    now = _now(clock)
    if ruleset.is_focus(now):
        opens = ruleset.open_at(now) or "later"
        raise Refused(f"The library is locked until {opens}.")


def add_video(store: Store, video_id: str, title: str = "", channel: str = "", clock=None) -> dict:
    video_id = (video_id or "").strip()
    if not _VIDEO_ID.match(video_id):
        raise Refused("That is not a YouTube video id.")
    _require_open(store, clock)
    _, raw = store.raw()
    videos = [v for v in raw.get("videos", ()) if isinstance(v, str)]
    if video_id not in videos:
        videos.append(video_id)
    meta = dict(raw.get("meta") or {})
    meta[video_id] = {
        "title": (title or "").strip()[:200],
        "channel": (channel or "").strip()[:120],
        "added": _now(clock).isoformat(timespec="seconds"),
    }
    raw["videos"] = videos
    raw["meta"] = meta
    store.save_library(raw)
    return {"ok": True, "id": video_id}


def remove_video(store: Store, video_id: str, clock=None) -> dict:
    """Removal is always permitted. Shrinking the allowlist is never a bypass."""
    _, raw = store.raw()
    raw["videos"] = [v for v in raw.get("videos", ()) if v != video_id]
    meta = dict(raw.get("meta") or {})
    meta.pop(video_id, None)
    raw["meta"] = meta
    store.save_library(raw)
    return {"ok": True, "id": video_id}


_HANDLE = re.compile(r"^[a-z0-9._-]{3,60}$")
_CHANNEL_ID_CI = re.compile(r"^uc[a-z0-9_-]{22}$")


def add_collection(store: Store, kind: str, value: str, clock=None) -> dict:
    value = (value or "").strip()
    if kind == "playlists":
        if not _PLAYLIST_ID.match(value):
            raise Refused("That is not a playlist id.")
    elif kind == "channels":
        value = value.lstrip("@").lower()
        if not (_CHANNEL_ID_CI.match(value) or _HANDLE.match(value)):
            raise Refused("Give a channel handle (@name) or a UC… channel id.")
    else:
        raise Refused(f"unknown collection {kind!r}")
    _require_open(store, clock)
    _, raw = store.raw()
    items = [x for x in raw.get(kind, ()) if isinstance(x, str)]
    if value not in items:
        items.append(value)
    raw[kind] = items
    store.save_library(raw)
    return {"ok": True, "value": value}


def remove_collection(store: Store, kind: str, value: str, clock=None) -> dict:
    if kind not in ("playlists", "channels"):
        raise Refused(f"unknown collection {kind!r}")
    _, raw = store.raw()
    raw[kind] = [x for x in raw.get(kind, ()) if x != value]
    store.save_library(raw)
    return {"ok": True, "value": value}


def library_of(store: Store) -> Library:
    return store.ruleset().library
