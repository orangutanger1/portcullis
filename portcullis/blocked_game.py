"""What Windows runs instead of a blocked game.

Registered as the ``Debugger`` for a blocked image name, so the original command
line arrives as our argv and the program itself never starts. Says why, briefly,
and exits. Deliberately dependency-free and fast: it runs on the user's desktop,
inside whatever launcher tried to start the game.
"""

from __future__ import annotations

import datetime as dt
import os
import sys

from .config import Store, paths

MB_OK = 0x00000000
MB_ICONWARNING = 0x00000030
MB_SETFOREGROUND = 0x00010000
MB_TOPMOST = 0x00040000


def message(argv: list[str], now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now()
    name = argv[0].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] if argv else "That program"
    try:
        opens_at = Store(paths()).ruleset().open_at(now)
    except Exception:
        opens_at = None
    when = f"It opens again at {opens_at}." if opens_at else "It is closed right now."
    return f"{name} is closed during focus hours.\n\n{when}"


def main(argv: list[str] | None = None) -> int:
    text = message(argv if argv is not None else sys.argv[1:])
    if os.name == "nt":
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None, text, "Portcullis", MB_OK | MB_ICONWARNING | MB_SETFOREGROUND | MB_TOPMOST
        )
    else:
        print(text, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
