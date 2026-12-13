"""Regressions for the whole-branch review findings."""

import contextlib
import io
import os
import signal
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from evdev import ecodes as e
from helpers import make_daemon
from test_grab import KEYBOARD, FakeDevice

from bluecursor import client as client_mod
from bluecursor import daemon as daemon_mod
from bluecursor import hyprland_bridge
from bluecursor.grab import run_session
from bluecursor.input_lock import InputLock
from bluecursor.permissions import app_at
from test_input_lock import FakeProc, wait_until


@contextlib.contextmanager
def must_finish(seconds=2):
    def boom(*_a):
        raise AssertionError("deadlocked")

    old = signal.signal(signal.SIGALRM, boom)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


class TestNoFreeze(unittest.TestCase):
    def test_idle_release_on_the_gtk_thread_does_not_deadlock(self):
        d, lock = make_daemon()
        d.handle_command({"cmd": "start"})
        del d._run_on_gtk  # the real one; this test runs on the main (GTK) thread
        lock.tick = lock.release
        with mock.patch.object(daemon_mod.GLib, "idle_add"), must_finish():
            d._tick_lock()
        d.overlay.set_lock_hint.assert_called_with("Kontrol geçici olarak sende")

    def test_ping_and_status_answer_while_a_command_is_busy(self):
        d, _ = make_daemon()
        with d._action_lock:
            for cmd in ("ping", "status"):
                out = []
                t = threading.Thread(target=lambda: out.append(d.handle_command({"cmd": cmd})), daemon=True)
                t.start()
                t.join(1.0)
                self.assertTrue(out and out[0]["ok"], cmd)

    def test_only_one_daemon_can_own_the_runtime_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = daemon_mod.acquire_instance_lock(Path(tmp) / "daemon.lock")
            self.assertIsNotNone(first)
            self.assertIsNone(daemon_mod.acquire_instance_lock(Path(tmp) / "daemon.lock"))
            first.close()

    def test_a_busy_daemon_is_not_a_dead_daemon(self):
        c = client_mod.BlueCursorClient()
        with mock.patch.object(client_mod, "SOCKET_PATH", Path("/dev/null")):
            with mock.patch.object(c, "_raw_request", side_effect=TimeoutError):
                self.assertTrue(c._can_ping())
            with mock.patch.object(c, "_raw_request", side_effect=ConnectionRefusedError):
                self.assertFalse(c._can_ping())

    def test_cli_waits_long_enough_for_a_question(self):
        seen = {}

        def fake_request(_self, payload, timeout=None):
            seen[payload["cmd"]] = timeout
            return {"ok": True}

        with mock.patch.object(client_mod.BlueCursorClient, "request", fake_request), \
             mock.patch.object(sys, "stdout", io.StringIO()):
            client_mod.main(["type", "x"])
            client_mod.main(["batch", "[]"])
        self.assertEqual(seen, {"type": 90.0, "batch": 180.0})


class TestRightApp(unittest.TestCase):
    def test_off_screen_windows_are_never_hit(self):
        def win(addr, cls, ws, **extra):
            return {"address": addr, "mapped": True, "hidden": False, "visible": True, "at": [0, 0],
                    "size": [800, 600], "class": cls, "workspace": {"name": ws}, **extra}

        answers = {
            "clients": [
                win("1", "kate", "1", focusHistoryID=0),
                win("2", "mpv", "2", fullscreen=2, focusHistoryID=1),
                win("3", "discord", "special:communication", floating=True, focusHistoryID=2),
            ],
            "activewindow": {"address": "1"},
            "monitors": [{"activeWorkspace": {"name": "1"}, "specialWorkspace": {"name": ""}}],
        }
        with mock.patch.object(hyprland_bridge, "hypr_ipc_json", side_effect=lambda c, **k: answers[c]):
            bridge = hyprland_bridge.HyprlandBridge(on_user_cursor=lambda *_a: None)
            self.assertEqual(app_at(bridge.list_windows(), 50, 50), "kate")
            answers["monitors"][0]["specialWorkspace"] = {"name": "special:communication"}
            self.assertEqual(app_at(bridge.list_windows(), 50, 50), "discord")

    def test_shell_surfaces_marked_off_screen_are_skipped(self):
        base = {"x": 0, "y": 0, "w": 100, "h": 100}
        desktop = {**base, "cls": "plasmashell", "on_screen": False, "focus_rank": 0}
        app = {**base, "cls": "konsole", "focus_rank": 2}
        self.assertEqual(app_at([desktop, app], 5, 5), "konsole")


class TestLockTellsTheTruth(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = make_daemon()

    def test_denial_leaves_the_user_in_control(self):
        self.d._dialog.answer = False
        res = self.d.handle_command({"cmd": "type", "text": "x"})
        self.assertFalse(self.lock.held)
        self.assertFalse(res["input_locked"])
        self.d.overlay.set_lock_hint.assert_called_with("Kontrol sende")

    def test_silent_commands_still_show_the_sign(self):
        self.d.handle_command({"cmd": "click", "x": 1, "y": 1, "silent": True})
        self.assertTrue(self.lock.held)
        self.assertTrue(self.d.overlay.state.active)

    def test_a_lock_that_drops_on_its_own_changes_the_sign(self):
        self.d.handle_command({"cmd": "start"})
        self.lock.held = False  # heartbeat, crash or backstop: nobody asked the daemon
        self.d._tick_lock()
        self.d.overlay.set_lock_hint.assert_called_with("Kontrol geçici olarak sende")

    def test_input_locked_is_the_state_at_the_end(self):
        def drop(*_a, **_k):
            self.lock.held = False
            return {"ok": True}

        self.d.driver.type_text.side_effect = drop
        self.assertFalse(self.d.handle_command({"cmd": "type", "text": "x"})["input_locked"])

    def test_esc_while_grabbing_leaves_nothing_grabbed(self):
        def acquire(timeout_s=4.0):
            self.d._interrupted_until = self.d._clock() + 30
            self.lock.held = True
            return True

        self.lock.acquire = acquire
        res = self.d.handle_command({"cmd": "click", "x": 1, "y": 1})
        self.assertTrue(res["interrupted"])
        self.assertFalse(self.lock.held)

    def test_daemon_hears_of_esc_before_the_lock_reads_free(self):
        seen = []
        proc = FakeProc()
        lock = InputLock(lambda: proc, lambda _r: seen.append(lock.held))
        lock.acquire()
        proc.emit({"event": "released", "reason": "esc"})
        wait_until(lambda: seen)
        self.assertEqual(seen, [True])

    def test_find_text_without_a_match_stops_a_batch(self):
        with mock.patch.object(daemon_mod, "find_text_targets", return_value={"ok": True, "matches": []}), \
             mock.patch.object(daemon_mod, "capture_screen_image"):
            res = self.d.handle_command({"cmd": "batch", "steps": [{"cmd": "find_text", "query": "yok"},
                                                                  {"cmd": "type", "text": "x"}]})
        self.assertEqual((res["ok"], res["failed_step"]), (False, 0))


class TestHotplug(unittest.TestCase):
    def setUp(self):
        self.cmd_r, self.cmd_w = os.pipe()
        self.kb = FakeDevice(KEYBOARD)
        self.late = FakeDevice(KEYBOARD)

    def run_with(self, late, **kw):
        pending = [late]
        return run_session([self.kb], self.cmd_r, io.StringIO(), scan_s=0.01,
                           scan=lambda known: [pending.pop()] if pending else [], **kw)

    def test_a_keyboard_that_appears_is_grabbed_and_its_esc_works(self):
        self.late.push(e.EV_KEY, e.KEY_ESC, 1)
        with must_finish():
            self.assertEqual(self.run_with(self.late, max_s=1.0), "esc")
        self.assertEqual(self.late.grab_calls, 1)
        self.assertFalse(self.late.grabbed or self.kb.grabbed)

    def test_a_new_device_that_cannot_be_grabbed_releases_everything(self):
        def refuse():
            raise OSError(16, "busy")

        self.late.grab = refuse
        self.assertEqual(self.run_with(self.late, max_s=1.0), "error")
        self.assertFalse(self.kb.grabbed)


if __name__ == "__main__":
    unittest.main()
