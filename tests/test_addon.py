import json

import pytest

from conftest import MATURED
from mitmproxy.test import taddons, tflow, tutils

from portcullis import librarian
from portcullis.addon import Portcullis

VIDEO = "dQw4w9WgXcQ"
OTHER = "aBcDeFgHiJk"

HTML = b"<!doctype html><html><head><title>x</title></head><body>hi</body></html>"


@pytest.fixture
def addon(store, clock):
    with taddons.context():
        yield Portcullis(store, clock)


@pytest.fixture
def curated(store, clock):
    clock.set("23:30")
    librarian.add_video(store, VIDEO, "Lecture", "3Blue1Brown", clock=clock)
    clock.advance(MATURED)
    return store


def flow(host="www.youtube.com", path="/", method="GET", accept="text/html", content=b""):
    request = tutils.treq(
        host=host, port=443, scheme=b"https", method=method.encode(), path=path.encode(),
        content=content,
    )
    f = tflow.tflow(req=request)
    f.request.headers["host"] = host
    if accept is not None:
        f.request.headers["accept"] = accept
    return f


def respond(f, body=HTML, content_type="text/html; charset=utf-8", headers=None):
    f.response = tutils.tresp(content=body)
    f.response.headers["content-type"] = content_type
    for name, value in (headers or {}).items():
        f.response.headers[name] = value
    return f


def page_owned_by(channel_id: str, handle: str) -> bytes:
    """A watch page carrying the markers YouTube uses to name the video's owner."""
    return (
        b"<html><head></head><body>"
        b'{"videoDetails":{"videoId":"x","channelId":"' + channel_id.encode() + b'"},'
        b'"microformat":{"externalChannelId":"' + channel_id.encode() + b'"},'
        b'"ownerProfileUrl":"http://www.youtube.com/' + handle.encode() + b'"}'
        b"</body></html>"
    )


class TestBlocking:
    def test_blocked_domain_gets_the_block_page_during_focus(self, addon, clock):
        clock.set("10:00")
        f = flow(host="www.reddit.com", path="/r/all")
        addon.request(f)
        assert f.response.status_code == 403
        assert b"The gate is down" in f.response.content
        assert b"23:00" in f.response.content

    def test_block_page_names_the_host(self, addon):
        f = flow(host="www.reddit.com")
        addon.request(f)
        assert b"www.reddit.com" in f.response.content

    def test_blocked_domain_passes_outside_focus(self, addon, clock):
        clock.set("23:30")
        f = flow(host="www.reddit.com")
        addon.request(f)
        assert f.response is None

    def test_subresources_are_failed_without_an_html_body(self, addon):
        f = flow(host="www.reddit.com", path="/static/a.css", accept="text/css")
        addon.request(f)
        assert f.response.status_code == 403
        assert b"<html" not in f.response.content

    def test_unlisted_domains_are_untouched(self, addon):
        f = flow(host="stackoverflow.com")
        addon.request(f)
        assert f.response is None


class TestYouTubeGate:
    def test_home_feed_is_refused(self, addon):
        f = flow(path="/")
        addon.request(f)
        assert f.response.status_code == 403

    def test_allowlisted_video_is_served(self, curated, clock):
        with taddons.context():
            addon = Portcullis(curated, clock)
            f = flow(path=f"/watch?v={VIDEO}")
            addon.request(f)
            assert f.response is None

    def test_unlisted_video_is_refused_immediately_when_no_channel_is_allowlisted(
        self, curated, clock
    ):
        with taddons.context():
            addon = Portcullis(curated, clock)
            f = flow(path=f"/watch?v={OTHER}")
            addon.request(f)
            assert f.response.status_code == 403

    def test_unlisted_video_is_refused_after_channel_verification_fails(self, store, clock):
        clock.set("23:30")
        librarian.add_collection(store, "channels", "@3blue1brown", clock=clock)
        clock.advance(MATURED)
        with taddons.context():
            addon = Portcullis(store, clock)
            f = flow(path=f"/watch?v={OTHER}")
            addon.request(f)
            assert f.response is None, "must fetch first to learn the channel"
            respond(f, page_owned_by("UC_x5XG1OV2P6uZZ5FSM9Ttw", "@someoneelse"))
            addon.response(f)
            assert f.response.status_code == 403

    def test_video_from_an_allowlisted_channel_survives_verification(self, store, clock):
        clock.set("23:30")
        librarian.add_collection(store, "channels", "UC_x5XG1OV2P6uZZ5FSM9Ttw", clock=clock)
        clock.advance(MATURED)
        with taddons.context():
            addon = Portcullis(store, clock)
            f = flow(path=f"/watch?v={OTHER}")
            addon.request(f)
            respond(f, page_owned_by("UC_x5XG1OV2P6uZZ5FSM9Ttw", "@google"))
            addon.response(f)
            assert f.response.status_code == 200

    def test_allowlisted_channel_in_the_sidebar_does_not_unlock_the_video(self, store, clock):
        """A watch page names every recommended video's channel. Only the owner counts."""
        clock.set("23:30")
        librarian.add_collection(store, "channels", "@3blue1brown", clock=clock)
        clock.advance(MATURED)
        with taddons.context():
            addon = Portcullis(store, clock)
            f = flow(path=f"/watch?v={OTHER}")
            addon.request(f)
            body = page_owned_by("UC_x5XG1OV2P6uZZ5FSM9Ttw", "@someoneelse").replace(
                b"</body>",
                b'{"canonicalBaseUrl":"/@3blue1brown"},'
                b'{"channelId":"UCYO_jab_esuFRV4b17AJtAw"}</body>',
            )
            respond(f, body)
            addon.response(f)
            assert f.response.status_code == 403

    def test_shorts_are_refused(self, addon):
        f = flow(path=f"/shorts/{VIDEO}")
        addon.request(f)
        assert f.response.status_code == 403


class TestPlayerApi:
    """In-page navigation never issues a /watch request, so the API is the real gate."""

    def _call(self, addon, video_id):
        f = flow(
            path="/youtubei/v1/player?prettyPrint=false",
            method="POST",
            accept="application/json",
            content=json.dumps({"videoId": video_id, "context": {}}).encode(),
        )
        addon.request(f)
        return f

    def test_unlisted_video_gets_a_player_error(self, curated, clock):
        with taddons.context():
            f = self._call(Portcullis(curated, clock), OTHER)
            payload = json.loads(f.response.content)
            assert payload["playabilityStatus"]["status"] == "ERROR"
            assert "23:00" in payload["playabilityStatus"]["reason"]

    def test_allowlisted_video_passes_through(self, curated, clock):
        with taddons.context():
            assert self._call(Portcullis(curated, clock), VIDEO).response is None

    def test_api_is_open_outside_focus(self, curated, clock):
        clock.set("23:30")
        with taddons.context():
            assert self._call(Portcullis(curated, clock), OTHER).response is None

    def test_malformed_body_does_not_crash_the_gate(self, addon):
        f = flow(path="/youtubei/v1/player", method="POST",
                 accept="application/json", content=b"not json")
        addon.request(f)
        assert f.response is None


class TestInjection:
    def test_payload_is_spliced_into_the_head(self, curated, clock):
        with taddons.context():
            addon = Portcullis(curated, clock)
            f = flow(path=f"/watch?v={VIDEO}")
            addon.request(f)
            respond(f)
            addon.response(f)
            body = f.response.content
            assert b"portcullis-style" in body
            assert body.index(b"portcullis-style") > body.index(b"<head>")
            assert body.endswith(b"</body></html>")

    def test_csp_is_dropped_so_the_inline_payload_runs(self, curated, clock):
        with taddons.context():
            addon = Portcullis(curated, clock)
            f = flow(path=f"/watch?v={VIDEO}")
            addon.request(f)
            respond(f, headers={"content-security-policy": "script-src 'nonce-abc'"})
            addon.response(f)
            assert "content-security-policy" not in f.response.headers

    def test_non_html_is_left_alone(self, curated, clock):
        with taddons.context():
            addon = Portcullis(curated, clock)
            f = flow(path="/s/player/base.js")
            addon.request(f)
            respond(f, b"var a=1;", content_type="application/javascript")
            addon.response(f)
            assert f.response.content == b"var a=1;"

    def test_injection_happens_outside_focus_too(self, addon, clock):
        clock.set("23:30")
        f = flow(path="/")
        addon.request(f)
        respond(f)
        addon.response(f)
        assert b"portcullis-style" in f.response.content

    def test_payload_is_not_applied_twice(self, addon, clock):
        clock.set("23:30")
        f = flow(path="/")
        addon.request(f)
        respond(f)
        addon.response(f)
        once = f.response.content
        addon.response(f)
        assert f.response.content == once

    def test_untouched_domains_are_never_injected(self, addon):
        f = flow(host="stackoverflow.com")
        addon.request(f)
        respond(f)
        addon.response(f)
        assert b"portcullis" not in f.response.content


class TestInternalEndpoints:
    def test_state_is_served_same_origin(self, curated, clock):
        with taddons.context():
            addon = Portcullis(curated, clock)
            f = flow(path="/__portcullis/state.json")
            addon.request(f)
            payload = json.loads(f.response.content)
            assert payload["focus"] is True
            assert payload["videos"][0]["id"] == VIDEO

    def test_add_succeeds_during_focus_but_does_not_unlock_it(self, store, clock):
        clock.set("10:00")
        with taddons.context():
            addon = Portcullis(store, clock)
            f = flow(path="/__portcullis/library/add", method="POST",
                     accept="application/json",
                     content=json.dumps({"id": OTHER, "title": "t"}).encode())
            addon.request(f)
            assert f.response.status_code == 200
            assert OTHER in store.ruleset().library.videos
            assert not store.ruleset().library.allows_video(OTHER, clock())

    def test_add_succeeds_outside_focus(self, store, clock):
        clock.set("23:30")
        with taddons.context():
            addon = Portcullis(store, clock)
            f = flow(path="/__portcullis/library/add", method="POST",
                     accept="application/json",
                     content=json.dumps({"id": OTHER, "title": "t"}).encode())
            addon.request(f)
            assert f.response.status_code == 200
            assert OTHER in store.ruleset().library.videos

    def test_unknown_endpoint_is_a_404(self, addon):
        f = flow(path="/__portcullis/nope")
        addon.request(f)
        assert f.response.status_code == 404


class TestLiveReload:
    def test_a_rules_edit_takes_effect_without_a_restart(self, store, clock, tmp_path):
        from portcullis.config import DEFAULT_RULES, write_json

        with taddons.context():
            addon = Portcullis(store, clock)
            f = flow(host="www.reddit.com")
            addon.request(f)
            assert f.response.status_code == 403

            write_json(store.paths.rules, dict(DEFAULT_RULES, blocked_domains=["tiktok.com"]))
            f2 = flow(host="www.reddit.com")
            addon.request(f2)
            assert f2.response is None
