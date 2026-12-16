"""By default: no input lock and no per-app question; Esc still stops the AI."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon

from bluecursor import daemon as daemon_mod
from bluecursor import input_lock as input_lock_mod

KATE = {"cls": "kate", "caption": "Kate", "x": 0, "y": 0, "w": 1366, "h": 768, "active": True}
OTHER = {"cls": "firefox", "caption": "Firefox", "x": 0, "y": 0, "w": 1366, "h": 768, "active": True}


def watching_daemon():
    d, lock = make_daemon()
    lock.grabs = False
    return d, lock


def build(env):
    with (
        mock.patch.object(daemon_mod, "OverlayManager"),
        mock.patch.object(daemon_mod, "detect_compositor_backend", return_value="hyprland"),
        mock.patch.object(daemon_mod, "HyprlandBridge"),
        mock.patch.object(daemon_mod, "InputDriver"),
        mock.patch.dict(os.environ, env),
    ):
        for name in ("BLUECURSOR_LOCK", "BLUECURSOR_ASK"):
            if name not in env:
                os.environ.pop(name, None)
        return daemon_mod.BlueCursorDaemon()


class TestDefault(unittest.TestCase):
    def test_input_is_not_locked_unless_asked_for(self):
        self.assertFalse(build({})._lock.grabs)
        self.assertFalse(build({"BLUECURSOR_LOCK": "0"})._lock.grabs)
        self.assertTrue(build({"BLUECURSOR_LOCK": "1"})._lock.grabs)

    def test_apps_are_not_asked_about_unless_asked_for(self):
        self.assertFalse(build({})._ask_apps)
        self.assertTrue(build({"BLUECURSOR_ASK": "1"})._ask_apps)

    def test_input_goes_out_without_a_question(self):
        d, _ = watching_daemon()
        d._ask_apps = False
        d._dialog.answer = False
        self.assertTrue(d.handle_command({"cmd": "type", "text": "x", "profile": "claude"})["ok"])
        self.assertTrue(d.handle_command({"cmd": "click", "x": 1, "y": 1, "profile": "claude"})["ok"])
        self.assertEqual(d._dialog.calls, [])

    def test_the_helper_is_told_to_only_watch(self):
        for grab, expected in ((False, True), (True, False)):
            with mock.patch.object(input_lock_mod.subprocess, "Popen") as popen:
                input_lock_mod.default_spawn(grab)
            self.assertEqual("--watch" in popen.call_args[0][0], expected)


class TestWatching(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = watching_daemon()

    def click(self):
        return self.d.handle_command({"cmd": "click", "x": 1, "y": 1, "profile": "claude"})

    def test_reply_says_input_is_free_and_the_sign_says_how_to_stop(self):
        self.assertFalse(self.click()["input_locked"])
        self.d.overlay.set_lock_hint.assert_called_with("Claude çalışıyor · Esc: durdur")

    def test_esc_still_stops_the_agent(self):
        self.click()
        self.d._on_lock_released("esc")
        self.assertTrue(self.click()["interrupted"])

    def test_says_so_when_esc_cannot_be_watched(self):
        self.lock.fail = True
        self.click()
        self.d.overlay.set_lock_hint.assert_called_with("Esc yapay zekayı durduramaz (girdi erişimi yok)")

    def test_typing_stops_when_the_user_moves_to_another_window(self):
        def type_text(text, paste_mode=False):
            self.d.kwin.list_windows.return_value = [dict(OTHER)]
            return {"ok": True, "typed": len(text)}

        self.d.driver.type_text.side_effect = type_text
        res = self.d.handle_command({"cmd": "type", "text": "a" * 100, "profile": "claude"})
        self.assertFalse(res["ok"])
        self.assertEqual((res["typed"], self.d.driver.type_text.call_count), (32, 1))

    def test_long_text_in_one_window_is_typed_in_full(self):
        self.d.driver.type_text.side_effect = lambda text, paste_mode=False: {"ok": True, "typed": len(text)}
        self.assertEqual(self.d.handle_command({"cmd": "type", "text": "a" * 100})["typed"], 100)


if __name__ == "__main__":
    unittest.main()
