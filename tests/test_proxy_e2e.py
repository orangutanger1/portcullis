"""Wire-level tests: a real proxy on a real socket, spoken to as a browser would."""

from __future__ import annotations

import asyncio
import http.client
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import MATURED

from portcullis import librarian
from portcullis.config import DEFAULT_RULES, write_json
from portcullis.supervisor import run_proxy

VIDEO = "dQw4w9WgXcQ"
OTHER = "aBcDeFgHiJk"

UPSTREAM_HTML = (
    b"<!doctype html><html><head><title>Stub</title></head>"
    b"<body><div id=upstream>real page</div></body></html>"
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(UPSTREAM_HTML)))
        self.send_header("content-security-policy", "script-src 'none'")
        self.end_headers()
        self.wfile.write(UPSTREAM_HTML)


@pytest.fixture(scope="module")
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", free_port()), _Upstream)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


@pytest.fixture
def live(store, clock, upstream):
    """A running proxy. ``localhost`` stands in for YouTube so the gray-domain
    path can be exercised against a stub upstream."""
    write_json(
        store.paths.rules,
        dict(
            DEFAULT_RULES,
            gray_domains=["localhost"],
            blocked_domains=["blocked.invalid", "nowhere.invalid"],
        ),
    )
    clock.set("23:30")
    librarian.add_video(store, VIDEO, "Lecture", clock=clock)
    clock.advance(MATURED)

    port = free_port()
    holder: dict = {}
    done = threading.Event()

    def ready(master):
        holder["master"] = master

    def run():
        try:
            asyncio.run(run_proxy(store, store.paths, port, ready=ready, clock=clock))
        finally:
            done.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                break
        except OSError:
            time.sleep(0.05)
    else:
        pytest.fail("proxy never started listening")

    yield port, clock, upstream

    master = holder.get("master")
    if master is not None:
        master.event_loop.call_soon_threadsafe(master.shutdown)
    done.wait(10)


def get(proxy_port: int, url: str, accept: str = "text/html"):
    conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=20)
    try:
        conn.request("GET", url, headers={"Accept": accept, "Connection": "close"})
        response = conn.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        conn.close()


class TestBlockedDomains:
    def test_serve_the_block_page_over_the_wire(self, live):
        port, _, _ = live
        status, body, headers = get(port, "http://blocked.invalid/some/path")
        assert status == 403
        assert b"The gate is down" in body
        assert b"blocked.invalid" in body
        assert headers["content-type"].startswith("text/html")

    def test_are_refused_before_any_dns_lookup_happens(self, live):
        """`.invalid` can never resolve, so a fast 403 proves we never tried."""
        port, _, _ = live
        started = time.monotonic()
        status, _, _ = get(port, "http://nowhere.invalid/")
        assert status == 403
        assert time.monotonic() - started < 5

    def test_open_outside_focus_hours(self, live):
        port, clock, _ = live
        clock.set("23:30")
        status, body, _ = get(port, "http://nowhere.invalid/")
        assert status == 502, "the proxy must have tried to reach it"
        assert b"The gate is down" not in body


class TestGrayDomain:
    def test_allowlisted_video_reaches_upstream_and_is_injected(self, live):
        port, _, upstream_port = live
        status, body, headers = get(port, f"http://localhost:{upstream_port}/watch?v={VIDEO}")
        assert status == 200
        assert b"real page" in body
        assert b"portcullis-style" in body
        assert b"#portcullis-shelf" in body
        assert "content-security-policy" not in headers

    def test_unlisted_video_never_reaches_upstream(self, live):
        port, _, upstream_port = live
        status, body, _ = get(port, f"http://localhost:{upstream_port}/watch?v={OTHER}")
        assert status == 403
        assert b"real page" not in body
        assert b"not in your library" in body.lower()

    def test_home_feed_is_refused(self, live):
        port, _, upstream_port = live
        status, body, _ = get(port, f"http://localhost:{upstream_port}/")
        assert status == 403
        assert b"real page" not in body

    def test_search_passes_and_is_injected(self, live):
        port, _, upstream_port = live
        status, body, _ = get(port, f"http://localhost:{upstream_port}/results?search_query=x")
        assert status == 200
        assert b"portcullis-style" in body

    def test_shorts_are_refused(self, live):
        port, _, upstream_port = live
        status, _, _ = get(port, f"http://localhost:{upstream_port}/shorts/{VIDEO}")
        assert status == 403

    def test_internal_state_endpoint_is_same_origin(self, live):
        port, _, upstream_port = live
        import json

        status, body, _ = get(
            port, f"http://localhost:{upstream_port}/__portcullis/state.json",
            accept="application/json",
        )
        assert status == 200
        payload = json.loads(body)
        assert payload["focus"] is True
        assert [v["id"] for v in payload["videos"]] == [VIDEO]

    def test_schedule_change_takes_effect_without_restarting_the_proxy(self, live):
        port, clock, upstream_port = live
        assert get(port, f"http://localhost:{upstream_port}/")[0] == 403
        clock.set("23:30")
        status, body, _ = get(port, f"http://localhost:{upstream_port}/")
        assert status == 200
        assert b"real page" in body
        assert b"portcullis-style" in body, "surgery still applies off hours"
