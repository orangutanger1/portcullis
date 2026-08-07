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
- **No instant uninstall.** Removal is a request with a 48-hour timer on it.
- **YouTube still works for what you actually wanted it for.** The home feed,
  Shorts, sidebar recommendations and end screens are gone permanently. During
  focus hours only videos, playlists and channels you curated in advance play.

## Running it

Needs Administrator once, and Python 3.10 or newer.

```bat
:: 1. put the source somewhere on the Windows filesystem
xcopy /E /I \\wsl.localhost\Ubuntu\home\myen\idea7 C:\portcullis-src

:: 2. open an Administrator terminal (Win+X, "Terminal (Admin)"), then
cd C:\portcullis-src
python -m portcullis.install install

:: 3. restart your browsers
```

The installer copies itself to `C:\ProgramData\Portcullis`, builds its own Python
environment there, generates and trusts a local certificate authority, writes the
browser policies, locks the configuration to Administrators, and registers a
SYSTEM scheduled task that starts at boot and restarts itself if it dies. After
that, `C:\portcullis-src` can be deleted — it is not the running copy.

Check on it any time (no elevation needed):

```bat
python -m portcullis.install status
```

```
gate       DOWN
opens at   23:00
blocked    54 domains
library    3 videos, 2 playlists (41 videos), 1 channels
exit       none pending
task       registered
```

Optional at install time: `--disable-incognito` also turns incognito and guest
browsing off by policy. Not required — the rules already apply there.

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

## Watching things during focus hours

Open <http://127.0.0.1:8788>. Three kinds of entry, in increasing order of how
much they open up:

**Videos** — paste a link, or press **+ Add to library** next to the title on any
YouTube page.

**Playlists** — paste a playlist link. Portcullis resolves it to the individual
video ids it contains, so autoplay and the up-next queue keep working inside a
course. Press **Refresh all** when a series adds new lectures. This is what you
want for a maths playlist.

**Channels** — `@handle` or a `UC…` id. Opens everything that channel has ever
posted *and everything it posts in future*, so prefer playlists where you can.
Ownership is checked against the video's actual owner, not against the channels
named in the sidebar.

**The library can only be extended while the gate is up.** Curate in the evening,
consume during the day. Removing entries is always allowed — shrinking an
allowlist is never a bypass. During focus hours the YouTube homepage is replaced
by your library, so the default landing page becomes what you chose rather than
what YouTube chose.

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
  "decommission_delay_hours": 48,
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

## Getting rid of it

There is no instant uninstall. Removal is a request with a timer:

```bat
python -m portcullis.install decommission          :: starts a 48-hour timer
python -m portcullis.install cancel-decommission   :: changed your mind
```

The gate keeps working the whole time. When the timer matures the supervisor
removes the hosts entries, the browser policies, the certificate and its own
scheduled task, then exits. `uninstall` refuses to run until that has happened:

```bat
python -m portcullis.install uninstall           :: keeps rules and library
python -m portcullis.install uninstall --purge   :: deletes them too
```

The delay is enforced by the SYSTEM process, not by the account asking for it.
Filing is free and cancelling is free; only the waiting is not.

## Hardening

**Obfuscating the source would be theatre.** Packing the code with PyArmor or
compiling it with Nuitka stops someone reading it; it does not stop an
Administrator deleting the directory, and Administrator is what any real bypass
needs anyway. It would also make the tool harder to trust and harder to fix. The
threat model is you-at-2pm, not a reverse engineer, and you-at-2pm is stopped by
cost and delay, not by secrecy.

Three things do genuinely raise the cost, in descending order of effect:

**1. Make your daily account a standard user.** This is by far the biggest one and
it is free. Create a second, administrator-only account, set its password to
something random you do not keep, and demote your everyday account to Standard.
Every route around Portcullis — editing `rules.json`, deleting the scheduled task,
clearing the registry policies, removing the install directory — then needs
credentials you cannot supply. It also closes the hole where a future AI session
is asked to "just turn this off": it cannot elevate either. Nothing inside the
program can achieve this, because the program runs at the mercy of whoever holds
admin. Moving admin out of your own reach is the only structural fix.

```bat
:: from the admin account, once
net user portcullis-admin <a-random-string-you-do-not-save> /add
net localgroup Administrators portcullis-admin /add
net localgroup Administrators <your-username> /delete
```

**2. The decommission delay** above, which is already built in. It removes the
*legitimate* reason to ever fight the tool: if you genuinely need it gone, there
is a supported path, so the only remaining reason to take it apart by hand is
impulse — and by the time you have found an admin terminal, the impulse is over.

**3. Someone else holds the admin password.** If you want this to be actually
binding rather than merely expensive, a second person is the only mechanism that
survives you having a bad day. Everything else is you negotiating with yourself.

## What this does not do

It does not stop an administrator who has decided, calmly and deliberately, to
take it apart. If you keep admin on your daily account, that is not a solvable
problem, and any tool claiming otherwise is lying to you. What it does is make the
ten-second bypasses — new profile, incognito, another browser, kill the process,
run the uninstaller — stop working, so the cheapest remaining route costs about
ten minutes of intentional work with an elevation prompt in the middle. Impulses
do not survive that. Combine it with a standard-user account and the remaining
route closes too.

It also does not cover your phone. Same failure mode, different device, separate
mechanism.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest              # 194 tests
PORTCULLIS_HOME=/tmp/pc .venv/bin/python -m portcullis --verbose --no-enforce
```

`PORTCULLIS_HOME` redirects all state to a scratch directory and `--no-enforce`
skips every machine-wide change, so the proxy can be exercised without touching
the host. `portcullis/rules.py` is pure — the entire policy surface is testable
with no Windows, browser, or network.
