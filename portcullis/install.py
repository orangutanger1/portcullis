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
from .config import DEFAULT_LIBRARY, DEFAULT_RULES, Paths, Store, paths, write_json
from .enforcer import (
    IS_WINDOWS,
    Enforcer,
    apply_browser_policy,
    apply_hosts,
    apply_user_proxy,
    hosts_path,
    splice_hosts,
)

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


def copy_app(target: Paths) -> None:
    source = Path(__file__).resolve().parent
    destination = target.app / "portcullis"
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(
        source, destination,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    say(f"code installed to {destination}")


def create_venv(target: Paths) -> Path:
    venv_dir = target.root / "venv"
    if not target.venv_python.exists():
        run([sys.executable, "-m", "venv", str(venv_dir)])
    python = venv_dir / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    run([str(python), "-m", "pip", "install", "--quiet", "--upgrade", "pip"], check=False)
    run([str(python), "-m", "pip", "install", "--quiet", "mitmproxy"])
    say("runtime environment ready")
    return python


def generate_ca(target: Paths) -> Path:
    from mitmproxy.certs import CertStore

    target.certs.mkdir(parents=True, exist_ok=True)
    CertStore.from_store(path=target.certs, basename="mitmproxy", key_size=2048)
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


def start_task() -> None:
    if not IS_WINDOWS:
        return
    run(["schtasks", "/Run", "/TN", TASK_NAME], check=False)
    say("gate running")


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
    if not is_admin():
        raise Abort("run this from an Administrator terminal.")
    target = paths().ensure()
    print(f"Installing Portcullis into {target.root}")
    store = Store(target)
    store.bootstrap()
    copy_app(target)
    python = create_venv(target)
    set_pythonpath(target)
    cert = generate_ca(target)
    trust_ca(cert)
    Enforcer(target).pac_for(store.ruleset())
    apply_browser_policy(disable_incognito=args.disable_incognito)
    apply_user_proxy()
    harden_acls(target)
    install_task(target, python)
    start_task()
    ruleset = store.ruleset()
    windows = ", ".join(
        f"{w.start // 60:02d}:{w.start % 60:02d}-{w.end // 60:02d}:{w.end % 60:02d}"
        for w in ruleset.schedule.windows
    )
    print(
        "\nDone.\n"
        f"  schedule   {windows}\n"
        f"  blocked    {len(ruleset.blocked)} domains\n"
        f"  library    http://127.0.0.1:8788\n"
        f"  rules      {target.rules}\n"
        f"  log        {target.log_file}\n"
        "\nRestart your browsers so they pick up the new proxy policy."
    )
    return 0


def decommission_teardown(target: Paths) -> None:
    """Undo every machine-wide change. Called by the supervisor at maturity."""
    stop_task()
    clear_hosts()
    clear_policies()
    untrust_ca(target)
    (target.root / "DECOMMISSIONED").write_text(
        "Enforcement removed. Delete this directory to finish, or run\n"
        "  python -m portcullis.install install\n"
        "to bring the gate back.\n",
        encoding="utf-8",
    )


def cmd_uninstall(args) -> int:
    if not is_admin():
        raise Abort("run this from an Administrator terminal.")
    target = paths()
    store = Store(target)
    state = decommission.status(store)
    if not state["matured"]:
        if state["pending"]:
            raise Abort(
                f"decommission is {decommission.describe(state)}.\n"
                "  Wait it out, or cancel with: portcullis.install cancel-decommission"
            )
        hours = decommission.delay_hours(store)
        raise Abort(
            "there is no matured decommission request.\n"
            f"  File one with:  python -m portcullis.install decommission\n"
            f"  It takes effect {hours:g} hours later and the gate removes itself.\n"
            "  This delay is the entire point; if you are reading it during focus\n"
            "  hours, that is the mechanism working."
        )
    print("Removing Portcullis (decommission matured)")
    stop_task()
    clear_hosts()
    clear_policies()
    untrust_ca(target)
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
    print("  python -m portcullis.install cancel-decommission")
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
    print(f"blocked    {len(ruleset.blocked)} domains")
    print(
        f"library    {len(ruleset.library.videos)} videos, "
        f"{len(ruleset.library.playlists)} playlists "
        f"({len(ruleset.library.playlist_videos)} videos), "
        f"{len(ruleset.library.channels)} channels"
    )
    print(f"exit       {decommission.describe(decommission.status(store))}")
    if IS_WINDOWS:
        result = run(["schtasks", "/Query", "/TN", TASK_NAME], check=False)
        state = "registered" if result.returncode == 0 else "MISSING"
        print(f"task       {state}")
    return 0


def cmd_reset_rules(args) -> int:
    if not is_admin():
        raise Abort("run this from an Administrator terminal.")
    target = paths().ensure()
    write_json(target.rules, DEFAULT_RULES)
    if args.library:
        write_json(target.library, DEFAULT_LIBRARY)
    print("rules restored to defaults")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="portcullis-admin", description="Install and manage the Portcullis gate"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install", help="install and start (needs Administrator)")
    install.add_argument("--disable-incognito", action="store_true",
                         help="also turn off incognito and guest browsing by policy")
    install.set_defaults(func=cmd_install)

    uninstall = sub.add_parser("uninstall", help="remove everything (needs Administrator)")
    uninstall.add_argument("--purge", action="store_true", help="also delete rules and library")
    uninstall.set_defaults(func=cmd_uninstall)

    decom = sub.add_parser(
        "decommission",
        help="file a delayed removal request; the gate removes itself when it matures",
    )
    decom.add_argument("--reason", default="", help="why, for your own log")
    decom.set_defaults(func=cmd_decommission)

    sub.add_parser(
        "cancel-decommission", help="withdraw a pending removal request"
    ).set_defaults(func=cmd_cancel_decommission)

    sub.add_parser("status", help="show the current gate state").set_defaults(func=cmd_status)

    reset = sub.add_parser("reset-rules", help="restore the default rules")
    reset.add_argument("--library", action="store_true", help="also empty the library")
    reset.set_defaults(func=cmd_reset_rules)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
