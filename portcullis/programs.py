"""Windows-side enforcement for installed programs.

The browser layers only ever see traffic. A game that is already on the disk
never asks the network for permission to start, so it needs its own gate, and
that gate has two halves:

* **Pre-launch.** Image File Execution Options gives every executable name a
  ``Debugger`` value; Windows starts *that* instead of the program. Pointing it
  at :mod:`portcullis.blocked_game` means the game never runs at all, and --
  like the hosts file -- it keeps working with Portcullis dead. Only file names
  can be hooked this way, because that is what the key is named after.
* **Post-launch.** A reaper pass over the process table catches everything the
  name hook cannot: portable copies, renamed executables, whole install
  directories, and anything that was already running when the gate came down.

Both halves are idempotent and safe on a five-second loop. On non-Windows hosts
they are inert so the module stays importable for tests.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import os

from .rules import Ruleset

IS_WINDOWS = os.name == "nt"

IFEO_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options"

#: Written alongside ``Debugger`` so teardown can tell our hooks apart from a
#: real debugger someone else registered. We never touch a key without it.
MARKER_VALUE = "PortcullisManaged"

#: Killing these breaks the machine, not a habit.
PROTECTED = frozenset({"system", "system idle process", "csrss.exe", "wininit.exe",
                       "winlogon.exe", "services.exe", "lsass.exe", "smss.exe",
                       "explorer.exe", "svchost.exe"})


# --------------------------------------------------------------------------- #
# Image File Execution Options
# --------------------------------------------------------------------------- #


def debugger_command(python: str | os.PathLike[str] | None = None) -> str:
    """The command Windows runs in place of a blocked program.

    Windows appends the original command line, so the stub receives the path of
    whatever was launched and can name it in the refusal.
    """
    import sys

    exe = str(python) if python else sys.executable
    windowless = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(windowless):
        exe = windowless
    return f'"{exe}" -m portcullis.blocked_game'


def _managed_names() -> list[str]:
    """Every image name we currently have hooked."""
    import winreg

    found: list[str] = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, IFEO_KEY) as root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(root, name) as key:
                        winreg.QueryValueEx(key, MARKER_VALUE)
                except OSError:
                    continue
                found.append(name.lower())
    except OSError:
        return []
    return found


def apply_ifeo(names, command: str | None = None) -> bool:
    """Hook exactly ``names`` and unhook anything of ours that is not listed.

    Returns True when the registry changed.
    """
    if not IS_WINDOWS:
        return False
    import winreg

    wanted = {n.lower() for n in names if n and "/" not in n and "\\" not in n}
    # A glob cannot be hooked: the key is an exact image name.
    wanted = {n for n in wanted if not any(c in n for c in "*?[")}
    command = command or debugger_command()
    changed = False

    for stale in set(_managed_names()) - wanted:
        try:
            winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, IFEO_KEY + "\\" + stale)
            changed = True
        except OSError:
            pass

    for name in sorted(wanted):
        path = IFEO_KEY + "\\" + name
        try:
            with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, path, 0,
                                    winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
                try:
                    existing, _ = winreg.QueryValueEx(key, "Debugger")
                except OSError:
                    existing = None
                try:
                    winreg.QueryValueEx(key, MARKER_VALUE)
                    ours = True
                except OSError:
                    ours = False
                if existing is not None and not ours and existing != command:
                    # Someone else registered a real debugger here; leave it.
                    continue
                if existing != command:
                    winreg.SetValueEx(key, "Debugger", 0, winreg.REG_SZ, command)
                    changed = True
                if not ours:
                    winreg.SetValueEx(key, MARKER_VALUE, 0, winreg.REG_DWORD, 1)
        except OSError:
            continue
    return changed


def clear_ifeo() -> None:
    """Remove every hook we own. Used by decommission and uninstall."""
    if not IS_WINDOWS:
        return
    import winreg

    for name in _managed_names():
        try:
            winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, IFEO_KEY + "\\" + name)
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# process table
# --------------------------------------------------------------------------- #

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _image_path(k32, pid: int, fallback: str) -> str:
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return fallback
    try:
        size = ctypes.c_ulong(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
    finally:
        k32.CloseHandle(handle)
    return fallback


def running_processes() -> list[tuple[int, str]]:
    """``(pid, image)`` for every visible process; image is a full path when
    readable and the bare executable name when it is not."""
    if not IS_WINDOWS:
        return []
    k32 = _kernel32()
    snapshot = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == _INVALID_HANDLE:
        return []
    out: list[tuple[int, str]] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            pid = int(entry.th32ProcessID)
            name = entry.szExeFile
            if pid > 4:
                out.append((pid, _image_path(k32, pid, name)))
            more = k32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snapshot)
    return out


def terminate(pid: int) -> bool:
    if not IS_WINDOWS:
        return False
    k32 = _kernel32()
    handle = k32.OpenProcess(_PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    try:
        return bool(k32.TerminateProcess(handle, 1))
    finally:
        k32.CloseHandle(handle)


# --------------------------------------------------------------------------- #
# policy application
# --------------------------------------------------------------------------- #


def doomed(ruleset: Ruleset, processes, now: dt.datetime, self_pid: int | None = None):
    """Pure: which of ``processes`` the ruleset closes right now.

    Split out from :func:`reap` so the decision is testable without a process
    table, and so the protected-image list is enforced in one place.
    """
    self_pid = os.getpid() if self_pid is None else self_pid
    for pid, image in processes:
        if pid == self_pid or pid <= 4:
            continue
        if image.replace("\\", "/").rsplit("/", 1)[-1].lower() in PROTECTED:
            continue
        rule = ruleset.program_blocked(image, now)
        if rule is not None:
            yield pid, image, rule


def reap(ruleset: Ruleset, now: dt.datetime) -> list[tuple[int, str, str]]:
    """Kill everything the ruleset closes. Returns what was actually killed."""
    if not IS_WINDOWS or not ruleset.programs:
        return []
    killed = []
    for pid, image, rule in doomed(ruleset, running_processes(), now):
        if terminate(pid):
            killed.append((pid, image, rule))
    return killed
