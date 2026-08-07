"""mitmproxy addon: turns policy decisions into HTTP behaviour."""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from typing import Callable

from mitmproxy import http

from . import librarian
from .config import Store
from .pages import block_page, youtube_payload
from .rules import Decision, extract_video_id, normalize_host

_HEAD_OPEN = re.compile(rb"<head\b[^>]*>", re.IGNORECASE)

#: Markers that name the channel a watch page actually belongs to. A bare
#: "channelId" or "canonicalBaseUrl" scan is not usable here: a watch page also
#: names the channel of every recommended video, so one allowlisted channel in
#: the sidebar would unlock the whole site.
_OWNER_CHANNEL_ID = re.compile(rb'"externalChannelId":"(UC[A-Za-z0-9_-]{22})"')
_OWNER_PROFILE = re.compile(rb'"ownerProfileUrl":"[^"]*?/(@[A-Za-z0-9._-]{1,60})"')
_CHANNEL_ID = re.compile(rb'"channelId":"(UC[A-Za-z0-9_-]{22})"')

LOG = logging.getLogger("portcullis")

#: YouTube's <head> starts within the first kilobyte; the slack is for anything
#: else that ends up on the gray list later.
_HEAD_SCAN_LIMIT = 65_536

_JSON = {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"}
_HTML = {"content-type": "text/html; charset=utf-8", "cache-control": "no-store"}

#: Marks a flow whose verdict depends on the response body.
_VERIFY = "portcullis-verify-channel"
_INJECT = "portcullis-inject"
_WATCHED = "portcullis-watched-video"

#: How long a video stays playable after we allowed a navigation to it. Long
#: enough for autoplay and a paused tab, short enough to expire within a day.
_PASS_TTL = dt.timedelta(hours=6)


def _json_response(status: int, payload: dict) -> http.Response:
    return http.Response.make(status, json.dumps(payload).encode("utf-8"), dict(_JSON))


class Portcullis:
    """Applies the ruleset to every flow the PAC file sends our way."""

    def __init__(self, store: Store, clock: Callable[[], dt.datetime] | None = None) -> None:
        self.store = store
        self.clock = clock or dt.datetime.now
        self._payload_cache: tuple[object, bytes] | None = None
        self._passes: dict[str, dt.datetime] = {}

    # -- helpers ---------------------------------------------------------- #

    def _payload(self) -> bytes:
        policy = self.store.ruleset().youtube
        if self._payload_cache is None or self._payload_cache[0] != policy:
            self._payload_cache = (policy, youtube_payload(policy))
        return self._payload_cache[1]

    def _refuse(self, flow: http.HTTPFlow, decision: Decision) -> None:
        ruleset = self.store.ruleset()
        accept = flow.request.headers.get("accept", "")
        host = flow.request.pretty_host
        if flow.request.path.startswith("/youtubei/") or "application/json" in accept:
            flow.response = _json_response(
                403,
                {
                    "error": "portcullis",
                    "reason": decision.reason,
                    "open_at": ruleset.open_at(self.clock()),
                },
            )
            return
        if "text/html" not in accept:
            # A subresource, not a navigation: fail it quietly rather than
            # feeding a full HTML page to a parser expecting CSS or JSON.
            flow.response = http.Response.make(403, b"blocked by portcullis")
            return
        flow.response = http.Response.make(
            403,
            block_page(host, decision.reason, ruleset.open_at(self.clock())),
            dict(_HTML),
        )

    # -- internal endpoints ----------------------------------------------- #

    def _internal(self, flow: http.HTTPFlow) -> bool:
        path = flow.request.path.split("?", 1)[0]
        if not path.startswith("/__portcullis"):
            return False
        if path == "/__portcullis/state.json":
            flow.response = _json_response(200, librarian.state(self.store, self.clock))
            return True
        if path == "/__portcullis/library/add" and flow.request.method == "POST":
            try:
                body = json.loads(flow.request.get_text() or "{}")
            except ValueError:
                flow.response = _json_response(400, {"ok": False, "error": "bad JSON"})
                return True
            try:
                result = librarian.add_video(
                    self.store,
                    str(body.get("id", "")),
                    str(body.get("title", "")),
                    str(body.get("channel", "")),
                    self.clock,
                )
            except librarian.Refused as exc:
                flow.response = _json_response(403, {"ok": False, "error": str(exc)})
                return True
            flow.response = _json_response(200, result)
            return True
        flow.response = _json_response(404, {"ok": False, "error": "no such endpoint"})
        return True

    # -- the youtubei player gate ------------------------------------------ #

    def _grant_pass(self, video_id: str) -> None:
        """Remember a video we already allowed to be navigated to.

        The player API fires again on autoplay and on in-page navigation, long
        after the ``/watch`` request that was judged on its merits. Without this
        a channel-allowlisted video plays once and then dies mid-session.
        """
        if not video_id:
            return
        now = self.clock()
        self._passes[video_id] = now
        if len(self._passes) > 512:
            cutoff = now - _PASS_TTL
            self._passes = {k: v for k, v in self._passes.items() if v > cutoff}

    def _has_pass(self, video_id: str) -> bool:
        granted = self._passes.get(video_id)
        return granted is not None and self.clock() - granted <= _PASS_TTL

    def _player_gate(self, flow: http.HTTPFlow) -> bool:
        """Catches in-page navigation, which never issues a /watch request."""
        if not flow.request.path.startswith("/youtubei/v1/player"):
            return False
        ruleset = self.store.ruleset()
        if not ruleset.is_focus(self.clock()):
            return False
        try:
            body = json.loads(flow.request.get_text() or "{}")
        except ValueError:
            return False
        video_id = str(body.get("videoId") or "")
        if not video_id:
            return False
        playlist_id = str(body.get("playlistId") or "")
        now = self.clock()
        if (
            ruleset.library.allows_video(video_id, now)
            or (playlist_id and ruleset.library.allows_playlist(playlist_id, now))
            or self._has_pass(video_id)
        ):
            return False
        unlocks = ruleset.library.unlocks_at(video_id)
        if unlocks is not None and ruleset.library.knows_video(video_id):
            reason = f"Added recently. Unlocks {unlocks.strftime('%a %H:%M')}."
        else:
            opens = ruleset.open_at(now)
            reason = "Not in your library." + (f" Opens at {opens}." if opens else "")
        flow.response = _json_response(
            200,
            {
                "playabilityStatus": {
                    "status": "ERROR",
                    "reason": reason,
                    "errorScreen": {
                        "playerErrorMessageRenderer": {
                            "reason": {"simpleText": reason},
                            "subreason": {"simpleText": "Blocked by Portcullis."},
                        }
                    },
                },
                "videoDetails": {"videoId": video_id},
            },
        )
        return True

    # -- mitmproxy hooks ---------------------------------------------------- #

    def request(self, flow: http.HTTPFlow) -> None:
        if flow.response is not None:
            return
        host = normalize_host(flow.request.pretty_host)
        ruleset = self.store.ruleset()
        zone = ruleset.zone(host)

        if zone == "gray" and self._internal(flow):
            return
        if zone == "gray" and self._player_gate(flow):
            return

        path, _, query = flow.request.path.partition("?")
        decision = ruleset.decide_parts(host, path, query, self.clock())

        if decision.inject:
            flow.metadata[_INJECT] = True
            # Chrome offers br and zstd. Whatever we cannot decode we cannot
            # rewrite, and the surgery would silently do nothing.
            flow.request.headers["accept-encoding"] = "gzip, deflate"
        if decision.action == "allow":
            if path in ("/watch", "/watch/"):
                self._grant_pass(extract_video_id(host, path, query) or "")
            return
        if decision.verify_channel:
            # Let it fetch, then judge by the channel the page actually belongs to.
            flow.metadata[_VERIFY] = decision.reason
            flow.metadata[_WATCHED] = extract_video_id(host, path, query) or ""
            return
        self._refuse(flow, decision)

    def response(self, flow: http.HTTPFlow) -> None:
        response = flow.response
        if response is None:
            return

        if flow.metadata.get(_VERIFY):
            if not self._channel_allowed(response):
                self._refuse(flow, Decision("block", str(flow.metadata[_VERIFY])))
                return
            self._grant_pass(str(flow.metadata.get(_WATCHED) or ""))

        if not flow.metadata.get(_INJECT):
            return
        content_type = response.headers.get("content-type", "")
        if "text/html" not in content_type.lower():
            return
        try:
            body = response.content
        except ValueError:
            LOG.warning(
                "cannot decode %s (%s); surgery skipped",
                flow.request.pretty_url,
                response.headers.get("content-encoding", "?"),
            )
            return
        if not body or b"portcullis-style" in body:
            return
        match = _HEAD_OPEN.search(body, 0, _HEAD_SCAN_LIMIT)
        if not match:
            LOG.warning("no <head> found in %s; surgery skipped", flow.request.pretty_url)
            return
        response.content = body[: match.end()] + self._payload() + body[match.end() :]
        # We asked upstream for gzip so we could read the body; the client may
        # never have offered it. Hand back plain bytes rather than an encoding
        # nobody negotiated.
        response.decode()
        # Inline injection cannot survive YouTube's nonce-based CSP.
        for header in ("content-security-policy", "content-security-policy-report-only"):
            response.headers.pop(header, None)

    def _owner_channels(self, body: bytes) -> set[str]:
        """Identify the channel that *owns* this video.

        Scanning the whole page for channel references is wrong and dangerously
        permissive: a watch page names every recommended video's channel too, so
        a single allowlisted channel in the sidebar would unlock everything.
        Only these markers describe the owner.
        """
        found: set[str] = set()
        for match in _OWNER_CHANNEL_ID.finditer(body):
            found.add(match.group(1).decode())
        for match in _OWNER_PROFILE.finditer(body):
            found.add(match.group(1).decode())
        start = body.find(b'"videoDetails":{')
        if start != -1:
            window = body[start : start + 8192]
            for match in _CHANNEL_ID.finditer(window):
                found.add(match.group(1).decode())
        return found

    def _channel_allowed(self, response: http.Response) -> bool:
        library = self.store.ruleset().library
        if not library.channels:
            return False
        try:
            body = response.content or b""
        except ValueError:
            return False
        now = self.clock()
        return any(library.has_channel(token, now) for token in self._owner_channels(body))


def build(store: Store | None = None, clock=None) -> Portcullis:
    return Portcullis(store or Store(), clock)
