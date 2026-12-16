"""Listen for Esc while an AI session runs, holding the input too if asked.

With `--watch` (the default for the daemon) devices are only read, so the user
keeps them. Without it they are held (EVIOCGRAB). Runs as its own process: the kernel drops every grab when the process dies, so a
crash, a kill or the SIGALRM backstop always gives input back to the user.
Stdin takes "ping" / "release" lines; stdout reports "locked" or "watching", then "released".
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
    scan: Callable[[set], list] | None = None,
    scan_s: float = 1.0,
    grab: bool = True,
) -> str:
    """Grab (or only read) `devices` until a release reason occurs; return that reason.

    `scan(known_paths)` returns lockable devices that appeared since; they are
    grabbed too, so nothing works while the screen says input is locked.
    """
    devices = list(devices)
    live = {dev.fd: dev for dev in devices}
    if not live:
        reason = "error"
    else:
        reason = _grab_idle(devices, key_wait_s, clock) if grab else None
    if reason is None:
        _emit(out, event="locked" if grab else "watching", devices=len(devices))
        try:
            reason = _hold(devices, live, cmd_fd, max_s, heartbeat_s, clock, scan, scan_s, grab)
        finally:
            _ungrab_all(devices)
    _emit(out, event="released", reason=reason)
    return reason


def _hold(
    devices: list,
    live: dict,
    cmd_fd: int,
    max_s: float,
    heartbeat_s: float,
    clock: Callable[[], float],
    scan: Callable[[set], list] | None,
    scan_s: float,
    grab: bool,
) -> str:
    started = last_ping = last_scan = clock()
    pending: list = []  # appeared, waiting for their keys to be up
    buf = b""
    while True:
        now = clock()
        if now - started >= max_s:
            return "max"
        if now - last_ping >= heartbeat_s:
            return "heartbeat"
        if scan and now - last_scan >= scan_s:
            last_scan = now
            known = {getattr(d, "path", None) for d in [*live.values(), *pending]}
            pending += scan(known)
        for dev in list(pending):
            try:
                if grab:
                    if dev.active_keys():
                        continue
                    devices.append(dev)  # listed first so it is always ungrabbed
                    dev.grab()
            except OSError:
                return "error"
            live[dev.fd] = dev
            pending.remove(dev)
        wait = min(max_s - (now - started), heartbeat_s - (now - last_ping))
        if scan:
            wait = min(wait, scan_s)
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


def _device_scanner() -> Callable[[set], list]:
    """Lockable devices not in `known`; other nodes are remembered and skipped."""
    ignored: set[tuple[str, int]] = set()

    def scan(known: set) -> list:
        found = []
        for path in list_devices():
            try:
                stamp = (path, os.stat(path).st_ctime_ns)  # paths get reused
                if path in known or stamp in ignored:
                    continue
                dev = InputDevice(path)
                if is_lockable(dev.capabilities()):
                    found.append(dev)
                else:
                    ignored.add(stamp)
                    dev.close()
            except OSError:
                continue
        return found

    return scan


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-s", type=float, default=300.0)
    ap.add_argument("--heartbeat-s", type=float, default=5.0)
    ap.add_argument("--watch", action="store_true", help="only listen for Esc, never hold input")
    args = ap.parse_args()
    # Backstop: no handler, so a stuck loop dies and the kernel frees the devices.
    signal.alarm(int(args.max_s) + 5)
    scan = _device_scanner()
    run_session(
        scan(set()), sys.stdin.fileno(), sys.stdout, max_s=args.max_s, heartbeat_s=args.heartbeat_s,
        scan=scan, grab=not args.watch,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
