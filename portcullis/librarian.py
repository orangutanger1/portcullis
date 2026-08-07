"""Library mutations, and the one rule that makes an allowlist mean anything:
you cannot extend it while the gate is down.
"""

from __future__ import annotations

import datetime as dt
import re

from . import youtube_api
from .config import Store
from .rules import _PLAYLIST_ID, _VIDEO_ID, Library, extract_playlist_id


DEFAULT_LIBRARY_DELAY_HOURS = 24


class Refused(Exception):
    """A mutation the policy will not perform."""


def _now(clock) -> dt.datetime:
    return clock() if clock else dt.datetime.now()


def _unlock_info(library: Library, key: str, now: dt.datetime) -> dict:
    when = library.unlocks_at(key)
    if when is None or now >= when:
        return {"pending": False, "unlocks_at": "", "unlocks_in": 0}
    return {
        "pending": True,
        "unlocks_at": when.isoformat(timespec="minutes"),
        "unlocks_in": int((when - now).total_seconds()),
    }


def state(store: Store, clock=None) -> dict:
    now = _now(clock)
    ruleset = store.ruleset()
    library = ruleset.library
    _, raw = store.raw()
    meta = raw.get("meta") or {}
    playlist_meta = raw.get("playlist_meta") or {}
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
                **_unlock_info(library, video_id, now),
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
                "videos": playlist_meta.get(playlist_id, {}).get("count", 0),
                "refreshed": playlist_meta.get(playlist_id, {}).get("refreshed", ""),
                **_unlock_info(library, playlist_id, now),
            }
            for playlist_id in sorted(library.playlists)
        ],
        "channels": [
            {"id": channel, **_unlock_info(library, channel, now)}
            for channel in sorted(library.channels)
        ],
        "playlist_videos": len(library.playlist_videos),
        "delay_hours": library_delay(store).total_seconds() / 3600,
        "locked": focus,
    }


def _require_open(store: Store, clock) -> None:
    ruleset = store.ruleset()
    now = _now(clock)
    if ruleset.is_focus(now):
        opens = ruleset.open_at(now) or "later"
        raise Refused(f"The library is locked until {opens}.")


def library_delay(store: Store) -> dt.timedelta:
    """How long a new entry sits before it becomes watchable."""
    rules, _ = store.raw()
    try:
        hours = float(rules.get("library_delay_hours", DEFAULT_LIBRARY_DELAY_HOURS))
    except (TypeError, ValueError):
        hours = DEFAULT_LIBRARY_DELAY_HOURS
    return dt.timedelta(hours=max(0.0, hours))


def _stamp(raw: dict, keys, store: Store, clock) -> dict:
    """Give each new key an unlock time. Existing keys keep the one they have,
    so re-adding something cannot restart or shorten its wait."""
    eligible = dict(raw.get("eligible") or {})
    unlock = (_now(clock) + library_delay(store)).isoformat(timespec="seconds")
    for key in keys:
        eligible.setdefault(key, unlock)
    raw["eligible"] = eligible
    return raw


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
    _stamp(raw, [video_id], store, clock)
    store.save_library(raw)
    unlocks = raw["eligible"][video_id]
    return {"ok": True, "id": video_id, "unlocks_at": unlocks}


def remove_video(store: Store, video_id: str, clock=None) -> dict:
    """Removal is always permitted. Shrinking the allowlist is never a bypass."""
    _, raw = store.raw()
    raw["videos"] = [v for v in raw.get("videos", ()) if v != video_id]
    meta = dict(raw.get("meta") or {})
    meta.pop(video_id, None)
    raw["meta"] = meta
    eligible = dict(raw.get("eligible") or {})
    eligible.pop(video_id, None)
    raw["eligible"] = eligible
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
    _stamp(raw, [value, *(members or ())], store, clock)
    store.save_library(raw)
    return {
        "ok": True,
        "value": value,
        "videos": len(members) if members is not None else None,
        "unlocks_at": raw["eligible"][value],
    }


def remove_collection(store: Store, kind: str, value: str, clock=None) -> dict:
    if kind not in ("playlists", "channels"):
        raise Refused(f"unknown collection {kind!r}")
    _, raw = store.raw()
    raw[kind] = [x for x in raw.get(kind, ()) if x != value]
    eligible = dict(raw.get("eligible") or {})
    eligible.pop(value, None)
    if kind == "playlists":
        for member in (raw.get("playlist_videos") or {}).get(value, ()):
            # Only drop the stamp if no other playlist still holds this video.
            others = [
                pid for pid, ids in (raw.get("playlist_videos") or {}).items()
                if pid != value and member in (ids or ())
            ]
            if not others:
                eligible.pop(member, None)
        for bucket in ("playlist_videos", "playlist_meta"):
            entries = dict(raw.get(bucket) or {})
            entries.pop(value, None)
            raw[bucket] = entries
    raw["eligible"] = eligible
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
        # Newly discovered lectures start their own wait. Otherwise "refresh"
        # would be a way to add content that plays immediately.
        _stamp(raw, members, store, clock)
        results[playlist_id] = len(members)
    raw["playlist_videos"] = expansion
    raw["playlist_meta"] = meta
    store.save_library(raw)
    return {"ok": True, "playlists": results}


def library_of(store: Store) -> Library:
    return store.ruleset().library
