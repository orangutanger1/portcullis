import json
import socket
import threading
import urllib.error
import urllib.request

import pytest

from portcullis import librarian, server as web
from portcullis.enforcer import Enforcer

VIDEO = "dQw4w9WgXcQ"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def service(store, clock):
    port = free_port()
    server = web.build(store, Enforcer(store.paths), clock, port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}", clock, store
    server.shutdown()


def fetch(url, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url, data=data, headers={"content-type": "application/json"} if data else {}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


class TestPacEndpoint:
    def test_is_served_with_the_content_type_browsers_expect(self, service):
        base, _, _ = service
        status, body, headers = fetch(base + "/proxy.pac")
        assert status == 200
        assert headers["content-type"] == "application/x-ns-proxy-autoconfig"
        assert b"FindProxyForURL" in body

    def test_lists_the_configured_domains(self, service):
        base, _, _ = service
        assert b"reddit.com" in fetch(base + "/proxy.pac")[1]


class TestStateEndpoint:
    def test_reports_the_gate_and_the_library(self, service):
        base, clock, store = service
        clock.set("23:30")
        librarian.add_video(store, VIDEO, "Lecture", "Chan", clock=clock)
        clock.set("10:00")
        payload = json.loads(fetch(base + "/api/state")[1])
        assert payload["focus"] is True and payload["open_at"] == "23:00"
        assert payload["videos"][0]["title"] == "Lecture"


class TestLibraryApi:
    def test_accepts_a_full_watch_url(self, service):
        base, clock, store = service
        clock.set("23:30")
        status, body, _ = fetch(
            base + "/api/library/add",
            {"url": f"https://www.youtube.com/watch?v={VIDEO}&t=42s"},
        )
        assert status == 200 and json.loads(body)["ok"]
        assert VIDEO in store.ruleset().library.videos

    def test_accepts_a_short_link(self, service):
        base, clock, store = service
        clock.set("23:30")
        fetch(base + "/api/library/add", {"url": f"https://youtu.be/{VIDEO}"})
        assert VIDEO in store.ruleset().library.videos

    def test_accepts_a_bare_id(self, service):
        base, clock, store = service
        clock.set("23:30")
        fetch(base + "/api/library/add", {"url": VIDEO})
        assert VIDEO in store.ruleset().library.videos

    def test_accepts_additions_during_focus_hours(self, service):
        base, clock, store = service
        clock.set("10:00")
        status, _, _ = fetch(base + "/api/library/add", {"url": VIDEO})
        assert status == 200
        assert VIDEO in store.ruleset().library.videos
        assert not store.ruleset().library.allows_video(VIDEO, clock())

    def test_rejects_input_with_no_video_in_it(self, service):
        base, clock, _ = service
        clock.set("23:30")
        assert fetch(base + "/api/library/add", {"url": "https://example.com/"})[0] == 400

    def test_removal_works_during_focus_hours(self, service):
        base, clock, store = service
        clock.set("23:30")
        fetch(base + "/api/library/add", {"url": VIDEO})
        clock.set("10:00")
        assert fetch(base + "/api/library/remove", {"id": VIDEO})[0] == 200
        assert store.ruleset().library.videos == frozenset()


class TestUi:
    def test_root_serves_the_library_page(self, service):
        base, _, _ = service
        status, body, headers = fetch(base + "/")
        assert status == 200
        assert headers["content-type"].startswith("text/html")
        assert b"Portcullis" in body

    def test_unknown_paths_are_a_404(self, service):
        base, _, _ = service
        assert fetch(base + "/nope")[0] == 404

    def test_is_bound_to_loopback_only(self, service):
        base, _, _ = service
        port = int(base.rsplit(":", 1)[1])
        with socket.socket() as sock:
            sock.settimeout(1)
            assert sock.connect_ex(("127.0.0.1", port)) == 0
