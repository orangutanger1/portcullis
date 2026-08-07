"""Resolving a playlist or channel into the video ids it contains.

Allowlisting a playlist by its ``list=`` query parameter looks like it works and
then quietly fails: autoplay, the up-next queue and in-page navigation all reach
the player API without carrying the playlist through. Expanding the playlist into
concrete video ids once, up front, makes every downstream check trivial.

No API key. The public pages carry everything needed, including the continuation
tokens for playlists longer than one page.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from typing import Iterator

LOG = logging.getLogger("portcullis")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_INITIAL_DATA = re.compile(r"ytInitialData\s*=\s*(\{.*?\})\s*;\s*</script>", re.S)
_API_KEY = re.compile(r'"INNERTUBE_API_KEY":"([\w-]+)"')
_CLIENT_VERSION = re.compile(r'"INNERTUBE_CLIENT_VERSION":"([\d.]+)"')
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")

#: A course playlist is a few hundred videos. This is a guard against pathology,
#: not a real limit.
MAX_VIDEOS = 5000
MAX_PAGES = 60
TIMEOUT = 20


class LookupError_(Exception):
    """Raised when a playlist cannot be read."""


def _get(url: str, data: bytes | None = None) -> str:
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": _UA,
            "Accept-Language": "en-US,en;q=0.9",
            **({"Content-Type": "application/json"} if data else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise LookupError_(f"could not reach YouTube: {exc}") from exc


def _walk(node) -> Iterator[tuple[str, object]]:
    """Yield every ``(key, value)`` pair in document order.

    Order is not cosmetic: the harvest is truncated to the playlist's declared
    length, so a reversed walk would keep the wrong end of a long playlist.
    """
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            children = []
            for key, value in current.items():
                yield key, value
                if isinstance(value, (dict, list)):
                    children.append(value)
            stack.extend(reversed(children))
        elif isinstance(current, list):
            stack.extend(
                item for item in reversed(current) if isinstance(item, (dict, list))
            )


def _first_token(node) -> str | None:
    for key, value in _walk(node):
        if key == "continuationCommand" and isinstance(value, dict):
            token = value.get("token")
            if isinstance(token, str):
                return token
    return None


def _harvest(document, into: list[str], seen: set[str]) -> str | None:
    """Collect playlist entries; return the continuation token, if any.

    Two renderers are in play: ``lockupViewModel`` is what YouTube serves today
    and ``playlistVideoRenderer`` is the older shape still returned in some
    locales. Continuation tokens are taken only from ``continuationItemRenderer``
    so that a "related playlists" shelf on the same page cannot smuggle
    unrelated videos into the allowlist.
    """
    token = None
    for key, value in _walk(document):
        if key == "lockupViewModel" and isinstance(value, dict):
            if value.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
                continue
            video_id = value.get("contentId")
        elif key == "playlistVideoRenderer" and isinstance(value, dict):
            video_id = value.get("videoId")
        elif key in ("continuationItemRenderer", "continuationItemViewModel") and isinstance(
            value, dict
        ):
            token = _first_token(value) or token
            continue
        else:
            continue
        if isinstance(video_id, str) and _VIDEO_ID.match(video_id) and video_id not in seen:
            seen.add(video_id)
            into.append(video_id)
    return token


def _declared_count(document) -> int | None:
    """How many videos the playlist says it has. Used as a hard ceiling."""
    for key, value in _walk(document):
        if key != "stats" or not isinstance(value, list):
            continue
        for stat in value:
            runs = stat.get("runs") if isinstance(stat, dict) else None
            if not runs or len(runs) < 2:
                continue
            if "video" not in str(runs[1].get("text", "")).lower():
                continue
            digits = str(runs[0].get("text", "")).replace(",", "").strip()
            if digits.isdigit():
                return int(digits)
    return None


def fetch_playlist_videos(playlist_id: str) -> list[str]:
    """Every video id in a playlist, in order. Raises ``LookupError_`` on failure."""
    html = _get(f"https://www.youtube.com/playlist?list={playlist_id}&hl=en")
    match = _INITIAL_DATA.search(html)
    if not match:
        raise LookupError_("YouTube did not return a readable playlist page")
    try:
        document = json.loads(match.group(1))
    except ValueError as exc:
        raise LookupError_(f"playlist page could not be parsed: {exc}") from exc

    videos: list[str] = []
    seen: set[str] = set()
    token = _harvest(document, videos, seen)
    if not videos:
        raise LookupError_("that playlist is empty, private, or does not exist")

    declared = _declared_count(document)
    ceiling = min(declared or MAX_VIDEOS, MAX_VIDEOS)

    key_match = _API_KEY.search(html)
    version_match = _CLIENT_VERSION.search(html)
    if not (key_match and version_match):
        return videos[:ceiling]

    context = {
        "context": {"client": {"clientName": "WEB", "clientVersion": version_match.group(1)}}
    }
    pages = 0
    while token and pages < MAX_PAGES and len(videos) < ceiling:
        pages += 1
        try:
            body = json.dumps({**context, "continuation": token}).encode("utf-8")
            page = json.loads(
                _get(
                    f"https://www.youtube.com/youtubei/v1/browse?key={key_match.group(1)}",
                    data=body,
                )
            )
        except (LookupError_, ValueError) as exc:
            LOG.warning("playlist %s truncated at %d videos: %s", playlist_id, len(videos), exc)
            break
        before = len(videos)
        next_token = _harvest(page, videos, seen)
        if len(videos) == before or next_token == token:
            break
        token = next_token
    return videos[:ceiling]
