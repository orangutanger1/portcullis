"""Long-running process: owns the proxy, the web service and the enforcement loop."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import logging.handlers
import sys
import threading
import time

from . import decommission
from . import server as web
from .addon import Portcullis
from .config import PROXY_PORT, SERVER_PORT, Paths, Store, paths
from .enforcer import Enforcer

LOG = logging.getLogger("portcullis")
ENFORCE_INTERVAL = 5.0


def configure_logging(paths_: Paths, verbose: bool = False) -> None:
    paths_.ensure()
    LOG.setLevel(logging.DEBUG if verbose else logging.INFO)
    LOG.handlers.clear()
    file_handler = logging.handlers.RotatingFileHandler(
        paths_.log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    LOG.addHandler(file_handler)
    if verbose:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
        LOG.addHandler(stream)


def enforcement_loop(
    store: Store, enforcer: Enforcer, stop: threading.Event, on_decommission=None
) -> None:
    last_focus: bool | None = None
    while not stop.is_set():
        try:
            state = decommission.status(store)
            if state["matured"]:
                LOG.info("decommission request matured; removing enforcement")
                if on_decommission is not None:
                    on_decommission()
                return
            ruleset = store.ruleset()
            applied = enforcer.apply(ruleset, dt.datetime.now())
            if applied["focus"] != last_focus:
                last_focus = applied["focus"]
                LOG.info(
                    "gate %s%s",
                    "down" if applied["focus"] else "up",
                    f", opens at {applied['open_at']}" if applied["open_at"] else "",
                )
            for pid, image, rule in applied["killed"]:
                LOG.info("closed %s (pid %d) via rule %s", image, pid, rule)
        except Exception:  # keep the loop alive; a bad edit must not disarm us
            LOG.exception("enforcement pass failed")
        stop.wait(ENFORCE_INTERVAL)


async def run_proxy(store: Store, paths_: Paths, port: int, ready=None, clock=None) -> int:
    from mitmproxy.options import Options
    from mitmproxy.tools.dump import DumpMaster

    options = Options(
        listen_host="127.0.0.1",
        listen_port=port,
        confdir=str(paths_.certs),
        # We only ever see domains the PAC file routes here, and we must not
        # weaken verification against the real upstream.
        ssl_insecure=False,
    )
    master = DumpMaster(options, with_termlog=False, with_dumper=False)
    master.addons.add(Portcullis(store, clock))
    LOG.info("proxy listening on 127.0.0.1:%d", port)
    if ready is not None:
        ready(master)
    await master.run()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portcullis", description="Distraction gate supervisor")
    parser.add_argument("--verbose", action="store_true", help="also log to stderr")
    parser.add_argument("--proxy-port", type=int, default=PROXY_PORT)
    parser.add_argument("--web-port", type=int, default=SERVER_PORT)
    parser.add_argument("--no-enforce", action="store_true",
                        help="skip host/registry changes (development)")
    args = parser.parse_args(argv)

    paths_ = paths()
    configure_logging(paths_, args.verbose)
    store = Store(paths_)
    store.bootstrap()
    enforcer = Enforcer(paths_)

    try:
        store.ruleset()
    except Exception:
        LOG.exception("rules.json is unusable; refusing to start with no policy")
        return 2

    server, _ = web.serve_in_thread(store, enforcer, port=args.web_port)
    LOG.info("web service on http://127.0.0.1:%d", args.web_port)

    stop = threading.Event()
    finished = threading.Event()

    def decommission_now() -> None:
        """Matured request: undo everything we are allowed to undo, then stop."""
        from .install import decommission_teardown

        try:
            decommission_teardown(paths_)
            LOG.info("enforcement removed; supervisor exiting")
        except Exception:
            LOG.exception("decommission teardown failed")
        finished.set()
        stop.set()

    if not args.no_enforce:
        threading.Thread(
            target=enforcement_loop, args=(store, enforcer, stop, decommission_now),
            name="portcullis-enforce", daemon=True,
        ).start()
    else:
        enforcer.pac_for(store.ruleset())

    holder: dict = {}

    def watch_for_exit() -> None:
        finished.wait()
        master = holder.get("master")
        if master is not None:
            master.event_loop.call_soon_threadsafe(master.shutdown)

    threading.Thread(target=watch_for_exit, name="portcullis-exit", daemon=True).start()

    try:
        asyncio.run(
            run_proxy(
                store, paths_, args.proxy_port,
                ready=lambda master: holder.__setitem__("master", master),
            )
        )
        # A clean stop is either a decommission or a deliberate shutdown; only a
        # crash should ask Task Scheduler for a restart.
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        LOG.exception("proxy died")
        # Non-zero exit tells Task Scheduler to restart us. Until it does, the
        # PAC still points here, so the gray and blocked domains stay unreachable.
        time.sleep(1)
        return 1
    finally:
        stop.set()
        finished.set()
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
