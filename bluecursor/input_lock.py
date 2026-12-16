"""Daemon side of the Esc watcher and optional input lock: drives `bluecursor.grab`."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
IDLE_RELEASE_SEC = 30.0
# Watching holds nothing, so Esc stays heard through long pauses and has no time cap.
WATCH_IDLE_SEC = 300.0
WATCH_MAX_S = 86400
# Reasons the daemon has to react to; "command"/"eof" are our own doing.
CALLBACK_REASONS = frozenset({"esc", "max", "heartbeat"})


def default_spawn(grab: bool) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{PROJECT_ROOT}:{env.get('PYTHONPATH', '')}".rstrip(":")
    cmd = [sys.executable, "-m", "bluecursor.grab"]
    if not grab:
        cmd += ["--watch", "--max-s", str(WATCH_MAX_S)]
    elif env.get("BLUECURSOR_LOCK_MAX_S"):
        cmd += ["--max-s", env["BLUECURSOR_LOCK_MAX_S"]]
    return subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


class InputLock:
    def __init__(
        self,
        spawn: Callable[[], Any],
        on_released: Callable[[str], None],
        idle_s: float = IDLE_RELEASE_SEC,
        clock: Callable[[], float] = time.monotonic,
        grabs: bool = True,
    ) -> None:
        self.grabs = grabs  # False: the helper only listens for Esc
        self._spawn = spawn
        self._on_released = on_released
        self._idle_s = idle_s
        self._clock = clock
        self._mutex = threading.Lock()  # field swaps only, never held while waiting
        self._proc: Any = None
        self._held = False
        self._busy = 0
        self._last_touch = 0.0

    @property
    def held(self) -> bool:
        return self._held

    def acquire(self, timeout_s: float = 4.0) -> bool:
        self._last_touch = self._clock()
        if self._held:
            return True
        self.release()
        try:
            proc = self._spawn()
        except OSError:
            return False
        answered = threading.Event()
        with self._mutex:
            self._proc = proc
        threading.Thread(target=self._read, args=(proc, answered), daemon=True).start()
        answered.wait(timeout_s)
        if not self._held:
            self.release()
        return self._held

    def release(self) -> None:
        with self._mutex:
            proc, self._proc = self._proc, None
            self._held = False
        if proc is None:
            return
        self._send(proc, "release")
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()  # the kernel drops the grab with the process

    def tick(self) -> None:
        """Call from the daemon main loop: heartbeat while alive, release when idle."""
        proc = self._proc
        if proc is None or not self._held:
            return
        if not self._busy and self._clock() - self._last_touch > self._idle_s:
            self.release()
        elif not self._send(proc, "ping"):
            self.release()

    @contextlib.contextmanager
    def busy(self) -> Iterator[None]:
        self._busy += 1
        try:
            yield
        finally:
            self._busy -= 1
            self._last_touch = self._clock()

    def _send(self, proc: Any, line: str) -> bool:
        try:
            proc.stdin.write(line + "\n")
            proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _read(self, proc: Any, answered: threading.Event) -> None:
        try:
            for raw in proc.stdout:
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                try:
                    # The daemon hears the reason before the lock reads as free,
                    # so no command can re-grab between an Esc and its handling.
                    if event.get("reason") in CALLBACK_REASONS:
                        self._on_released(event["reason"])
                finally:
                    with self._mutex:
                        if proc is self._proc:
                            self._held = event.get("event") in ("locked", "watching")
                    answered.set()
        finally:
            with self._mutex:
                if proc is self._proc:
                    self._held = False
            answered.set()
            with contextlib.suppress(Exception):
                proc.wait(timeout=1.0)
