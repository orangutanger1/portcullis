"""Elevated one-time setup and teardown.

Everything here needs Administrator. That is deliberate: the properties that make
Portcullis hard to shrug off at 2pm are exactly the ones that need elevation to
create, and therefore to destroy.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import decommission
from .config import (
    DEFAULT_LIBRARY,
    DEFAULT_RULES,
    Paths,
    Store,
    paths,
    sync_defaults,
    write_json,
)
from .enforcer import (
    IS_WINDOWS,
    Enforcer,
    apply_browser_policy,
    apply_hosts,
    apply_user_proxy,
    hosts_path,
    splice_hosts,
)
from .programs import clear_ifeo

TASK_NAME = "Portcullis"

TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Portcullis distraction gate. Enforces the schedule below the browser.</Description>
    <URI>\\{name}</URI>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger><Enabled>true</Enabled></BootTrigger>
    <TimeTrigger>
      <StartBoundary>2020-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <Repetition>
        <Interval>PT5M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>false</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


class Abort(SystemExit):
    def __init__(self, message: str) -> None:
        super().__init__(f"portcullis: {message}")


def is_admin() -> bool:
    if not IS_WINDOWS:
        return os.geteuid() == 0
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(command, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise Abort(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def say(message: str) -> None:
    print(f"  {message}", flush=True)


# --------------------------------------------------------------------------- #
# steps
# --------------------------------------------------------------------------- #


def resolve_source(target: Paths, override: str | None = None) -> Path:
    """The checkout to install *from*.

    ``--source`` wins. Otherwise it is the tree this module was imported from,
    unless that is the installed copy itself (which is what happens when the
    ``portcullis`` shim runs, since the shim points at the installed venv) — in
    that case fall back to the checkout remembered by the last install.
    """
    if override:
        source = Path(override).expanduser().resolve()
    else:
        here = Path(__file__).resolve().parent
        installed = (target.app / "portcullis").resolve()
        source = here
        if here == installed:
            remembered = target.source_file
            if not remembered.exists():
                raise Abort(
                    "no source checkout remembered; re-run with "
                    "--source C:\\path\\to\\portcullis-src"
                )
            source = Path(remembered.read_text(encoding="utf-8").strip())
    # Accept either the package directory or the checkout that contains it.
    if not (source / "__main__.py").exists():
        source = source / "portcullis"
    if not (source / "__main__.py").exists():
        raise Abort(f"{source} does not look like the portcullis package")
    return source


def copy_app(target: Paths, source: Path | None = None) -> None:
    source = (source or Path(__file__).resolve().parent).resolve()
    destination = target.app / "portcullis"
    if source == destination:
        raise Abort("refusing to update from the installed copy of itself")
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(
        source, destination,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    target.source_file.write_text(str(source.parent) + "\n", encoding="utf-8")
    say(f"code installed to {destination}")


def create_venv(target: Paths) -> Path:
    venv_dir = target.root / "venv"
    if not target.venv_python.exists():
        run([sys.executable, "-m", "venv", str(venv_dir)])
    python = venv_dir / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    run([str(python), "-m", "pip", "install", "--quiet", "--upgrade", "pip"], check=False)
    # Keep in step with requirements.txt; the tests only cover this range.
    run([str(python), "-m", "pip", "install", "--quiet", "mitmproxy>=10,<12"])
    say("runtime environment ready")
    return python


_CA_SCRIPT = (
    "import sys;"
    "from mitmproxy.certs import CertStore;"
    "CertStore.from_store(path=sys.argv[1], basename='mitmproxy', key_size=2048)"
)


def generate_ca(target: Paths, python: Path) -> Path:
    # mitmproxy lives in the ProgramData venv, not in whichever interpreter is
    # running the installer, so this has to be a subprocess.
    target.certs.mkdir(parents=True, exist_ok=True)
    run([str(python), "-c", _CA_SCRIPT, str(target.certs)])
    if not target.ca_cer.exists():
        raise Abort(f"certificate authority was not created in {target.certs}")
    say(f"certificate authority at {target.ca_cer}")
    return target.ca_cer


def trust_ca(cert: Path) -> None:
    if not IS_WINDOWS:
        return
    run(["certutil", "-addstore", "-f", "ROOT", str(cert)])
    say("certificate trusted machine-wide (Chromium browsers and Firefox)")


def untrust_ca(target: Paths) -> None:
    if not IS_WINDOWS:
        return
    run(["certutil", "-delstore", "ROOT", "mitmproxy"], check=False)


def harden_acls(target: Paths) -> None:
    if not IS_WINDOWS:
        return
    root = str(target.root)
    # Rebuild the ACL from scratch: SYSTEM and Administrators own it, everyone
    # else may read. Editing rules.json then costs an elevation prompt.
    run(["icacls", root, "/inheritance:r"], check=False)
    for grant in (
        "*S-1-5-18:(OI)(CI)F",   # SYSTEM
        "*S-1-5-32-544:(OI)(CI)F",  # Administrators
        "*S-1-5-32-545:(OI)(CI)RX",  # Users: read and execute
    ):
        run(["icacls", root, "/grant:r", grant], check=False)
    say("configuration locked to Administrators")


def install_task(target: Paths, python: Path) -> None:
    if not IS_WINDOWS:
        return
    pythonw = python.with_name("pythonw.exe")
    command = pythonw if pythonw.exists() else python
    xml = TASK_XML.format(
        name=TASK_NAME,
        command=str(command),
        arguments="-m portcullis",
        workdir=str(target.app),
    )
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-16", suffix=".xml", delete=False, newline="\r\n"
    )
    with handle:
        handle.write(xml)
    try:
        run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", handle.name, "/F"])
    finally:
        os.unlink(handle.name)
    say(f'scheduled task "{TASK_NAME}" registered (SYSTEM, at boot, restarts on failure)')


def set_pythonpath(target: Paths) -> None:
    """The task runs ``-m portcullis`` from the app directory, so the copied
    package must be importable from there."""
    site = target.root / "venv" / (
        "Lib/site-packages" if IS_WINDOWS else "lib/python3/site-packages"
    )
    if not site.exists():
        candidates = list((target.root / "venv").rglob("site-packages"))
        site = candidates[0] if candidates else None
    if site is None:
        raise Abort("could not find site-packages in the new environment")
    (site / "portcullis-app.pth").write_text(str(target.app) + "\n", encoding="utf-8")


SHIM_TEMPLATE = """@echo off
rem Portcullis command shim. Written by 'install'; safe to delete.
"{python}" -m portcullis.install %*
"""


def _windows_apps_dir() -> Path | None:
    """A per-user directory that is already on PATH by default.

    Only useful for whichever account ran the installer — which, when the
    Administrator credentials belong to somebody else, is *not* the account
    that will be typing ``portcullis update``. Hence a bonus, never the plan.
    """
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    candidate = Path(local) / "Microsoft" / "WindowsApps"
    return candidate if candidate.is_dir() else None


_PATH_KEY = r"HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


def _broadcast_environment_change() -> None:
    """Tell running shells the machine PATH moved.

    ``reg add`` writes the value but nothing notices until reboot; Explorer
    caches the block that every new process inherits. ``setx`` broadcasts this
    for you, but it also truncates PATH at 1024 characters, which is a good way
    to destroy somebody's machine. So: write with reg, broadcast by hand.
    """
    HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
    try:
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment",
            SMTO_ABORTIFHUNG, 5000, None,
        )
    except Exception:
        pass


def _add_to_machine_path(directory: Path) -> bool:
    result = run(["reg", "query", _PATH_KEY, "/v", "Path"], check=False)
    if result.returncode != 0:
        return False
    current = ""
    for line in result.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].lower() == "path":
            current = parts[2].strip()
    entries = [p for p in current.split(";") if p]
    if str(directory).lower() in (p.lower().rstrip("\\") for p in entries):
        return True
    entries.append(str(directory))
    added = run(
        ["reg", "add", _PATH_KEY, "/v", "Path", "/t", "REG_EXPAND_SZ",
         "/d", ";".join(entries), "/f"],
        check=False,
    )
    if added.returncode != 0:
        return False
    _broadcast_environment_change()
    return True


def install_shim(target: Paths) -> None:
    """Put a ``portcullis`` command on PATH for *every* account on the machine.

    The installer runs elevated, which on a machine where somebody else holds
    the Administrator password means it runs as a different user than the one
    who will use the command. So the machine PATH is the real mechanism.
    """
    if not IS_WINDOWS:
        return
    body = SHIM_TEMPLATE.format(python=target.venv_console_python)
    target.shim.write_text(body, encoding="utf-8")
    if _add_to_machine_path(target.root):
        say(f"'portcullis' command on PATH ({target.root})")
    else:
        say(f"'portcullis' command at {target.shim} (could not edit PATH)")
    apps = _windows_apps_dir()
    if apps is not None:
        # Immediate for the elevating account, no new terminal required.
        (apps / "portcullis.cmd").write_text(body, encoding="utf-8")


def remove_shim(target: Paths) -> None:
    if not IS_WINDOWS:
        return
    apps = _windows_apps_dir()
    for path in (target.shim, (apps / "portcullis.cmd") if apps else None):
        if path is None:
            continue
        try:
            path.unlink()
        except OSError:
            pass
    result = run(["reg", "query", _PATH_KEY, "/v", "Path"], check=False)
    if result.returncode != 0:
        return
    wanted = str(target.root).lower()
    for line in result.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) != 3 or parts[0].lower() != "path":
            continue
        kept = [p for p in parts[2].strip().split(";")
                if p and p.lower().rstrip("\\") != wanted]
        run(["reg", "add", _PATH_KEY, "/v", "Path", "/t", "REG_EXPAND_SZ",
             "/d", ";".join(kept), "/f"], check=False)
        _broadcast_environment_change()


def relaunch_as_admin(argv: list[str]) -> int:
    """Re-run this command through UAC, so no Administrator terminal is needed."""
    executable = sys.executable
    if executable.lower().endswith("pythonw.exe"):
        executable = executable[: -len("pythonw.exe")] + "python.exe"
    quoted = " ".join(f'"{a}"' if " " in a else a for a in argv)
    # cmd /k keeps the elevated window open so the output is readable.
    params = f'/k ""{executable}" -m portcullis.install --no-elevate {quoted}"'
    handle = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", "cmd.exe", params, os.getcwd(), 1
    )
    if int(handle) <= 32:
        raise Abort("elevation was declined; nothing changed.")
    print("Continuing in the elevated window.")
    return 0


def start_task() -> None:
    if not IS_WINDOWS:
        return
    run(["schtasks", "/Run", "/TN", TASK_NAME], check=False)
    say("gate running")


def restart_task() -> None:
    """Bounce the gate without unregistering it, so the new code is loaded."""
    if not IS_WINDOWS:
        return
    run(["schtasks", "/End", "/TN", TASK_NAME], check=False)
    run(["schtasks", "/Run", "/TN", TASK_NAME], check=False)
    say("gate restarted")


def stop_task() -> None:
    if not IS_WINDOWS:
        return
    run(["schtasks", "/End", "/TN", TASK_NAME], check=False)
    run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], check=False)


def clear_policies() -> None:
    if not IS_WINDOWS:
        return
    import winreg

    from .enforcer import CHROMIUM_VENDORS, FIREFOX_KEY

    def nuke(root, key_path: str) -> None:
        try:
            with winreg.OpenKey(root, key_path, 0, winreg.KEY_ALL_ACCESS) as key:
                while True:
                    try:
                        nuke(root, key_path + "\\" + winreg.EnumKey(key, 0))
                    except OSError:
                        break
            winreg.DeleteKey(root, key_path)
        except OSError:
            pass

    for vendor in CHROMIUM_VENDORS:
        for name in ("ProxyMode", "ProxyPacUrl", "ProxyPacMandatory", "DnsOverHttpsMode",
                     "IncognitoModeAvailability", "BrowserGuestModeEnabled"):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, vendor, 0,
                                    winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, name)
            except OSError:
                pass
        nuke(winreg.HKEY_LOCAL_MACHINE, vendor + r"\URLBlocklist")
    for sub in (r"\Proxy", r"\DNSOverHTTPS", r"\WebsiteFilter\Block", r"\WebsiteFilter"):
        nuke(winreg.HKEY_LOCAL_MACHINE, FIREFOX_KEY + sub)

    suffix = r"\Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    from .enforcer import _user_hives

    for sid in _user_hives():
        try:
            with winreg.OpenKey(winreg.HKEY_USERS, sid + suffix, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, "AutoConfigURL")
        except OSError:
            pass


def clear_hosts() -> None:
    if not IS_WINDOWS:
        return
    path = hosts_path()
    try:
        existing = path.read_text(encoding="utf-8", errors="replace")
        path.write_text(splice_hosts(existing, None), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def cmd_install(args) -> int:
    target = paths().ensure()
    print(f"Installing Portcullis into {target.root}")
    store = Store(target)
    store.bootstrap()
    copy_app(target, resolve_source(target, args.source))
    python = create_venv(target)
    set_pythonpath(target)
    cert = generate_ca(target, python)
    trust_ca(cert)
    Enforcer(target).pac_for(store.ruleset())
    apply_browser_policy(disable_incognito=args.disable_incognito)
    apply_user_proxy()
    harden_acls(target)
    install_task(target, python)
    install_shim(target)
    start_task()
    ruleset = store.ruleset()
    windows = ", ".join(
        f"{w.start // 60:02d}:{w.start % 60:02d}-{w.end // 60:02d}:{w.end % 60:02d}"
        for w in ruleset.schedule.windows
    )
    print(
        "\nDone.\n"
        f"  schedule   {windows}\n"
        f"  blocked    {len(ruleset.blocked)} domains, {len(ruleset.programs)} programs\n"
        f"  library    http://127.0.0.1:8788\n"
        f"  rules      {target.rules}\n"
        f"  log        {target.log_file}\n"
        "\nFrom now on, update from anywhere with:  portcullis update\n"
        "Restart your browsers so they pick up the new proxy policy."
    )
    return 0


def cmd_update(args) -> int:
    """Refresh the installed code snapshot from the checkout and bounce the gate.

    The task runs a *copy* under ``C:\\ProgramData\\Portcullis\\app``, so editing
    the source tree changes nothing until the copy is replaced. Certificates,
    rules, the library, and browser policy are all left alone. The checkout is
    the one remembered at install time unless ``--source`` says otherwise, so
    this works from any directory.
    """
    target = paths()
    if not target.app.exists():
        raise Abort("Portcullis is not installed yet; run 'install' instead.")
    source = resolve_source(target, args.source)
    copy_app(target, source)
    install_shim(target)
    store = Store(target)
    rules, _ = store.raw()
    notes = sync_defaults(rules)
    if notes:
        write_json(target.rules, rules)
        print("rules brought up to date: " + "; ".join(notes))
    Enforcer(target).pac_for(store.ruleset())
    restart_task()
    print(f"Updated from {source.parent}. Hard-refresh http://127.0.0.1:8788 (Ctrl+F5).")
    return 0



def decommission_teardown(target: Paths) -> None:
    """Undo every machine-wide change. Called by the supervisor at maturity."""
    stop_task()
    clear_hosts()
    clear_policies()
    clear_ifeo()
    untrust_ca(target)
    (target.root / "DECOMMISSIONED").write_text(
        "Enforcement removed. Delete this directory to finish, or run\n"
        "  portcullis install\n"
        "to bring the gate back.\n",
        encoding="utf-8",
    )


def cmd_uninstall(args) -> int:
    target = paths()
    store = Store(target)
    state = decommission.status(store)
    if not state["matured"]:
        if state["pending"]:
            raise Abort(
                f"decommission is {decommission.describe(state)}.\n"
                "  Wait it out, or cancel with: portcullis cancel-decommission"
            )
        hours = decommission.delay_hours(store)
        raise Abort(
            "there is no matured decommission request.\n"
            "  File one with:  portcullis decommission\n"
            f"  It takes effect {hours:g} hours later and the gate removes itself.\n"
            "  This delay is the entire point; if you are reading it during focus\n"
            "  hours, that is the mechanism working."
        )
    print("Removing Portcullis (decommission matured)")
    stop_task()
    clear_hosts()
    clear_policies()
    clear_ifeo()
    untrust_ca(target)
    remove_shim(target)
    if args.purge and target.root.exists():
        shutil.rmtree(target.root, ignore_errors=True)
        say("configuration and library deleted")
    print("Done. Restart your browsers.")
    return 0


def cmd_decommission(args) -> int:
    store = Store(paths())
    state = decommission.request(store, args.reason)
    print(f"decommission {decommission.describe(state)}")
    print("The gate keeps working until then. Cancel any time with:")
    print("  portcullis cancel-decommission")
    return 0


def cmd_cancel_decommission(args) -> int:
    decommission.cancel(Store(paths()))
    print("decommission request cancelled")
    return 0


def cmd_status(args) -> int:
    import datetime as dt

    target = paths()
    store = Store(target)
    try:
        ruleset = store.ruleset()
    except Exception as exc:
        print(f"rules unreadable: {exc}")
        return 1
    now = dt.datetime.now()
    focus = ruleset.is_focus(now)
    print(f"gate       {'DOWN' if focus else 'up'}")
    if focus:
        print(f"opens at   {ruleset.open_at(now)}")
    print(f"blocked    {len(ruleset.blocked)} domains, {len(ruleset.programs)} programs")
    print(
        f"library    {len(ruleset.library.videos)} videos, "
        f"{len(ruleset.library.playlists)} playlists "
        f"({len(ruleset.library.playlist_videos)} videos), "
        f"{len(ruleset.library.channels)} channels"
    )
    print(f"exit       {decommission.describe(decommission.status(store))}")
    if IS_WINDOWS:
        result = run(["schtasks", "/Query", "/TN", TASK_NAME], check=False)
        denied = "access is denied" in (result.stdout + result.stderr).lower()
        if result.returncode == 0:
            state = "registered"
        elif denied:
            # A standard user cannot read a SYSTEM task; that is not absence.
            state = "unreadable from this account (run elevated to check)"
        else:
            state = "MISSING"
        print(f"task       {state}")
    return 0


def cmd_reset_rules(args) -> int:
    target = paths().ensure()
    write_json(target.rules, DEFAULT_RULES)
    if args.library:
        write_json(target.library, DEFAULT_LIBRARY)
    print("rules restored to defaults")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="portcullis", description="Install and manage the Portcullis gate"
    )
    parser.add_argument(
        "--no-elevate", action="store_true",
        help="fail instead of asking for Administrator through UAC",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install", help="install and start (elevates)")
    install.add_argument("--disable-incognito", action="store_true",
                         help="also turn off incognito and guest browsing by policy")
    install.add_argument("--source", help="checkout to install from (default: this one)")
    install.set_defaults(func=cmd_install, needs_admin=True)

    update = sub.add_parser(
        "update",
        help="refresh the installed code from the checkout and restart the gate (elevates)",
    )
    update.add_argument("--source", help="checkout to update from (default: the remembered one)")
    update.set_defaults(func=cmd_update, needs_admin=True)

    uninstall = sub.add_parser("uninstall", help="remove everything (elevates)")
    uninstall.add_argument("--purge", action="store_true", help="also delete rules and library")
    uninstall.set_defaults(func=cmd_uninstall, needs_admin=True)

    decom = sub.add_parser(
        "decommission",
        help="file a delayed removal request; the gate removes itself when it matures",
    )
    decom.add_argument("--reason", default="", help="why, for your own log")
    decom.set_defaults(func=cmd_decommission, needs_admin=False)

    sub.add_parser(
        "cancel-decommission", help="withdraw a pending removal request"
    ).set_defaults(func=cmd_cancel_decommission, needs_admin=False)

    sub.add_parser("status", help="show the current gate state").set_defaults(
        func=cmd_status, needs_admin=False
    )

    reset = sub.add_parser("reset-rules", help="restore the default rules (elevates)")
    reset.add_argument("--library", action="store_true", help="also empty the library")
    reset.set_defaults(func=cmd_reset_rules, needs_admin=True)

    raw = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(raw)
    if args.needs_admin and not is_admin():
        if args.no_elevate or not IS_WINDOWS:
            raise Abort("run this from an Administrator terminal.")
        return relaunch_as_admin([a for a in raw if a != "--no-elevate"])
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
