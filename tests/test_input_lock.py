"""Tests for the daemon-side input lock controller (grab process faked)."""

import json
import queue
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bluecursor.input_lock import InputLock


class FakeProc:
    def __init__(self, first=None):
        self.written = []
        self.killed = False
        self.hang = False
        self._out = queue.Queue()
        self.stdin = self
        self.stdout = iter(self._out.get, None)
        self.emit(first or {"event": "locked", "devices": 2})

    def write(self, text):
        self.written.append(text)
        if text == "release\n" and not self.hang:
            self.emit({"event": "released", "reason": "command"})
            self._out.put(None)

    def flush(self):
        pass

    def emit(self, event):
        self._out.put(json.dumps(event) + "\n")

    def wait(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired("grab", timeout)
        return 0

    def kill(self):
        self.killed = True
        self._out.put(None)


def wait_until(check, timeout=2.0):
    end = time.monotonic() + timeout
    while not check():
        if time.monotonic() > end:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


class TestInputLock(unittest.TestCase):
    def setUp(self):
        self.procs = []
        self.seen = []
        self.now = [0.0]
        self.lock = InputLock(self.spawn, self.seen.append, clock=lambda: self.now[0])

    def spawn(self):
        self.procs.append(FakeProc())
        return self.procs[-1]

    def test_acquire_is_reused_while_held(self):
        self.assertTrue(self.lock.acquire())
        self.assertTrue(self.lock.acquire())
        self.assertEqual(len(self.procs), 1)

    def test_tick_pings_and_idle_releases(self):
        self.assertTrue(self.lock.acquire())
        self.lock.tick()
        self.assertIn("ping\n", self.procs[0].written)
        self.now[0] += 31
        self.lock.tick()
        self.assertIn("release\n", self.procs[0].written)
        self.assertFalse(self.lock.held)
        self.assertEqual(self.seen, [])

    def test_busy_command_is_not_idle(self):
        self.lock.acquire()
        with self.lock.busy():
            self.now[0] += 31
            self.lock.tick()
            self.assertTrue(self.lock.held)
        self.lock.tick()
        self.assertTrue(self.lock.held)

    def test_esc_event_reaches_callback(self):
        self.lock.acquire()
        self.procs[0].emit({"event": "released", "reason": "esc"})
        wait_until(lambda: self.seen == ["esc"])
        self.assertFalse(self.lock.held)

    def test_refused_grab_returns_false(self):
        lock = InputLock(lambda: FakeProc({"event": "released", "reason": "keys_held"}), self.seen.append)
        self.assertFalse(lock.acquire())
        self.assertFalse(lock.held)
        self.assertEqual(self.seen, [])

    def test_a_watching_helper_counts_as_running(self):
        lock = InputLock(lambda: FakeProc({"event": "watching", "devices": 2}), self.seen.append, grabs=False)
        self.assertTrue(lock.acquire())
        self.assertTrue(lock.held)
        lock.release()

    def test_spawn_failure_returns_false(self):
        def broken():
            raise OSError("no python")

        self.assertFalse(InputLock(broken, self.seen.append).acquire())

    def test_stuck_process_is_killed_on_release(self):
        self.lock.acquire()
        self.procs[0].hang = True
        self.lock.release()
        self.assertTrue(self.procs[0].killed)


if __name__ == "__main__":
    unittest.main()
