# Portcullis

A distraction gate for Windows that lives **below the browser**.

Browser extensions fail predictably. You add sites, then a password, then a random
password, then you delete the extension, then you install four of them, then you
open an incognito window and none of them are there. Every rung of that ladder
takes under ten seconds because the blocker runs *inside* the thing it is
supposed to control, and you keep the authority to switch it off at the exact
moment you least want that authority.

Portcullis moves enforcement out of the browser and removes the off switch.

- **Every browser is covered.** Chrome, Edge, Firefox, Brave, a portable build you
  downloaded five minutes ago, incognito windows, brand-new profiles, and the
  in-app browser inside Discord. There is no extension to remove.
- **No password, no unlock button.** The gate is on a schedule. Outside the
  schedule everything is open. Inside it, nothing negotiates.
- **Killing it makes things worse, not better.** Blocked domains are routed to a
  local proxy. If that proxy is not running, those domains do not load at all.
  Shutting Portcullis down does not free YouTube; it breaks it.
- **YouTube still works for what you actually wanted it for.** The home feed,
  Shorts, sidebar recommendations and end screens are gone permanently. During
  focus hours only videos you curated in advance will play.

## How it works

Three layers. Each one is defeatable alone; together the cheap bypasses stop
working and only slow, deliberate ones remain.

| Layer | Does | Survives |
| --- | --- | --- |
| `hosts` file | Coarse domain blocking during focus hours | Every process on the machine, even with Portcullis dead |
| Machine policy (`HKLM`) | Forces the proxy on, pins DNS-over-HTTPS off, blocks Shorts by URL | Every profile, incognito, portable installs |
| Local filtering proxy | Schedule logic, YouTube surgery, per-video allowlist | Reacts instantly; restarts within 5 s if killed |

A static PAC file routes only the blocklist and YouTube to the proxy. Everything
else — your bank, your work, your email — goes direct, is never decrypted, and is
unaffected if the proxy stops.

```mermaid
graph TD
  A["Scheduled Task (SYSTEM, at boot)<br/>supervisor"] --> B["enforcer<br/>hosts + HKLM policy + PAC"]
  A --> C["filtering proxy<br/>127.0.0.1:8899"]
  A --> D["web service<br/>127.0.0.1:8788"]
  C --> E["block page /<br/>YouTube surgery /<br/>allowlist gate"]
  D --> F["PAC file +<br/>library UI"]
```

## Install

Needs Administrator, once. Python 3.10 or newer.

```bat
python -m portcullis.install install
```

That will copy itself to `C:\ProgramData\Portcullis`, build its own Python
environment, generate and trust a local certificate authority, write the browser
policies, lock the configuration to Administrators, and register a SYSTEM
scheduled task that starts at boot and restarts itself if it dies.

Restart your browsers afterwards so they pick up the proxy policy.

Optional: `--disable-incognito` also turns off incognito and guest browsing by
policy. Not required — the rules already apply there — but available.

## Daily use

**The library is the whole mechanism.** During focus hours YouTube will only play
videos that are already in it, and it cannot be extended while the gate is down.
Curate in the evening, consume during the day.

- Open <http://127.0.0.1:8788> and paste links, or
- press **+ Add to library** next to the title on any YouTube page.

During focus hours the YouTube homepage is replaced by your library, so the
default landing page becomes what you chose rather than what YouTube chose.

Check the state at any time:

```bat
python -m portcullis.install status
```

## Configuration

`C:\ProgramData\Portcullis\rules.json`. Administrator only. Changes are picked up
within five seconds; no restart needed.

```json
{
  "schedule": [
    { "days": ["mon","tue","wed","thu","fri","sat","sun"],
      "start": "06:00", "end": "23:00" }
  ],
  "blocked_domains": ["tiktok.com", "reddit.com", "..."],
  "gray_domains": ["youtube.com", "youtu.be"],
  "youtube": {
    "kill_home_feed": true,
    "kill_shorts": true,
    "kill_recommendations": true,
    "kill_comments": false,
    "kill_extras": true,
    "allow_search": true,
    "allow_subscriptions": false,
    "surgical_outside_focus": true,
    "shorts_blocked_outside_focus": true
  }
}
```

A window whose `end` is not after its `start` wraps past midnight, so
`22:00`–`02:00` works. Subdomains are matched automatically: `reddit.com` covers
`old.reddit.com`.

`surgical_outside_focus` keeps the feed, Shorts and recommendations gone around
the clock while leaving all content reachable outside focus hours. That is the
Unhook behaviour, with no toggle.

## Uninstall

```bat
python -m portcullis.install uninstall           :: keeps your rules and library
python -m portcullis.install uninstall --purge   :: deletes them too
```

## What this does not do

It does not stop an administrator who has decided, calmly and deliberately, to
take it apart. You own the machine; that is not a solvable problem, and any tool
claiming otherwise is lying to you. What it does is make the ten-second bypasses
— new profile, incognito, another browser, kill the process — stop working, so
the cheapest remaining route costs about ten minutes of intentional work with an
elevation prompt in the middle. Impulses do not survive that.

It also does not cover your phone. Same failure mode, different device, separate
mechanism.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest              # 134 tests
PORTCULLIS_HOME=/tmp/pc .venv/bin/python -m portcullis --verbose --no-enforce
```

`PORTCULLIS_HOME` redirects all state to a scratch directory and `--no-enforce`
skips every machine-wide change, so the proxy can be exercised without touching
the host. `portcullis/rules.py` is pure — the entire policy surface is testable
with no Windows, browser, or network.
