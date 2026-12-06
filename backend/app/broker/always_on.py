"""Keep the Paper execution runner running without a manual Start.

The owner asked for the Paper bot to start on its own and never stay stopped:
after a container restart, a crashed loop thread or a broker outage, the
supervisor starts it again. It only ever starts a Paper account; a live account
is never auto-started. Set QUANT_ALWAYS_ON=0 to turn this off (local dev, tests).
"""
from __future__ import annotations

import os
import threading
import urllib.request

CHECK_SECONDS = 60.0
KEEPALIVE_SECONDS = 600.0


def enabled() -> bool:
    return os.getenv("QUANT_ALWAYS_ON", "1").strip().lower() not in {"0", "false", "no", "off"}


def _loop_alive(runner) -> bool:
    thread = getattr(runner, "_loop_thread", None)
    return bool(runner.is_running and thread is not None and thread.is_alive())


def ensure_running(runner) -> str:
    """Start the runner if it is not running. Returns what happened."""
    if _loop_alive(runner):
        return "running"
    if runner.is_running:
        # Flag says running but the loop thread is gone: reset so start() can relaunch.
        runner.is_running = False
    runner.init_alpaca_adapter()
    connection = getattr(runner, "_broker_connection", {}) or {}
    if not connection.get("connected"):
        return "broker_unavailable"
    if not connection.get("is_paper"):
        runner.add_log("[Always-on] Account is not Paper; automatic start refused.")
        return "not_paper"
    runner.add_log("[Always-on] Runner was not running; starting automatically.")
    return "started" if runner.start() else "start_failed"


def _keepalive_url() -> str | None:
    host = os.getenv("SPACE_HOST", "").strip()
    return f"https://{host}/api/runtime/capabilities" if host else None


def start_supervisor(runner) -> threading.Thread | None:
    if not enabled():
        return None
    stop_event = threading.Event()

    def supervise():
        since_ping = KEEPALIVE_SECONDS
        while not stop_event.is_set():
            try:
                ensure_running(runner)
            except Exception as exc:  # never let the supervisor die
                try:
                    runner.add_log(f"[Always-on] Automatic start failed: {exc}")
                except Exception:
                    pass
            since_ping += CHECK_SECONDS
            url = _keepalive_url()
            if url and since_ping >= KEEPALIVE_SECONDS:
                since_ping = 0.0
                try:  # outside traffic keeps the Space from sleeping when nobody visits
                    urllib.request.urlopen(url, timeout=20).read(1)
                except Exception:
                    pass
            stop_event.wait(CHECK_SECONDS)

    thread = threading.Thread(target=supervise, name="quant-ai-always-on", daemon=True)
    thread.stop_event = stop_event
    thread.start()
    return thread
