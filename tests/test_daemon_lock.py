"""The daemon locks input while it acts, and hands it back on Esc."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon

import cairo

from bluecursor.daemon import lock_hint
from bluecursor.i18n import t
from bluecursor.overlay import MonitorOverlayWindow, OverlayState


class TestDaemonLock(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = make_daemon()

    def test_first_touch_locks_and_reads_do_not(self):
        self.d.handle_command({"cmd": "status"})
        self.assertFalse(self.lock.held)
        self.assertTrue(self.d.handle_command({"cmd": "click", "x": 1, "y": 1})["input_locked"])
        self.assertTrue(self.lock.held)
        self.d.handle_command({"cmd": "stop"})
        self.assertFalse(self.lock.held)

    def test_lock_failure_still_runs_command(self):
        self.lock.fail = True
        res = self.d.handle_command({"cmd": "key", "combo": "Return"})
        self.assertTrue(res["ok"])
        self.assertFalse(res["input_locked"])
        self.d.overlay.set_lock_hint.assert_called_with("Girdi kilitlenemedi")

    def test_hint_names_the_agent(self):
        self.assertEqual(lock_hint("claude", "Claude"), "Kontrol Claude'da · Esc: geri al")
        self.assertEqual(lock_hint("codex", "Codex"), "Kontrol Codex'te · Esc: geri al")

    def test_esc_blocks_for_30s(self):
        self.d.handle_command({"cmd": "start"})
        self.d._on_lock_released("esc")
        self.assertFalse(self.d.overlay.state.active)
        for cmd in ("start", "click", "batch", "focus", "launch"):
            res = self.d.handle_command({"cmd": cmd})
            self.assertEqual(res["error"], t("interrupted"), cmd)
        self.assertTrue(self.d.handle_command({"cmd": "status"})["ok"])
        self.assertTrue(self.d.handle_command({"cmd": "stop"})["ok"])
        self.d.now[0] += 31
        self.assertTrue(self.d.handle_command({"cmd": "start"})["ok"])

    def test_esc_stops_typing(self):
        def esc_while_typing(*_a, **_k):
            self.d._on_lock_released("esc")
            return {"ok": True}

        self.d.driver.type_text.side_effect = esc_while_typing
        res = self.d.handle_command({"cmd": "type", "text": "a" * 200})
        self.assertEqual(res["error"], t("interrupted"))
        self.assertEqual(self.d.driver.type_text.call_count, 1)

    def test_long_text_still_arrives_whole(self):
        text = "Merhaba dünya! " * 10
        self.assertTrue(self.d.handle_command({"cmd": "type", "text": text})["ok"])
        typed = "".join(c.args[0] for c in self.d.driver.type_text.call_args_list)
        self.assertEqual(typed, text)

    def test_esc_mid_drag_releases_button(self):
        moves = []

        def move(x, y):
            moves.append((x, y))
            if len(moves) == 3:
                self.d._on_lock_released("esc")

        self.d.driver.move_abs.side_effect = move
        res = self.d.handle_command({"cmd": "drag", "x1": 0, "y1": 0, "x2": 500, "y2": 500, "duration_ms": 30})
        self.assertEqual(res["error"], t("interrupted"))
        self.assertEqual(self.d.driver.button.call_args_list[-1], mock.call("left", False))
        self.assertEqual(len(moves), 3)

    def test_esc_before_injection_cancels_click(self):
        self.d._glide_and_wait = lambda *a, **k: self.d._on_lock_released("esc")
        res = self.d.handle_command({"cmd": "click", "x": 1, "y": 1})
        self.assertEqual(res["error"], t("interrupted"))
        self.d.driver.click.assert_not_called()

    def test_keys_held_by_the_agent_are_released(self):
        self.d.handle_command({"cmd": "keydown", "key": "shift"})
        self.d._on_lock_released("esc")
        self.assertEqual(self.d.driver.key_state.call_args_list[-1], mock.call("shift", False))

    def test_idle_release_tells_the_user(self):
        self.d.handle_command({"cmd": "start"})
        self.lock.tick = self.lock.release
        self.d._tick_lock()
        self.d.overlay.set_lock_hint.assert_called_with("Kontrol geçici olarak sende")

    def test_hint_is_drawn_without_the_badge(self):
        st = OverlayState(active=True, alpha=1.0, lock_hint="Kontrol Claude'da · Esc: geri al")
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 800, 100)
        MonitorOverlayWindow._draw_lock_hint(None, cairo.Context(surf), 800.0, st, 1.0)
        surf.flush()
        data = bytes(surf.get_data())
        self.assertGreater(data[(24 * 800 + 400) * 4 + 3], 150)  # alpha, top centre

    def test_max_duration_ends_the_session_without_blocking(self):
        self.d.handle_command({"cmd": "start"})
        self.d._on_lock_released("max")
        self.assertFalse(self.d.overlay.state.active)
        self.assertTrue(self.d.handle_command({"cmd": "start"})["ok"])


if __name__ == "__main__":
    unittest.main()
