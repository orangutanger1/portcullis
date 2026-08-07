"""HTML served on block, and the CSS/JS injected into YouTube."""

from __future__ import annotations

import html
import json

from .rules import YouTubePolicy

_BLOCK_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Closed \u2014 Portcullis</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: #0d0f14; color: #e7e9ee; padding: 2rem;
    font: 16px/1.6 ui-sans-serif, -apple-system, "Segoe UI", system-ui, sans-serif;
  }}
  main {{ max-width: 34rem; }}
  .gate {{ display: flex; gap: 2px; margin-bottom: 2.25rem; }}
  .gate i {{ display: block; width: 7px; height: 46px; border-radius: 0 0 3px 3px;
             background: linear-gradient(#3b4252, #222630); }}
  h1 {{ font-size: 1.5rem; font-weight: 600; letter-spacing: -0.01em; margin: 0 0 .6rem; }}
  p {{ margin: 0 0 1rem; color: #a4abbb; }}
  .host {{ color: #e7e9ee; font-weight: 600; }}
  .until {{ display: inline-block; margin-top: .5rem; padding: .45rem .8rem;
            border: 1px solid #2b3140; border-radius: 999px; font-variant-numeric: tabular-nums;
            font-size: .9rem; color: #cfd5e3; }}
  footer {{ margin-top: 2.5rem; font-size: .8rem; color: #565e70; }}
  code {{ color: #7d879c; }}
</style></head>
<body><main>
  <div class="gate">{bars}</div>
  <h1>{headline}</h1>
  <p><span class="host">{host}</span> {reason}</p>
  {until}
  <footer>Portcullis is enforcing this below the browser, so profiles, incognito
  windows and other browsers are covered too. There is no unlock button
  &mdash; that is the point.<br>Rules live in <code>rules.json</code>.</footer>
</main></body></html>
"""


def block_page(host: str, reason: str, open_at: str | None) -> bytes:
    until = (
        f'<div class="until">Opens again at {html.escape(open_at)}</div>'
        if open_at
        else ""
    )
    body = _BLOCK_PAGE.format(
        bars="<i></i>" * 18,
        headline="The gate is down.",
        host=html.escape(host),
        reason=html.escape(reason),
        until=until,
    )
    return body.encode("utf-8")


# --------------------------------------------------------------------------- #
# YouTube surgery
# --------------------------------------------------------------------------- #

_CSS_HOME_FEED = """
ytd-browse[page-subtype="home"] #contents.ytd-rich-grid-renderer,
ytd-browse[page-subtype="home"] ytd-rich-grid-renderer > #header,
ytd-browse[page-subtype="home"] tp-yt-app-toolbar,
ytd-browse[page-subtype="home"] #chips-wrapper,
ytd-browse[page-subtype="home"] ytd-feed-filter-chip-bar-renderer { display: none !important; }
"""

_CSS_SHORTS = """
ytd-guide-entry-renderer:has(a[title="Shorts"]),
ytd-mini-guide-entry-renderer[aria-label="Shorts"],
ytd-rich-shelf-renderer[is-shorts],
ytd-reel-shelf-renderer,
ytm-shorts-lockup-view-model,
grid-shelf-view-model,
ytd-rich-item-renderer:has(ytm-shorts-lockup-view-model),
ytd-rich-section-renderer:has(ytd-rich-shelf-renderer[is-shorts]),
ytd-video-renderer:has(a[href^="/shorts"]),
ytd-compact-video-renderer:has(a[href^="/shorts"]),
a.ytd-thumbnail[href^="/shorts"],
ytd-search-pyv-renderer,
ytd-reel-video-renderer { display: none !important; }
"""

_CSS_RECOMMENDATIONS = """
#secondary.ytd-watch-flexy,
#related,
ytd-compact-video-renderer,
ytd-watch-next-secondary-results-renderer,
.ytp-endscreen-content,
.ytp-ce-element,
.html5-endscreen,
.ytp-pause-overlay,
.ytp-suggestion-set,
ytd-merch-shelf-renderer { display: none !important; }
#primary.ytd-watch-flexy { max-width: none !important; }
"""

_CSS_COMMENTS = """
#comments, ytd-comments { display: none !important; }
"""

_CSS_EXTRAS = """
ytd-guide-entry-renderer:has(a[title="Trending"]),
ytd-guide-entry-renderer:has(a[title="Explore"]),
ytd-guide-entry-renderer:has(a[title="Playables"]),
ytd-guide-entry-renderer:has(a[title="Gaming"]),
ytd-guide-entry-renderer:has(a[title="Shopping"]),
ytd-notification-topbar-button-renderer,
ytd-brand-video-shelf-renderer,
ytd-brand-video-singleton-renderer,
ytd-statement-banner-renderer,
#chat.ytd-watch-flexy,
ytd-live-chat-frame,
ytd-donation-shelf-renderer { display: none !important; }
"""

_CSS_BASE = """
#portcullis-shelf { display: none; }
ytd-browse[page-subtype="home"] #portcullis-shelf,
ytd-browse[page-subtype="subscriptions"] #portcullis-shelf { display: block; }
#portcullis-shelf { padding: 24px 0 48px; max-width: 1400px; margin: 0 auto; }
#portcullis-shelf .pc-head { display: flex; align-items: baseline; gap: 12px;
  padding: 0 16px 18px; }
#portcullis-shelf h2 { font: 600 20px/1.3 Roboto, system-ui, sans-serif; margin: 0;
  color: var(--yt-spec-text-primary, #f1f1f1); }
#portcullis-shelf .pc-sub { font: 400 13px/1.3 Roboto, system-ui, sans-serif;
  color: var(--yt-spec-text-secondary, #aaa); }
#portcullis-shelf .pc-grid { display: grid; gap: 20px 16px; padding: 0 16px;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); }
#portcullis-shelf a.pc-card { text-decoration: none; display: block; }
#portcullis-shelf .pc-thumb { aspect-ratio: 16/9; width: 100%; border-radius: 12px;
  object-fit: cover; background: #222; display: block; }
#portcullis-shelf .pc-title { font: 500 14px/1.4 Roboto, system-ui, sans-serif;
  margin-top: 10px; color: var(--yt-spec-text-primary, #f1f1f1);
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
#portcullis-shelf .pc-meta { font: 400 12px/1.4 Roboto, system-ui, sans-serif;
  color: var(--yt-spec-text-secondary, #aaa); margin-top: 4px; }
#portcullis-shelf a.pc-pending { opacity: .45; }
#portcullis-shelf a.pc-pending .pc-meta { color: #f0b849; }
#portcullis-shelf .pc-empty { padding: 0 16px; color: var(--yt-spec-text-secondary, #aaa);
  font: 400 14px/1.6 Roboto, system-ui, sans-serif; max-width: 46ch; }
#portcullis-add { font: 500 14px/1 Roboto, system-ui, sans-serif; cursor: pointer;
  border: 1px solid var(--yt-spec-10-percent-layer, #3f3f3f); background: transparent;
  color: var(--yt-spec-text-primary, #f1f1f1); border-radius: 18px; padding: 0 16px;
  height: 36px; margin-left: 8px; white-space: nowrap; }
#portcullis-add[disabled] { opacity: .5; cursor: not-allowed; }
#portcullis-add.pc-in { background: var(--yt-spec-10-percent-layer, #3f3f3f); }
"""


def youtube_css(policy: YouTubePolicy) -> str:
    parts = [_CSS_BASE]
    if policy.kill_home_feed:
        parts.append(_CSS_HOME_FEED)
    if policy.kill_shorts:
        parts.append(_CSS_SHORTS)
    if policy.kill_recommendations:
        parts.append(_CSS_RECOMMENDATIONS)
    if policy.kill_comments:
        parts.append(_CSS_COMMENTS)
    if policy.kill_extras:
        parts.append(_CSS_EXTRAS)
    return "".join(parts)


_JS = r"""
(function () {
  if (window.__portcullis) return;
  window.__portcullis = true;

  var state = { focus: false, open_at: null, videos: [] };

  function refresh() {
    return fetch('/__portcullis/state.json', { credentials: 'omit', cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (s) { state = s; return s; })
      .catch(function () { return state; });
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function buildShelf() {
    var shelf = el('div');
    shelf.id = 'portcullis-shelf';
    var head = el('div', 'pc-head');
    head.appendChild(el('h2', null, 'Your library'));
    head.appendChild(el('span', 'pc-sub',
      state.focus
        ? (state.open_at ? 'Focus hours \u2014 everything else opens at ' + state.open_at : 'Focus hours')
        : 'Off hours \u2014 all of YouTube is open, but the feed stays gone'));
    shelf.appendChild(head);

    if (!state.videos.length) {
      shelf.appendChild(el('p', 'pc-empty',
        'Nothing here yet. Outside focus hours, open any video and press '
        + '"Add to library" next to the title. Those are the videos that will '
        + 'play while the gate is down.'));
      return shelf;
    }
    var grid = el('div', 'pc-grid');
    state.videos.forEach(function (v) {
      var a = el('a', 'pc-card');
      a.href = '/watch?v=' + v.id;
      if (v.pending) a.className += ' pc-pending';
      var img = el('img', 'pc-thumb');
      img.loading = 'lazy';
      img.src = 'https://i.ytimg.com/vi/' + v.id + '/mqdefault.jpg';
      a.appendChild(img);
      a.appendChild(el('div', 'pc-title', v.title || v.id));
      a.appendChild(el('div', 'pc-meta', v.pending
        ? 'Unlocks in ' + Math.max(1, Math.round(v.unlocks_in / 3600)) + 'h'
        : (v.channel || '')));
      grid.appendChild(a);
    });
    shelf.appendChild(grid);
    return shelf;
  }

  function mountShelf() {
    var browse = document.querySelector('ytd-browse[page-subtype="home"]');
    if (!browse) return;
    var existing = document.getElementById('portcullis-shelf');
    var shelf = buildShelf();
    if (existing) { existing.replaceWith(shelf); return; }
    var anchor = browse.querySelector('ytd-rich-grid-renderer') || browse;
    anchor.parentNode.insertBefore(shelf, anchor);
  }

  function videoId() {
    var m = /[?&]v=([A-Za-z0-9_-]{11})/.exec(location.search);
    return m ? m[1] : null;
  }

  function currentTitle() {
    var h = document.querySelector('#title h1, h1.ytd-watch-metadata');
    return (h && h.textContent.trim()) || document.title.replace(/ - YouTube$/, '');
  }

  function currentChannel() {
    var c = document.querySelector('#owner #channel-name a, ytd-channel-name a');
    return (c && c.textContent.trim()) || '';
  }

  function mountAddButton() {
    var id = videoId();
    if (!id) return;
    var host = document.querySelector('#owner.ytd-watch-metadata, #top-level-buttons-computed');
    if (!host) return;
    var btn = document.getElementById('portcullis-add');
    if (!btn) {
      btn = el('button');
      btn.id = 'portcullis-add';
      btn.type = 'button';
      btn.addEventListener('click', function () { add(btn); });
      host.appendChild(btn);
    }
    var saved = state.videos.some(function (v) { return v.id === id; });
    btn.classList.toggle('pc-in', saved);
    if (saved) {
      btn.textContent = 'In library';
      btn.disabled = true;
    } else if (state.focus) {
      btn.textContent = 'Library locked until ' + (state.open_at || 'off hours');
      btn.disabled = true;
    } else {
      btn.textContent = '+ Add to library';
      btn.disabled = false;
    }
  }

  function add(btn) {
    var id = videoId();
    if (!id) return;
    btn.disabled = true;
    btn.textContent = 'Adding\u2026';
    fetch('/__portcullis/library/add', {
      method: 'POST',
      credentials: 'omit',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ id: id, title: currentTitle(), channel: currentChannel() })
    }).then(function (r) { return r.json(); })
      .then(function (res) {
        if (res.ok) { return refresh().then(mountAddButton); }
        btn.textContent = res.error || 'Refused';
      })
      .catch(function () { btn.textContent = 'Failed'; });
  }

  function killShortLinks() {
    document.querySelectorAll('a[href^="/shorts/"]').forEach(function (a) {
      a.setAttribute('href', '/watch?v=' + a.getAttribute('href').split('/')[2]);
    });
  }

  var pending = null;
  function tick() {
    if (pending) return;
    pending = setTimeout(function () {
      pending = null;
      try { mountShelf(); mountAddButton(); killShortLinks(); } catch (e) {}
    }, 120);
  }

  function start() {
    refresh().then(function () {
      tick();
      new MutationObserver(tick).observe(document.documentElement,
        { childList: true, subtree: true });
      window.addEventListener('yt-navigate-finish', function () { refresh().then(tick); });
      setInterval(function () { refresh().then(tick); }, 60000);
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
"""


def youtube_payload(policy: YouTubePolicy) -> bytes:
    """The single <style>+<script> blob spliced into YouTube's <head>."""
    css = json.dumps(youtube_css(policy))
    return (
        "<style id=\"portcullis-style\"></style>"
        "<script id=\"portcullis-script\">"
        f"document.getElementById('portcullis-style').textContent={css};"
        f"{_JS}"
        "</script>"
    ).encode("utf-8")
