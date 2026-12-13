"""Hold the physical keyboard and pointer (EVIOCGRAB) while an AI session runs.

Runs as its own process: the kernel drops every grab when the process dies, so a
crash, a kill or the SIGALRM backstop always gives input back to the user.
Stdin takes "ping" / "release" lines; stdout reports "locked" / "released".
"""

from __future__ import annotations

import argparse
import json
import os
import select
import signal
import sys
import time
from typing import Any, Callable, TextIO

from evdev import InputDevice, ecodes, list_devices


def is_lockable(caps: dict[int, list]) -> bool:
    """True for keyboards, mice and touchpads; never power/lid/media/gamepad nodes."""
    keys = set(caps.get(ecodes.EV_KEY, []))
    if ecodes.KEY_A in keys and ecodes.KEY_ENTER in keys:
        return True
    if ecodes.REL_X in caps.get(ecodes.EV_REL, []):
        return True
    return ecodes.EV_ABS in caps and ecodes.BTN_TOOL_FINGER in keys


def _emit(out: TextIO, **event: Any) -> None:
    out.write(json.dumps(event) + "\n")
    out.flush()


def _ungrab_all(devices: list) -> None:
    for dev in devices:
        try:
            dev.ungrab()
        except OSError:
            pass


def _grab_idle(devices: list, key_wait_s: float, clock: Callable[[], float]) -> str | None:
    """Grab once no key is down (else the compositor would see it stuck)."""
    deadline = clock() + key_wait_s
    while True:
        if not any(dev.active_keys() for dev in devices):
            try:
                for dev in devices:
                    dev.grab()
            except OSError:
                _ungrab_all(devices)
                return "error"
            if not any(dev.active_keys() for dev in devices):
                return None
            _ungrab_all(devices)
        if clock() >= deadline:
            return "keys_held"
        time.sleep(0.01)


def run_session(
    devices: list,
    cmd_fd: int,
    out: TextIO,
    *,
    max_s: float = 300.0,
    heartbeat_s: float = 5.0,
    key_wait_s: float = 3.0,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Grab `devices` until a release reason occurs; return that reason."""
    live = {dev.fd: dev for dev in devices}
    reason = "error" if not live else _grab_idle(devices, key_wait_s, clock)
    if reason is None:
        _emit(out, event="locked", devices=len(devices))
        try:
            reason = _hold(live, cmd_fd, max_s, heartbeat_s, clock)
        finally:
            _ungrab_all(devices)
    _emit(out, event="released", reason=reason)
    return reason


def _hold(live: dict, cmd_fd: int, max_s: float, heartbeat_s: float, clock: Callable[[], float]) -> str:
    started = last_ping = clock()
    buf = b""
    while True:
        now = clock()
        if now - started >= max_s:
            return "max"
        if now - last_ping >= heartbeat_s:
            return "heartbeat"
        wait = min(max_s - (now - started), heartbeat_s - (now - last_ping))
        ready, _, _ = select.select([cmd_fd, *live], [], [], max(0.0, wait))
        # Keys first: an Esc that arrives together with a command still counts.
        for fd in [f for f in ready if f != cmd_fd]:
            try:
                for ev in live[fd].read():
                    if ev.type == ecodes.EV_KEY and ev.code == ecodes.KEY_ESC and ev.value == 1:
                        return "esc"
            except BlockingIOError:
                pass
            except OSError:
                del live[fd]  # unplugged mid-session
        if cmd_fd in ready:
            chunk = os.read(cmd_fd, 1024)
            if not chunk:
                return "eof"
            *lines, buf = (buf + chunk).split(b"\n")
            if b"release" in lines:
                return "command"
            if b"ping" in lines:
                last_ping = clock()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-s", type=float, default=300.0)
    ap.add_argument("--heartbeat-s", type=float, default=5.0)
    args = ap.parse_args()
    # Backstop: no handler, so a stuck loop dies and the kernel frees the devices.
    signal.alarm(int(args.max_s) + 5)
    devices = []
    for path in list_devices():
        try:
            dev = InputDevice(path)
            if is_lockable(dev.capabilities()):
                devices.append(dev)
            else:
                dev.close()
        except OSError:
            continue
    run_session(devices, sys.stdin.fileno(), sys.stdout, max_s=args.max_s, heartbeat_s=args.heartbeat_s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
