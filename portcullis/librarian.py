"""Library mutations, and the one rule that makes an allowlist mean anything:
you cannot extend it while the gate is down.
"""

from __future__ import annotations

import datetime as dt
import re

from . import youtube_api
from .config import Store
from .rules import _PLAYLIST_ID, _VIDEO_ID, Library, extract_playlist_id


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
        "playlists": [
            {
                "id": playlist_id,
                "videos": (raw.get("playlist_meta") or {}).get(playlist_id, {}).get("count", 0),
                "refreshed": (raw.get("playlist_meta") or {}).get(playlist_id, {}).get(
                    "refreshed", ""
                ),
            }
            for playlist_id in sorted(ruleset.library.playlists)
        ],
        "channels": sorted(ruleset.library.channels),
        "playlist_videos": len(ruleset.library.playlist_videos),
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
        value = extract_playlist_id(value) or value
        if not _PLAYLIST_ID.match(value):
            raise Refused("That is not a playlist link or id.")
    elif kind == "channels":
        value = value.lstrip("@").lower()
        if not (_CHANNEL_ID_CI.match(value) or _HANDLE.match(value)):
            raise Refused("Give a channel handle (@name) or a UC… channel id.")
    else:
        raise Refused(f"unknown collection {kind!r}")
    _require_open(store, clock)

    members: list[str] | None = None
    if kind == "playlists":
        # Resolve before storing: a playlist nobody can read is not an allowlist
        # entry, it is a silent hole.
        try:
            members = youtube_api.fetch_playlist_videos(value)
        except youtube_api.LookupError_ as exc:
            raise Refused(str(exc)) from exc

    _, raw = store.raw()
    items = [x for x in raw.get(kind, ()) if isinstance(x, str)]
    if value not in items:
        items.append(value)
    raw[kind] = items
    if members is not None:
        expansion = dict(raw.get("playlist_videos") or {})
        expansion[value] = members
        raw["playlist_videos"] = expansion
        titles = dict(raw.get("playlist_meta") or {})
        titles[value] = {
            "count": len(members),
            "refreshed": _now(clock).isoformat(timespec="seconds"),
        }
        raw["playlist_meta"] = titles
    store.save_library(raw)
    return {"ok": True, "value": value, "videos": len(members) if members is not None else None}


def remove_collection(store: Store, kind: str, value: str, clock=None) -> dict:
    if kind not in ("playlists", "channels"):
        raise Refused(f"unknown collection {kind!r}")
    _, raw = store.raw()
    raw[kind] = [x for x in raw.get(kind, ()) if x != value]
    if kind == "playlists":
        for bucket in ("playlist_videos", "playlist_meta"):
            entries = dict(raw.get(bucket) or {})
            entries.pop(value, None)
            raw[bucket] = entries
    store.save_library(raw)
    return {"ok": True, "value": value}


def refresh_playlists(store: Store, clock=None) -> dict:
    """Re-resolve every allowlisted playlist.

    Only meaningful outside focus hours: a playlist that gained videos during the
    day must not silently widen the allowlist while the gate is down.
    """
    _require_open(store, clock)
    _, raw = store.raw()
    expansion = dict(raw.get("playlist_videos") or {})
    meta = dict(raw.get("playlist_meta") or {})
    results = {}
    for playlist_id in [x for x in raw.get("playlists", ()) if isinstance(x, str)]:
        try:
            members = youtube_api.fetch_playlist_videos(playlist_id)
        except youtube_api.LookupError_ as exc:
            results[playlist_id] = f"failed: {exc}"
            continue
        expansion[playlist_id] = members
        meta[playlist_id] = {
            "count": len(members),
            "refreshed": _now(clock).isoformat(timespec="seconds"),
        }
        results[playlist_id] = len(members)
    raw["playlist_videos"] = expansion
    raw["playlist_meta"] = meta
    store.save_library(raw)
    return {"ok": True, "playlists": results}


def library_of(store: Store) -> Library:
    return store.ruleset().library
