"""Loopback web service: serves the PAC file and the library UI."""

from __future__ import annotations

import datetime as dt
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import decommission, librarian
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
 body{margin:0;background:#0d0f14;color:#e7e9ee;padding:2.5rem 1.5rem 6rem;
   font:15px/1.6 ui-sans-serif,-apple-system,"Segoe UI",system-ui,sans-serif}
 main{max-width:54rem;margin:0 auto}
 h1{font-size:1.35rem;margin:0 0 .25rem;letter-spacing:-.01em}
 h2{font-size:.8rem;text-transform:uppercase;letter-spacing:.08em;color:#8b93a6;
   margin:2.5rem 0 .9rem;font-weight:600}
 .status{display:inline-flex;align-items:center;gap:.5rem;margin-bottom:.5rem;
   padding:.4rem .8rem;border-radius:999px;border:1px solid #2b3140;font-size:.85rem}
 .dot{width:8px;height:8px;border-radius:50%}
 .shut .dot{background:#e0575b}.open .dot{background:#4ec98a}
 form{display:flex;gap:.5rem;margin-bottom:.5rem}
 input{flex:1;min-width:0;background:#141821;border:1px solid #2b3140;color:#e7e9ee;
   border-radius:8px;padding:.6rem .8rem;font:inherit}
 input:disabled{opacity:.45}
 button{background:#e7e9ee;color:#0d0f14;border:0;border-radius:8px;padding:.6rem 1rem;
   font:600 inherit;cursor:pointer;white-space:nowrap}
 button:disabled{opacity:.4;cursor:not-allowed}
 button.ghost{background:transparent;color:#8b93a6;border:1px solid #2b3140;font-weight:500}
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
 li.pending{opacity:.6;border-style:dashed}
 .wait{color:#f0b849;font-style:normal;font-weight:500}
 .note{margin-top:.6rem;color:#565e70;font-size:.82rem;max-width:56ch}
 .err{color:#e0575b;font-size:.85rem;min-height:1.4em}
 .exit{margin-top:3.5rem;border-top:1px solid #1e2330;padding-top:1.5rem;
   color:#565e70;font-size:.85rem}
 .exit b{color:#a4abbb;font-weight:600}
</style></head><body><main>
<h1>Library</h1>
<div class="status" id="status"><span class="dot"></span><span id="statustext">\u2026</span></div>
<p class="note" id="lockednote"></p>

<h2>Videos</h2>
<form id="addvideo"><input id="video" placeholder="Paste a YouTube link or video id" autocomplete="off">
<button class="add">Add</button></form>
<div class="err" id="everr"></div>
<ul id="videos"></ul>

<h2>Playlists</h2>
<form id="addplaylist"><input id="playlist" placeholder="Paste a playlist link or id" autocomplete="off">
<button class="add">Add</button><button type="button" class="ghost" id="refresh">Refresh all</button></form>
<div class="err" id="plerr"></div>
<ul id="playlists"></ul>
<p class="note">Adding a playlist resolves it to the individual videos it contains,
so autoplay and the up-next queue keep working inside it. Re-run
<em>Refresh all</em> after a course adds new lectures.</p>

<h2>Channels</h2>
<form id="addchannel"><input id="channel" placeholder="@handle or UC\u2026 channel id" autocomplete="off">
<button class="add">Add</button></form>
<div class="err" id="cherr"></div>
<ul id="channels"></ul>
<p class="note">A channel allowlist opens everything that channel has ever posted,
including whatever it posts tomorrow. Prefer playlists where you can.</p>

<div class="exit" id="exit"></div>
</main><script>
var S={};
function j(u,b){return fetch(u,{method:b?'POST':'GET',
  headers:b?{'content-type':'application/json'}:{},
  body:b?JSON.stringify(b):undefined}).then(function(r){return r.json();});}
function el(t,c,x){var n=document.createElement(t);if(c)n.className=c;
  if(x!=null)n.textContent=x;return n;}
function load(){return j('/api/state').then(function(s){S=s;render();});}

function ago(seconds){
  var h=Math.floor(seconds/3600), m=Math.floor((seconds%3600)/60);
  return h?(h+'h '+m+'m'):(m+'m');
}
function row(thumb,title,sub,item,onRemove){
  var li=el('li');
  if(item&&item.pending) li.className='pending';
  if(thumb){var i=new Image();i.src=thumb;i.loading='lazy';li.appendChild(i);}
  var t=el('div','t');t.appendChild(el('b',null,title));
  var s=el('span',null,sub);
  if(item&&item.pending){
    s.appendChild(document.createTextNode(' \u00b7 '));
    var w=el('em','wait','unlocks in '+ago(item.unlocks_in));
    s.appendChild(w);
  }
  t.appendChild(s);li.appendChild(t);
  var b=el('button','rm','Remove');b.onclick=onRemove;li.appendChild(b);
  return li;
}
function fill(node,items){node.innerHTML='';
  if(!items.length){node.appendChild(el('li','empty','Nothing here yet.'));return;}
  items.forEach(function(x){node.appendChild(x);});}

function render(){
  var st=document.getElementById('status');
  st.className='status '+(S.focus?'shut':'open');
  document.getElementById('statustext').textContent =
    S.focus ? ('Gate is down \u2014 opens at '+(S.open_at||'?')) : 'Off hours \u2014 gate is up';
  document.getElementById('lockednote').textContent = S.focus
    ? 'The library is locked while the gate is down. You can still remove things.'
    : 'The gate is up. Curate now \u2014 anything you add waits '+(S.delay_hours||24)
      +'h before it will play.';
  ['video','playlist','channel'].forEach(function(k){
    document.getElementById(k).disabled=S.focus;});
  [].forEach.call(document.querySelectorAll('button.add'),function(b){b.disabled=S.focus;});
  document.getElementById('refresh').disabled=S.focus;

  fill(document.getElementById('videos'), S.videos.map(function(v){
    return row('https://i.ytimg.com/vi/'+v.id+'/mqdefault.jpg', v.title||v.id,
      v.channel||v.id, v,
      function(){j('/api/library/remove',{id:v.id}).then(load);});
  }));
  fill(document.getElementById('playlists'), S.playlists.map(function(p){
    return row(null, p.id, p.videos+' videos'+(p.refreshed?' \u00b7 resolved '+p.refreshed.slice(0,10):''),
      p, function(){j('/api/collection/remove',{kind:'playlists',value:p.id}).then(load);});
  }));
  fill(document.getElementById('channels'), S.channels.map(function(c){
    return row(null, '@'+c.id, 'entire channel', c,
      function(){j('/api/collection/remove',{kind:'channels',value:c.id}).then(load);});
  }));
  renderExit();
}

function renderExit(){
  var e=document.getElementById('exit'); e.innerHTML='';
  var x=S.exit||{};
  if(x.pending){
    var h=Math.floor((x.remaining_seconds||0)/3600),
        m=Math.floor(((x.remaining_seconds||0)%3600)/60);
    e.appendChild(el('p',null,''));
    e.lastChild.appendChild(el('b',null,x.matured?'Decommission has matured.'
      :'Decommission pending \u2014 '+h+'h '+m+'m remaining.'));
    e.appendChild(el('p',null,x.matured
      ? 'Portcullis is removing itself.'
      : 'Portcullis keeps working until '+x.matures_at.replace('T',' ')+'.'));
    var c=el('button','ghost','Cancel removal');
    c.onclick=function(){j('/api/decommission/cancel',{}).then(load);};
    e.appendChild(c);
  } else {
    e.appendChild(el('p',null,'Want it gone? There is no instant uninstall. Filing a '
      +'removal request starts a '+(x.delay_hours||48)+'-hour timer, after which Portcullis '
      +'removes itself. You can cancel at any point during the wait.'));
    var b=el('button','ghost','Request removal');
    b.onclick=function(){ if(confirm('Start the removal timer?'))
      j('/api/decommission',{reason:''}).then(load); };
    e.appendChild(b);
  }
}

function wire(formId,inputId,errId,send){
  document.getElementById(formId).onsubmit=function(ev){
    ev.preventDefault();
    var err=document.getElementById(errId); err.textContent='Working\\u2026';
    var input=document.getElementById(inputId);
    send(input.value).then(function(r){
      if(!r.ok){err.textContent=r.error||'Refused';return;}
      err.textContent=''; input.value=''; load();
    }).catch(function(){err.textContent='Failed';});
  };
}
wire('addvideo','video','everr',function(v){return j('/api/library/add',{url:v});});
wire('addplaylist','playlist','plerr',function(v){
  return j('/api/collection/add',{kind:'playlists',value:v});});
wire('addchannel','channel','cherr',function(v){
  return j('/api/collection/add',{kind:'channels',value:v});});
document.getElementById('refresh').onclick=function(){
  var err=document.getElementById('plerr'); err.textContent='Refreshing\\u2026';
  j('/api/collection/refresh',{}).then(function(r){
    err.textContent=r.ok?'':(r.error||'Refused');load();});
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
            state = librarian.state(self.store, self.clock)
            state["exit"] = decommission.status(self.store, self.clock)
            self._json(200, state)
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
            if path == "/api/collection/refresh":
                self._json(200, librarian.refresh_playlists(self.store, self.clock))
                return
            if path == "/api/decommission":
                self._json(200, decommission.request(
                    self.store, str(body.get("reason", "")), self.clock))
                return
            if path == "/api/decommission/cancel":
                self._json(200, decommission.cancel(self.store))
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
