"""Pure policy engine: schedule, domain classification, YouTube URL rules.

This module performs no I/O and imports nothing from the rest of the package, so
the entire policy surface is testable without Windows, a browser, or a network.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Iterable, Literal
from urllib.parse import parse_qs, urlsplit

DAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_INDEX = {name: i for i, name in enumerate(DAYS)}

Action = Literal["allow", "block"]
Zone = Literal["allow", "blocked", "gray"]


class ConfigError(ValueError):
    """Raised when a rules document cannot be interpreted."""


# --------------------------------------------------------------------------- #
# Schedule
# --------------------------------------------------------------------------- #


def parse_hhmm(raw: str) -> int:
    """Parse ``"HH:MM"`` into minutes since midnight."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw.strip())
    if not match:
        raise ConfigError(f"expected a HH:MM time, got {raw!r}")
    hours, minutes = int(match.group(1)), int(match.group(2))
    if hours > 24 or minutes > 59 or (hours == 24 and minutes):
        raise ConfigError(f"time out of range: {raw!r}")
    return hours * 60 + minutes


def format_hhmm(minutes: int) -> str:
    minutes %= 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@dataclass(frozen=True)
class Window:
    """A recurring block of time.

    ``end <= start`` means the window wraps past midnight, in which case the
    listed days are the days on which the window *begins*.
    """

    days: frozenset[int]
    start: int
    end: int

    @classmethod
    def parse(cls, raw: dict) -> "Window":
        day_names = raw.get("days") or list(DAYS)
        days = set()
        for name in day_names:
            key = str(name).strip().lower()[:3]
            if key not in _DAY_INDEX:
                raise ConfigError(f"unknown day {name!r}")
            days.add(_DAY_INDEX[key])
        if not days:
            raise ConfigError("a schedule window needs at least one day")
        start = parse_hhmm(str(raw.get("start", "00:00")))
        end = parse_hhmm(str(raw.get("end", "24:00")))
        return cls(frozenset(days), start, end)

    @property
    def wraps(self) -> bool:
        return self.end <= self.start

    def contains(self, weekday: int, minute: int) -> bool:
        if not self.wraps:
            return weekday in self.days and self.start <= minute < self.end
        if weekday in self.days and minute >= self.start:
            return True
        return (weekday - 1) % 7 in self.days and minute < self.end

    def ends_after(self, weekday: int, minute: int) -> int:
        """Minutes from ``(weekday, minute)`` until this window closes."""
        delta = (self.end - minute) % 1440
        return delta or 1440


@dataclass(frozen=True)
class Schedule:
    windows: tuple[Window, ...]

    @classmethod
    def parse(cls, raw: Iterable[dict]) -> "Schedule":
        windows = tuple(Window.parse(item) for item in raw)
        if not windows:
            raise ConfigError("schedule needs at least one window")
        return cls(windows)

    def active_window(self, now: dt.datetime) -> Window | None:
        weekday, minute = now.weekday(), now.hour * 60 + now.minute
        for window in self.windows:
            if window.contains(weekday, minute):
                return window
        return None

    def is_focus(self, now: dt.datetime) -> bool:
        return self.active_window(now) is not None

    def open_at(self, now: dt.datetime) -> str | None:
        """Local ``HH:MM`` at which the current focus period ends, if any."""
        window = self.active_window(now)
        if window is None:
            return None
        weekday, minute = now.weekday(), now.hour * 60 + now.minute
        end = (now + dt.timedelta(minutes=window.ends_after(weekday, minute))).replace(
            second=0, microsecond=0
        )
        # Collapse back-to-back windows so the promised time is honest.
        for _ in range(len(self.windows)):
            nxt = self.active_window(end)
            if nxt is None:
                break
            end += dt.timedelta(minutes=nxt.ends_after(end.weekday(), end.hour * 60 + end.minute))
        return end.strftime("%H:%M")


# --------------------------------------------------------------------------- #
# Domains
# --------------------------------------------------------------------------- #


def normalize_host(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    if host.startswith("www."):
        # Kept as-is for matching; suffix matching below handles www anyway.
        pass
    if ":" in host and not host.startswith("["):
        host = host.split(":", 1)[0]
    return host


class DomainSet:
    """Matches a host against a set of domains, including their subdomains."""

    __slots__ = ("_domains",)

    def __init__(self, domains: Iterable[str] = ()) -> None:
        self._domains = frozenset(
            d for d in (normalize_host(x) for x in domains) if d
        )

    def __bool__(self) -> bool:
        return bool(self._domains)

    def __iter__(self):
        return iter(sorted(self._domains))

    def __len__(self) -> int:
        return len(self._domains)

    def match(self, host: str) -> str | None:
        """Return the matching rule domain, or ``None``."""
        host = normalize_host(host)
        if not host:
            return None
        if host in self._domains:
            return host
        # Walk label boundaries rather than scanning every rule.
        index = host.find(".")
        while index != -1:
            candidate = host[index + 1 :]
            if candidate in self._domains:
                return candidate
            index = host.find(".", index + 1)
        return None

    def __contains__(self, host: str) -> bool:
        return self.match(host) is not None



# --------------------------------------------------------------------------- #
# Programs
# --------------------------------------------------------------------------- #


#: Per-user variables, mapped to a pattern covering every profile on the machine.
#: The reaper runs as SYSTEM, where ``%LocalAppData%`` is the service profile under
#: ``C:\Windows``, so expanding these against the environment would silently match
#: nothing -- a rule naming a game in the user's AppData would never fire.
_USER_SCOPED = {
    "userprofile": r"\Users\*",
    "homepath": r"\Users\*",
    "localappdata": r"\Users\*\AppData\Local",
    "appdata": r"\Users\*\AppData\Roaming",
}


def _expand_one(name: str) -> str | None:
    scoped = _USER_SCOPED.get(name.lower())
    if scoped is not None:
        return os.environ.get("SystemDrive", "C:") + scoped
    return os.environ.get(name)


def _expand_vars(value: str) -> str:
    """Expand ``%NAME%``, leaving unknown names alone.

    ``os.path.expandvars`` only understands ``$NAME`` on POSIX, and rules are
    written for Windows but parsed (and tested) anywhere.
    """
    return re.sub(
        r"%([A-Za-z_][A-Za-z0-9_()\s]*)%",
        lambda m: _expand_one(m.group(1)) or m.group(0),
        value,
    )


def normalize_program(value: str) -> str:
    """Case-fold and slash-fold so Windows paths compare sanely everywhere."""
    return _expand_vars((value or "").strip()).replace("\\", "/").strip("/").lower()


def is_path_rule(value: str) -> bool:
    """Whether an entry addresses a location rather than an image name.

    Decided before the leading separator is stripped, so a top-level directory
    like ``\\XboxGames`` stays a path rule instead of collapsing into a file name
    that can never match.
    """
    expanded = _expand_vars((value or "").strip())
    return "/" in expanded or "\\" in expanded


class ProgramSet:
    """Matches an executable against the blocked-program rules.

    Two kinds of entry, told apart by whether they contain a separator:

    ``steam.exe``, ``*launcher.exe``
        matched, with globbing, against the file name alone. These are also the
        only entries that can be enforced pre-launch, since the platform's
        per-image hooks are keyed by file name.
    ``C:\\Program Files (x86)\\Steam\\steamapps\\common``
        matched anywhere in the whole path, so naming an install directory blocks
        every executable under it -- including games installed after the rule was
        written. A wildcard in the entry globs, still as a substring, which is
        what makes ``C:\\Users\\*\\AppData\\Local\\Roblox`` cover every profile.
    """

    __slots__ = ("_names", "_paths")

    def __init__(self, programs: Iterable[str] = ()) -> None:
        names: list[str] = []
        paths: list[str] = []
        for raw in programs:
            entry = normalize_program(raw)
            if not entry:
                continue
            (paths if is_path_rule(raw) else names).append(entry)
        self._names = tuple(sorted(set(names)))
        self._paths = tuple(sorted(set(paths)))

    def __bool__(self) -> bool:
        return bool(self._names or self._paths)

    def __iter__(self):
        return iter(self._names + self._paths)

    def __len__(self) -> int:
        return len(self._names) + len(self._paths)

    @property
    def names(self) -> tuple[str, ...]:
        """Bare file-name entries, in the form the launch hook needs."""
        return self._names

    def match(self, image: str) -> str | None:
        """Return the entry that blocks ``image`` (a path or a bare name)."""
        image = normalize_program(image)
        if not image:
            return None
        base = image.rsplit("/", 1)[-1]
        for entry in self._names:
            if base == entry or fnmatch(base, entry):
                return entry
        for entry in self._paths:
            hit = fnmatch(image, f"*{entry}*") if _has_glob(entry) else entry in image
            if hit:
                return entry
        return None

    def __contains__(self, image: str) -> bool:
        return self.match(image) is not None


def _has_glob(entry: str) -> bool:
    return any(ch in entry for ch in "*?[")

# --------------------------------------------------------------------------- #
# YouTube
# --------------------------------------------------------------------------- #

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PLAYLIST_ID = re.compile(r"^[A-Za-z0-9_-]{2,64}$")
_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")

#: Paths YouTube needs for the page to function at all. Blocking these breaks
#: playback of allowlisted videos, so they are permitted unconditionally.
_YT_INFRASTRUCTURE = (
    "/s/",
    "/yts/",
    "/youtubei/",
    "/api/stats/",
    "/api/timedtext",
    "/generate_204",
    "/error_204",
    "/ptracking",
    "/videoplayback",
    "/favicon.ico",
    "/manifest.json",
    "/sw.js",
    "/sw.js_data",
    "/opensearch",
    "/iframe_api",
    "/robots.txt",
    "/youtube_data",
)

#: Pure-feed surfaces. Removed whenever the gate is down, and hidden by CSS the
#: rest of the time.
_YT_FEED_PATHS = (
    "/",
    "/feed/explore",
    "/feed/trending",
    "/feed/storefront",
    "/feed/guide_builder",
    "/gaming",
    "/playables",
    "/podcasts",
    "/trending",
)

_YT_CHANNEL_PREFIXES = ("/channel/", "/c/", "/user/")


@dataclass(frozen=True)
class Library:
    """Content the user curated in advance.

    ``playlist_videos`` is the expansion of every allowlisted playlist into the
    video ids it contains. Matching on ids rather than on the ``list=`` query
    parameter is what makes a playlist survive autoplay and in-page navigation,
    neither of which reliably carries the playlist through to the player API.

    ``eligible_at`` holds the moment each entry becomes watchable. Curation
    happens in the evening, when judgement is at its worst, so an entry added
    tonight does not unlock until the delay has passed. An entry with no stamp
    is treated as mature: that covers everything added before this rule existed.
    """

    videos: frozenset[str] = frozenset()
    playlists: frozenset[str] = frozenset()
    channels: frozenset[str] = frozenset()
    playlist_videos: frozenset[str] = frozenset()
    eligible_at: dict[str, dt.datetime] = field(default_factory=dict)

    @classmethod
    def parse(cls, raw: dict | None) -> "Library":
        raw = raw or {}
        members = raw.get("playlist_videos") or {}
        expanded: set[str] = set()
        if isinstance(members, dict):
            for playlist_id, ids in members.items():
                if not _PLAYLIST_ID.match(str(playlist_id)):
                    continue
                expanded.update(
                    v for v in (str(x).strip() for x in ids or ()) if _VIDEO_ID.match(v)
                )
        eligible: dict[str, dt.datetime] = {}
        for key, when in (raw.get("eligible") or {}).items():
            try:
                eligible[str(key)] = dt.datetime.fromisoformat(str(when))
            except (TypeError, ValueError):
                continue
        return cls(
            videos=frozenset(
                v for v in (str(x).strip() for x in raw.get("videos", ())) if _VIDEO_ID.match(v)
            ),
            playlists=frozenset(
                p for p in (str(x).strip() for x in raw.get("playlists", ())) if _PLAYLIST_ID.match(p)
            ),
            channels=frozenset(
                c.lower() for c in (str(x).strip() for x in raw.get("channels", ())) if c
            ),
            playlist_videos=frozenset(expanded),
            eligible_at=eligible,
        )

    def to_dict(self) -> dict:
        return {
            "videos": sorted(self.videos),
            "playlists": sorted(self.playlists),
            "channels": sorted(self.channels),
        }

    # -- maturation ---------------------------------------------------- #

    def unlocks_at(self, key: str) -> dt.datetime | None:
        """When ``key`` becomes watchable, or ``None`` if it already is."""
        return self.eligible_at.get(key)

    def _mature(self, key: str, now: dt.datetime) -> bool:
        when = self.eligible_at.get(key)
        return when is None or now >= when

    def knows_video(self, video_id: str) -> bool:
        """In the library, whether or not it has matured yet."""
        return video_id in self.videos or video_id in self.playlist_videos

    def allows_video(self, video_id: str, now: dt.datetime) -> bool:
        return self.knows_video(video_id) and self._mature(video_id, now)

    def allows_playlist(self, playlist_id: str, now: dt.datetime) -> bool:
        return playlist_id in self.playlists and self._mature(playlist_id, now)

    def _channel_key(self, token: str) -> str | None:
        token = (token or "").strip().lower().lstrip("@")
        for channel in self.channels:
            if channel.lstrip("@") == token:
                return channel
        return None

    def knows_channel(self, token: str) -> bool:
        return self._channel_key(token) is not None

    def has_channel(self, token: str, now: dt.datetime) -> bool:
        key = self._channel_key(token)
        return key is not None and self._mature(key, now)


@dataclass(frozen=True)
class YouTubePolicy:
    kill_home_feed: bool = True
    kill_shorts: bool = True
    kill_recommendations: bool = True
    kill_comments: bool = False
    kill_extras: bool = True
    allow_search: bool = True
    allow_subscriptions: bool = False
    surgical_outside_focus: bool = True
    shorts_blocked_outside_focus: bool = True

    @classmethod
    def parse(cls, raw: dict | None) -> "YouTubePolicy":
        raw = raw or {}
        defaults = cls()
        kwargs = {}
        for name in cls.__dataclass_fields__:
            kwargs[name] = bool(raw.get(name, getattr(defaults, name)))
        return cls(**kwargs)


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str = ""
    inject: bool = False
    #: Set when the decision must be re-checked against the response body,
    #: e.g. verifying the channel that owns a video.
    verify_channel: bool = False


ALLOW = Decision("allow")


def extract_video_id(host: str, path: str, query: str) -> str | None:
    """Pull a video id out of any of YouTube's watch URL shapes."""
    host = normalize_host(host)
    if host.endswith("youtu.be"):
        candidate = path.strip("/").split("/")[0]
        return candidate if _VIDEO_ID.match(candidate) else None
    if path.startswith("/shorts/") or path.startswith("/live/") or path.startswith("/embed/"):
        candidate = path.split("/", 2)[2].split("/")[0] if path.count("/") >= 2 else ""
        return candidate if _VIDEO_ID.match(candidate) else None
    values = parse_qs(query).get("v") or []
    if values and _VIDEO_ID.match(values[0]):
        return values[0]
    return None


def extract_playlist_id(value: str) -> str | None:
    """Accept a playlist id, or any YouTube URL carrying ``list=``."""
    value = (value or "").strip()
    if not value:
        return None
    if "/" not in value and "?" not in value and "&" not in value:
        return value if _PLAYLIST_ID.match(value) else None
    parts = urlsplit(value if "://" in value else "https://" + value)
    candidates = parse_qs(parts.query).get("list") or []
    if candidates and _PLAYLIST_ID.match(candidates[0]):
        return candidates[0]
    return None


def extract_channel_token(value: str) -> str | None:
    """Accept a handle, a channel id, or any YouTube channel URL.

    Returns the bare token the library matches on (``Library._channel_key``):
    the handle without ``@``, or the ``/channel/``, ``/c/``, ``/user/`` segment.
    """
    value = (value or "").strip()
    if not value:
        return None
    if "/" not in value:
        return value.lstrip("@").lower() or None
    parts = urlsplit(value if "://" in value else "https://" + value)
    path = parts.path or "/"
    if path.startswith("/@"):
        return path[2:].split("/")[0].lower() or None
    for prefix in _YT_CHANNEL_PREFIXES:
        if path.startswith(prefix):
            return path[len(prefix):].split("/")[0].lower() or None
    return None


def _pending(library: Library, key: str, now: dt.datetime, what: str, inject: bool) -> Decision:
    """Refusal message for something in the library that has not matured."""
    when = library.unlocks_at(key)
    if when is None:
        return Decision("block", f"That {what} is not in your library.", inject=inject)
    delta = when - now
    hours = int(delta.total_seconds() // 3600)
    remaining = f"{hours}h" if hours else f"{int(delta.total_seconds() // 60)}m"
    return Decision(
        "block",
        f"You added that {what} recently. It unlocks in {remaining}, "
        f"at {when.strftime('%a %H:%M')}.",
        inject=inject,
    )


def youtube_decision(
    host: str,
    path: str,
    query: str,
    *,
    focus: bool,
    policy: YouTubePolicy,
    library: Library,
    now: dt.datetime,
) -> Decision:
    """Decide what to do with a request to a YouTube property."""
    path = path or "/"
    inject = focus or policy.surgical_outside_focus

    if path.startswith("/__portcullis"):
        return Decision("allow", "portcullis")

    if any(path.startswith(prefix) for prefix in _YT_INFRASTRUCTURE):
        return Decision("allow", "infrastructure")

    is_short = path.startswith("/shorts/")
    if is_short and policy.kill_shorts and (focus or policy.shorts_blocked_outside_focus):
        return Decision("block", "Shorts are switched off.")

    if not focus:
        return Decision("allow", "outside focus hours", inject=inject)

    # ---- focus hours ----
    if path in ("/watch", "/watch/") or is_short:
        video_id = extract_video_id(host, path, query)
        if video_id is None:
            return Decision("block", "That video link could not be read.", inject=inject)
        if library.allows_video(video_id, now):
            return Decision("allow", "in library", inject=inject)
        playlists = parse_qs(query).get("list") or []
        if playlists and library.allows_playlist(playlists[0], now):
            return Decision("allow", "in an allowed playlist", inject=inject)
        if library.knows_video(video_id):
            return _pending(library, video_id, now, "video", inject)
        return Decision(
            "block",
            "That video is not in your library.",
            inject=inject,
            verify_channel=bool(library.channels),
        )

    if normalize_host(host).endswith("youtu.be"):
        video_id = extract_video_id(host, path, query)
        if video_id and library.allows_video(video_id, now):
            return Decision("allow", "in library", inject=inject)
        if video_id and library.knows_video(video_id):
            return _pending(library, video_id, now, "video", inject)
        return Decision("block", "That video is not in your library.", inject=inject)

    if path in ("/playlist", "/playlist/"):
        playlists = parse_qs(query).get("list") or []
        requested = playlists[0] if playlists else ""
        if library.allows_playlist(requested, now):
            return Decision("allow", "in library", inject=inject)
        if requested in library.playlists:
            return _pending(library, requested, now, "playlist", inject)
        return Decision("block", "That playlist is not in your library.", inject=inject)

    if path in ("/results", "/results/"):
        if policy.allow_search:
            return Decision("allow", "search", inject=inject)
        return Decision("block", "Search is switched off during focus hours.", inject=inject)

    if path.rstrip("/") in ("/feed/subscriptions",):
        if policy.allow_subscriptions:
            return Decision("allow", "subscriptions", inject=inject)
        return Decision("block", "Your subscription feed is a feed too.", inject=inject)

    channel_token = None
    if path.startswith("/@"):
        channel_token = path[1:].split("/")[0]
    else:
        for prefix in _YT_CHANNEL_PREFIXES:
            if path.startswith(prefix):
                channel_token = path[len(prefix) :].split("/")[0]
                break
    if channel_token is not None:
        if library.has_channel(channel_token, now):
            return Decision("allow", "allowed channel", inject=inject)
        if library.knows_channel(channel_token):
            key = library._channel_key(channel_token) or channel_token
            return _pending(library, key, now, "channel", inject)
        return Decision("block", "That channel is not in your library.", inject=inject)

    if path.rstrip("/") in [p.rstrip("/") for p in _YT_FEED_PATHS] or path == "/":
        return Decision("block", "The YouTube home feed is closed.", inject=inject)

    if path.startswith("/feed/") or path.startswith("/playlist"):
        return Decision("block", "Feeds are closed during focus hours.", inject=inject)

    return Decision("block", "Only your library is open right now.", inject=inject)


# --------------------------------------------------------------------------- #
# Top-level ruleset
# --------------------------------------------------------------------------- #


@dataclass
class Ruleset:
    schedule: Schedule
    blocked: DomainSet
    gray: DomainSet
    youtube: YouTubePolicy
    programs: ProgramSet = field(default_factory=ProgramSet)
    library: Library = field(default_factory=Library)

    @classmethod
    def parse(cls, rules: dict, library: dict | None = None) -> "Ruleset":
        if not isinstance(rules, dict):
            raise ConfigError("rules document must be an object")
        return cls(
            schedule=Schedule.parse(rules.get("schedule", ())),
            blocked=DomainSet(rules.get("blocked_domains", ())),
            gray=DomainSet(rules.get("gray_domains", ())),
            youtube=YouTubePolicy.parse(rules.get("youtube")),
            programs=ProgramSet(rules.get("blocked_programs", ())),
            library=Library.parse(library if library is not None else rules.get("library")),
        )

    def zone(self, host: str) -> Zone:
        """Gray beats blocked: a domain we filter in detail is never coarse-blocked."""
        if self.gray.match(host):
            return "gray"
        if self.blocked.match(host):
            return "blocked"
        return "allow"

    def proxied_domains(self) -> list[str]:
        return sorted({*self.blocked, *self.gray})

    def is_focus(self, now: dt.datetime) -> bool:
        return self.schedule.is_focus(now)

    def open_at(self, now: dt.datetime) -> str | None:
        return self.schedule.open_at(now)

    def program_blocked(self, image: str, now: dt.datetime) -> str | None:
        """The rule that closes ``image`` right now, or ``None``.

        ``image`` is a full executable path where one is available and a bare
        file name otherwise; path rules simply cannot fire on the latter.
        """
        if not self.is_focus(now):
            return None
        return self.programs.match(image)

    def decide(self, url: str, now: dt.datetime) -> Decision:
        """Decide a full URL. The proxy uses the finer-grained entry points."""
        parts = urlsplit(url)
        return self.decide_parts(parts.hostname or "", parts.path or "/", parts.query, now)

    def decide_parts(self, host: str, path: str, query: str, now: dt.datetime) -> Decision:
        zone = self.zone(host)
        focus = self.is_focus(now)
        if zone == "gray":
            return youtube_decision(
                host, path, query, focus=focus, policy=self.youtube,
                library=self.library, now=now,
            )
        if zone == "blocked":
            if not focus:
                return Decision("allow", "outside focus hours")
            return Decision("block", "This site is closed during focus hours.")
        return ALLOW
