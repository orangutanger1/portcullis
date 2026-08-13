"""Filesystem layout and atomic load/save of the two config documents."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .blocklist import INDEXED_DOMAINS
from .rules import ConfigError, Ruleset

PROXY_PORT = 8899
SERVER_PORT = 8788

#: Set ``PORTCULLIS_HOME`` to run against a scratch directory during development.
_ENV_HOME = "PORTCULLIS_HOME"


def home() -> Path:
    override = os.environ.get(_ENV_HOME)
    if override:
        return Path(override)
    if os.name == "nt":
        base = os.environ.get("ProgramData", r"C:\ProgramData")
        return Path(base) / "Portcullis"
    return Path.home() / ".portcullis"


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def rules(self) -> Path:
        return self.root / "rules.json"

    @property
    def library(self) -> Path:
        return self.root / "library.json"

    @property
    def certs(self) -> Path:
        return self.root / "certs"

    @property
    def ca_pem(self) -> Path:
        return self.certs / "mitmproxy-ca-cert.pem"

    @property
    def ca_cer(self) -> Path:
        return self.certs / "mitmproxy-ca-cert.cer"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def log_file(self) -> Path:
        return self.logs / "portcullis.log"

    @property
    def app(self) -> Path:
        return self.root / "app"

    @property
    def source_file(self) -> Path:
        """Where the checkout that last installed/updated this machine lives."""
        return self.root / "source.txt"

    @property
    def shim(self) -> Path:
        return self.root / "portcullis.cmd"

    @property
    def venv_python(self) -> Path:
        if os.name == "nt":
            return self.root / "venv" / "Scripts" / "pythonw.exe"
        return self.root / "venv" / "bin" / "python"

    @property
    def venv_console_python(self) -> Path:
        """Same environment as :attr:`venv_python`, but with a console attached.

        The gate wants pythonw (no window); the CLI shim wants output."""
        if os.name == "nt":
            return self.root / "venv" / "Scripts" / "python.exe"
        return self.root / "venv" / "bin" / "python"

    def ensure(self) -> "Paths":
        for directory in (self.root, self.certs, self.logs):
            directory.mkdir(parents=True, exist_ok=True)
        return self


def paths() -> Paths:
    return Paths(home())


DEFAULT_RULES: dict = {
    "schedule": [{"days": list("mon tue wed thu fri sat sun".split()), "start": "06:00", "end": "23:00"}],
    "youtube": {
        "kill_home_feed": True,
        "kill_shorts": True,
        "kill_recommendations": True,
        "kill_comments": False,
        "kill_extras": True,
        "allow_search": True,
        "allow_subscriptions": False,
        "surgical_outside_focus": True,
        "shorts_blocked_outside_focus": True,
    },
    # Hours between filing a decommission request and the gate removing itself.
    # This is the only supported way out; see portcullis/decommission.py.
    "decommission_delay_hours": 48,
    # Hours a new library entry waits before it will play. Curation happens in
    # the evening; this stops tonight's impulse becoming tomorrow's viewing.
    "library_delay_hours": 24,
    "gray_domains": ["youtube.com", "youtu.be", "youtube-nocookie.com"],
    "blocked_domains": [
        # short-form video
        "tiktok.com", "instagram.com", "snapchat.com", "triller.co", "kwai.com",
        # social feeds
        "x.com", "twitter.com", "facebook.com", "reddit.com", "redd.it",
        "old.reddit.com", "tumblr.com", "threads.net", "threads.com", "bsky.app",
        "vk.com", "weibo.com", "mastodon.social",
        # streaming / tv
        "netflix.com", "hulu.com", "disneyplus.com", "primevideo.com",
        "max.com", "hbomax.com", "peacocktv.com", "paramountplus.com",
        "twitch.tv", "kick.com", "crunchyroll.com", "funimation.com",
        "9anime.to", "dailymotion.com", "vimeo.com", "bilibili.com",
        # games
        "roblox.com", "chess.com", "lichess.org", "itch.io", "crazygames.com",
        "poki.com", "miniclip.com", "addictinggames.com", "coolmathgames.com",
        "y8.com", "armorgames.com", "kongregate.com", "newgrounds.com",
        "store.steampowered.com", "steamcommunity.com", "epicgames.com",
        "store.epicgames.com", "battle.net", "ea.com", "xbox.com",
        # Everything the public media indexes point at. See blocklist.py.
        *INDEXED_DOMAINS,
    ],
    # Installed games. Bare names are hooked before launch and are matched with
    # globs; anything containing a separator is matched against the whole image
    # path, so naming a library directory covers every title inside it, now and
    # in future. See portcullis/programs.py.
    "blocked_programs": [
        # launchers and storefronts
        "steam.exe", "steamwebhelper.exe", "epicgameslauncher.exe",
        "battle.net.exe", "battle.net launcher.exe", "galaxyclient.exe",
        "eadesktop.exe", "origin.exe", "ubisoftconnect.exe",
        "upc.exe", "riotclientservices.exe", "rockstarservice.exe",
        "playnite.desktopapp.exe", "itch.exe", "xboxapp.exe",
        # the two that get asked for by name
        "robloxplayerbeta.exe", "robloxplayerlauncher.exe", "robloxstudiobeta.exe",
        "robloxstudiolauncherbeta.exe", "minecraft.exe", "minecraftlauncher.exe",
        "minecraft.windows.exe",
        # the Xbox app's launch stub, one copy per installed title
        "gamelaunchhelper.exe",
        # emulators, which are game libraries wearing a different hat
        "retroarch.exe", "dolphin.exe", "pcsx2.exe", "rpcs3.exe",
        "yuzu.exe", "ryujinx.exe", "ppsspp*.exe", "cemu.exe", "duckstation*.exe",
        # whole install trees: every executable underneath is closed
        r"%ProgramFiles(x86)%\Steam\steamapps\common",
        r"%ProgramFiles%\Steam\steamapps\common",
        r"\SteamLibrary\steamapps\common",
        r"%ProgramFiles%\Epic Games",
        r"%ProgramFiles(x86)%\Epic Games",
        r"%ProgramFiles(x86)%\GOG Galaxy\Games",
        r"%ProgramFiles%\EA Games",
        r"%ProgramFiles(x86)%\Origin Games",
        r"%ProgramFiles%\Ubisoft\Ubisoft Game Launcher\games",
        r"%ProgramFiles(x86)%\Battle.net",
        r"%LocalAppData%\Roblox",
        r"%ProgramFiles(x86)%\Roblox",
        r"%ProgramFiles%\WindowsApps\*game*",
        r"%LocalAppData%\Packages\ROBLOXCORPORATION.ROBLOX",
        r"\XboxGames",
        r"\Minecraft Launcher",
        r"%AppData%\.minecraft",
        r"%LocalAppData%\Packages\Microsoft.MinecraftUWP",
    ],
}

DEFAULT_LIBRARY: dict = {"videos": [], "playlists": [], "channels": []}

#: Keys whose defaults are a floor rather than a starting point. A rules file that
#: predates a new entry gets it on the next update; entries it already has are
#: never removed, so the live file can only ever be a superset of the defaults.
GROW_ONLY = ("blocked_domains", "blocked_programs", "gray_domains")


def sync_defaults(rules: dict) -> list[str]:
    """Bring a live rules document up to the current defaults, in place.

    Without this, anything added to :data:`DEFAULT_RULES` after installation is
    dead code: ``rules.json`` is written once at install time and never
    revisited, so a machine installed before ``blocked_programs`` existed has no
    program rules at all and quietly launches every game on the disk.

    Customisation survives: a key that is already present keeps its value, and
    only the lists in :data:`GROW_ONLY` are merged item by item. Returns one
    human-readable line per change, empty when nothing moved.
    """
    notes: list[str] = []
    for key, default in DEFAULT_RULES.items():
        if key not in rules:
            rules[key] = json.loads(json.dumps(default))
            notes.append(f"added {key}")
            continue
        current = rules[key]
        if key in GROW_ONLY and isinstance(current, list):
            have = set(current)
            missing = [item for item in default if item not in have]
            if missing:
                current.extend(missing)
                notes.append(f"{key}: +{len(missing)}")
        elif key == "youtube" and isinstance(current, dict):
            added = [name for name in default if name not in current]
            for name in added:
                current[name] = default[name]
            if added:
                notes.append(f"youtube: +{', '.join(added)}")
    return notes


def _read_json(path: Path, fallback: dict) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return json.loads(json.dumps(fallback))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    return data


def write_json(path: Path, data: dict) -> None:
    """Write atomically so a crash mid-write cannot leave an unparseable rules file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(path.parent), prefix=path.name + ".", suffix=".tmp",
        delete=False,
    )
    try:
        with handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


class Store:
    """Reloads config from disk when it changes, so edits take effect live."""

    def __init__(self, paths_: Paths | None = None) -> None:
        self.paths = paths_ or paths()
        self._stamps: tuple = ()
        self._ruleset: Ruleset | None = None

    def _stamp(self) -> tuple:
        out = []
        for path in (self.paths.rules, self.paths.library):
            try:
                stat = path.stat()
                out.append((stat.st_mtime_ns, stat.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def raw(self) -> tuple[dict, dict]:
        return (
            _read_json(self.paths.rules, DEFAULT_RULES),
            _read_json(self.paths.library, DEFAULT_LIBRARY),
        )

    def ruleset(self) -> Ruleset:
        stamp = self._stamp()
        if self._ruleset is None or stamp != self._stamps:
            rules, library = self.raw()
            self._ruleset = Ruleset.parse(rules, library)
            self._stamps = stamp
        return self._ruleset

    def save_library(self, library: dict) -> None:
        write_json(self.paths.library, library)
        self._stamps = ()

    def bootstrap(self) -> None:
        self.paths.ensure()
        if not self.paths.rules.exists():
            write_json(self.paths.rules, DEFAULT_RULES)
        if not self.paths.library.exists():
            write_json(self.paths.library, DEFAULT_LIBRARY)
