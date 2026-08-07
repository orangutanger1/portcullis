# Portcullis — an OS-level distraction gate for Windows

Date: 2026-08-06
Status: approved

## Problem

Browser-extension blockers fail because enforcement lives *inside* the thing being
controlled and the user keeps the authority to revoke it at the moment of temptation.
The observed bypass ladder was:

1. Edit the blocklist → fixed by a password.
2. Password → fixed by choosing a random unmemorable one.
3. Unmemorable password → bypassed by removing the extension.
4. Multiple extensions → bypassed by a fresh browser profile or incognito, which
   carry no extensions.

Every rung is available in under ten seconds. The two root causes:

- **Wrong enforcement layer.** A browser extension is scoped to one profile of one
  browser. Profiles, incognito windows, and freshly downloaded browsers are outside it.
- **Wrong revocation model.** A secret either locks you out permanently or gets
  destroyed along with the tool. Authority must be removed, not hidden.

## Goals

- Blocking applies to every browser on the Windows host, including new profiles,
  incognito windows, portable builds, and browsers installed after setup.
- A hard daily schedule with no in-band escape hatch. 06:00–23:00 local, every day.
- YouTube stays usable for deliberate viewing: the homepage feed, Shorts, and
  sidebar recommendations are removed, and during focus hours only videos the user
  curated in advance will play.
- Killing the enforcement process must make blocked sites *less* reachable, not more.

## Non-goals

- Blocking on phones or other devices.
- Defeating a determined, deliberate administrator. The user is a local admin, so
  the honest target is raising the bypass cost above roughly ten minutes of
  intentional work — long past the half-life of an impulse.

## Architecture

Three independent layers. Each one alone is defeatable; together they make the cheap
bypasses useless and leave only slow, deliberate ones.

```
        ┌──────────────────────────────────────────────┐
        │ Scheduled Task "Portcullis" — SYSTEM, at boot │
        │                supervisor.py                  │
        └───────┬───────────────────────┬───────────────┘
                │ re-asserts every 5 s  │ owns and restarts
                ▼                       ▼
        ┌───────────────┐       ┌──────────────────────┐
        │   enforcer    │       │  filtering proxy     │
        │ hosts file    │       │  127.0.0.1:8899      │
        │ HKLM policies │       │  (mitmproxy addon)   │
        │ PAC / proxy   │       ├──────────────────────┤
        └───────────────┘       │  local web server    │
                                │  127.0.0.1:8788      │
                                │  PAC + library UI    │
                                └──────────────────────┘
```

### Layer 1 — hosts file (coarse, fail-closed)

During focus hours the supervisor writes the hard-blocked domains into
`C:\Windows\System32\drivers\etc\hosts` pointed at `0.0.0.0`, and removes them
outside focus hours. This catches any client that ignores proxy settings, and it
survives the death of every Portcullis process — the strongest fail-closed property
in the system. `hosts` is writable only by Administrators.

DNS-over-HTTPS would route around `hosts`, so the enforcer disables it by machine
policy for every major browser.

### Layer 2 — machine-wide browser policy (per-URL, profile-proof)

Chromium-family browsers (Chrome, Edge, Brave, Vivaldi, Opera) and Firefox read
enterprise policy from `HKLM\SOFTWARE\Policies\...`. Policy is keyed by vendor, not by
install path, so portable builds obey it too, and it applies to every profile and to
incognito. Writing there requires elevation.

The enforcer sets:

- `ProxyMode=pac_script` + `ProxyPacUrl` — forces layer 3 on and overrides any
  user-level proxy setting.
- `URLBlocklist` — always-blocked URL patterns (Shorts).
- `DnsOverHttpsMode=off` / `DNSOverHTTPS.Enabled=false` — protects layer 1.

Platform policy is only re-read every ~90 minutes, so nothing schedule-dependent may
live here. Everything in this layer is time-invariant.

### Layer 3 — local filtering proxy (the intelligent layer)

A static PAC file routes exactly two sets of domains to `127.0.0.1:8899` and
everything else `DIRECT`:

- the hard blocklist, so the proxy can serve a real explanation page instead of a
  DNS error, and
- the *gray* list (YouTube), which needs decisions at URL and video granularity.

Banking, work, and everything else is never touched by the proxy, is never decrypted,
and is unaffected if the proxy dies.

Because the PAC is static, schedule transitions do not depend on browsers noticing a
configuration change — the proxy simply answers differently. The proxy holds all
time-varying logic and reacts instantly.

The proxy MITMs only the domains it is given, using a CA generated at install time and
added to the Windows Root store. If the proxy is not running, those domains fail to
connect. That is the deliberate incentive: killing Portcullis breaks the sites you
wanted, and does not free them.

### YouTube handling

Two mechanisms, both served by the proxy.

**Surgical (always on, including outside focus hours).** CSS and a small script are
injected into YouTube HTML responses, removing the home feed, Shorts everywhere,
sidebar and end-screen recommendations, comments, Explore/Trending, and Playables.
This is the Unhook behaviour the user already liked, relocated below the browser so
there is no toggle to click.

**Allowlist (focus hours only).** A curated library of video IDs, playlists, and
channels lives in `library.json`. During focus hours:

- `/watch?v=…` is served only if the ID is in the library; the same check runs against
  the `/youtubei/v1/player` API so in-page SPA navigation cannot slip past it.
- Search is permitted (finding a lecture is legitimate); the homepage, Trending,
  Explore, Gaming, and unlisted channels are not.
- The emptied homepage is repainted with the library itself, so the default landing
  page becomes what the user chose in advance rather than what YouTube chose for them.

**Library edits are rejected during focus hours.** An allowlist you can extend while
the gate is down is not an allowlist. Curate in the evening, consume during the day.

## Components

| Unit | Responsibility | Depends on |
| --- | --- | --- |
| `rules.py` | Pure decision engine: schedule, domain classification, YouTube URL policy. No I/O. | — |
| `config.py` | Paths, `rules.json` / `library.json` load and atomic save. | — |
| `pages.py` | Block page HTML, injected CSS and JS. | — |
| `addon.py` | mitmproxy addon: applies decisions to flows, injects, gates the player API. | rules, pages, config |
| `server.py` | `127.0.0.1:8788` — serves the PAC and the library UI/API. | rules, config |
| `enforcer.py` | Windows state: hosts, HKLM policies, per-user proxy registry. Idempotent. | rules, config |
| `supervisor.py` | Owns the proxy and server, re-asserts enforcer state every 5 s, restarts on failure. | all |
| `install.py` | Elevated one-time setup: venv, CA trust, ACLs, scheduled task. | enforcer, config |

`rules.py` is deliberately pure so the entire policy surface is testable without
Windows, a browser, or a network.

## Failure modes

| Event | Result |
| --- | --- |
| Proxy crashes | Supervisor restarts it within 5 s. Meanwhile blocked and gray domains fail to connect. |
| Supervisor killed | Task Scheduler restarts it; hosts entries keep the blocklist enforced in the interim. |
| User clears the proxy setting in Windows | HKLM policy still forces the PAC; supervisor rewrites the user value within 5 s. |
| New browser downloaded | Honors system proxy and HKLM policy by default. |
| Browser that ignores both | Layer 1 hosts entries still block the coarse list. |
| Browser enables DoH manually | Policy pins it off; changing that needs elevation. |
| `rules.json` edited by hand | ACLs restrict writes to SYSTEM and Administrators. |
| Deliberate elevated teardown | Succeeds. Out of scope by design; costs ~10 minutes. |

## Testing

- Unit tests for `rules.py`: schedule boundaries including midnight wrap, domain and
  subdomain matching, and each YouTube path class in both focus states.
- End-to-end tests driving a live proxy instance over loopback with a stub upstream:
  blocked domain returns the block page, gray allowlisted video passes, non-allowlisted
  video is refused, injection appears in HTML.
- A live browser smoke test against real YouTube through the proxy.
