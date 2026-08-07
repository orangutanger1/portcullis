"""Loopback web service: serves the PAC file and the library UI."""

from __future__ import annotations

import datetime as dt
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import librarian
from .config import SERVER_PORT, Store
from .enforcer import Enforcer
from .rules import extract_video_id

_UI = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Portcullis \u2014 library</title>
<style>
 :root{color-scheme:dark}
 *{box-sizing:border-box}
 body{margin:0;background:#0d0f14;color:#e7e9ee;padding:2.5rem 1.5rem;
   font:15px/1.6 ui-sans-serif,-apple-system,"Segoe UI",system-ui,sans-serif}
 main{max-width:52rem;margin:0 auto}
 h1{font-size:1.35rem;margin:0 0 .25rem;letter-spacing:-.01em}
 .status{display:inline-flex;align-items:center;gap:.5rem;margin-bottom:2rem;
   padding:.4rem .8rem;border-radius:999px;border:1px solid #2b3140;font-size:.85rem}
 .dot{width:8px;height:8px;border-radius:50%}
 .shut .dot{background:#e0575b}.open .dot{background:#4ec98a}
 form{display:flex;gap:.5rem;margin-bottom:1.5rem}
 input{flex:1;min-width:0;background:#141821;border:1px solid #2b3140;color:#e7e9ee;
   border-radius:8px;padding:.6rem .8rem;font:inherit}
 input:disabled{opacity:.45}
 button{background:#e7e9ee;color:#0d0f14;border:0;border-radius:8px;padding:.6rem 1rem;
   font:600 inherit;cursor:pointer}
 button:disabled{opacity:.4;cursor:not-allowed}
 ul{list-style:none;padding:0;margin:0;display:grid;gap:.5rem}
 li{display:flex;gap:.85rem;align-items:center;background:#12151d;border:1px solid #1e2330;
   border-radius:10px;padding:.6rem .75rem}
 li img{width:96px;aspect-ratio:16/9;object-fit:cover;border-radius:6px;background:#222}
 .t{flex:1;min-width:0}
 .t b{display:block;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
 .t span{color:#8b93a6;font-size:.82rem}
 .rm{background:transparent;color:#8b93a6;border:1px solid #2b3140;padding:.35rem .7rem;
   font-size:.82rem;font-weight:500}
 .empty{color:#8b93a6}
 .note{margin-top:2.5rem;color:#565e70;font-size:.82rem;max-width:48ch}
 .err{color:#e0575b;font-size:.85rem;min-height:1.4em;margin:-1rem 0 1rem}
</style></head><body><main>
<h1>Library</h1>
<div class="status" id="status"><span class="dot"></span><span id="statustext">\u2026</span></div>
<form id="add"><input id="url" placeholder="Paste a YouTube link or video id" autocomplete="off">
<button id="go">Add</button></form>
<div class="err" id="err"></div>
<ul id="list"></ul>
<p class="note">Videos can only be added outside focus hours. During focus hours this
list is the only thing YouTube will play \u2014 that is the whole mechanism.
Removing entries is always allowed.</p>
</main><script>
var S={};
function load(){return fetch('/api/state').then(r=>r.json()).then(s=>{S=s;render();});}
function render(){
  var st=document.getElementById('status');
  st.className='status '+(S.focus?'shut':'open');
  document.getElementById('statustext').textContent =
    S.focus ? ('Gate is down \u2014 opens at '+(S.open_at||'?')) : 'Off hours \u2014 gate is up';
  document.getElementById('url').disabled=S.focus;
  document.getElementById('go').disabled=S.focus;
  var list=document.getElementById('list');
  list.innerHTML='';
  if(!S.videos.length){var p=document.createElement('li');p.className='empty';
    p.textContent='Nothing curated yet.';list.appendChild(p);return;}
  S.videos.forEach(function(v){
    var li=document.createElement('li');
    var img=new Image();img.src='https://i.ytimg.com/vi/'+v.id+'/mqdefault.jpg';img.loading='lazy';
    var t=document.createElement('div');t.className='t';
    var b=document.createElement('b');b.textContent=v.title||v.id;
    var s=document.createElement('span');s.textContent=v.channel||v.id;
    t.appendChild(b);t.appendChild(s);
    var rm=document.createElement('button');rm.className='rm';rm.textContent='Remove';
    rm.onclick=function(){post('/api/library/remove',{id:v.id}).then(load);};
    li.appendChild(img);li.appendChild(t);li.appendChild(rm);list.appendChild(li);
  });
}
function post(u,b){return fetch(u,{method:'POST',headers:{'content-type':'application/json'},
  body:JSON.stringify(b)}).then(r=>r.json());}
document.getElementById('add').onsubmit=function(e){
  e.preventDefault();
  var err=document.getElementById('err');err.textContent='';
  post('/api/library/add',{url:document.getElementById('url').value}).then(function(r){
    if(!r.ok){err.textContent=r.error||'Refused';return;}
    document.getElementById('url').value='';load();
  });
};
load();setInterval(load,30000);
</script></body></html>
"""


class _Handler(BaseHTTPRequestHandler):
    server_version = "Portcullis"
    store: Store
    enforcer: Enforcer
    clock = staticmethod(dt.datetime.now)

    def log_message(self, *args) -> None:  # noqa: D102 - silence stderr spam
        pass

    # -- plumbing --------------------------------------------------------- #

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("content-length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    # -- routes ------------------------------------------------------------ #

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/proxy.pac":
            script = self.enforcer.pac_for(self.store.ruleset())
            self._send(200, script.encode("utf-8"), "application/x-ns-proxy-autoconfig")
            return
        if path == "/api/state":
            self._json(200, librarian.state(self.store, self.clock))
            return
        if path in ("/", "/index.html"):
            self._send(200, _UI.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/ca.crt":
            try:
                self._send(200, self.store.paths.ca_pem.read_bytes(), "application/x-x509-ca-cert")
            except OSError:
                self._json(404, {"error": "certificate not generated yet"})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        body = self._body()
        try:
            if path == "/api/library/add":
                video_id = _video_id_from(body)
                if not video_id:
                    self._json(400, {"ok": False, "error": "No video id in that."})
                    return
                self._json(200, librarian.add_video(
                    self.store, video_id, str(body.get("title", "")),
                    str(body.get("channel", "")), self.clock))
                return
            if path == "/api/library/remove":
                self._json(200, librarian.remove_video(
                    self.store, str(body.get("id", "")), self.clock))
                return
            if path == "/api/collection/add":
                self._json(200, librarian.add_collection(
                    self.store, str(body.get("kind", "")), str(body.get("value", "")), self.clock))
                return
            if path == "/api/collection/remove":
                self._json(200, librarian.remove_collection(
                    self.store, str(body.get("kind", "")), str(body.get("value", "")), self.clock))
                return
        except librarian.Refused as exc:
            self._json(403, {"ok": False, "error": str(exc)})
            return
        self._json(404, {"ok": False, "error": "not found"})


def _video_id_from(body: dict) -> str | None:
    raw = str(body.get("id") or body.get("url") or "").strip()
    if not raw:
        return None
    if "/" not in raw and "?" not in raw:
        return raw
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    found = extract_video_id(parts.hostname or "", parts.path or "/", parts.query)
    if found:
        return found
    values = parse_qs(parts.query).get("v") or []
    return values[0] if values else None


def build(store: Store, enforcer: Enforcer, clock=None, port: int = SERVER_PORT) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (_Handler,), {
        "store": store,
        "enforcer": enforcer,
        "clock": staticmethod(clock or dt.datetime.now),
    })
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def serve_in_thread(store: Store, enforcer: Enforcer, clock=None, port: int = SERVER_PORT):
    server = build(store, enforcer, clock, port)
    thread = threading.Thread(target=server.serve_forever, name="portcullis-web", daemon=True)
    thread.start()
    return server, thread
