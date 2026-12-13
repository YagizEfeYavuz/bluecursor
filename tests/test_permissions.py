"""The user is asked once per session before the AI uses an app."""

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import FOCUSED, make_daemon

from bluecursor.permissions import active_app, app_at

TILED = {"cls": "kate", "x": 0, "y": 0, "w": 800, "h": 600, "focus_rank": 0, "floating": False, "active": True}
FLOATING = {"cls": "calc", "x": 0, "y": 0, "w": 100, "h": 100, "focus_rank": 1, "floating": True}


class TestHitTest(unittest.TestCase):
    def test_floating_wins_over_tiled(self):
        self.assertEqual(app_at([TILED, FLOATING], 50, 50), "calc")
        self.assertEqual(app_at([TILED, FLOATING], 500, 500), "kate")

    def test_recently_focused_wins_and_hidden_is_ignored(self):
        older = {**TILED, "cls": "old", "focus_rank": 3, "active": False}
        self.assertEqual(app_at([older, TILED], 5, 5), "kate")
        self.assertIsNone(app_at([{**TILED, "minimized": True}], 5, 5))
        self.assertIsNone(app_at([TILED], 5000, 5000))

    def test_active_app(self):
        self.assertEqual(active_app([FLOATING, TILED]), "kate")
        self.assertIsNone(active_app([FLOATING]))


class TestPermissions(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = make_daemon()

    def type(self, **extra):
        return self.d.handle_command({"cmd": "type", "text": "x", **extra})

    def test_asks_once_per_session(self):
        self.assertTrue(self.type()["ok"])
        self.assertTrue(self.type()["ok"])
        self.assertEqual(self.d._dialog.calls, [("Antigravity", "kate")])
        self.d.handle_command({"cmd": "stop"})
        self.type()
        self.assertEqual(len(self.d._dialog.calls), 2)

    def test_denial_is_remembered_and_nothing_is_sent(self):
        self.d._dialog.answer = False
        for _ in range(2):
            self.assertEqual(self.type()["denied"], "kate")
        self.assertEqual(len(self.d._dialog.calls), 1)
        self.d.driver.type_text.assert_not_called()

    def test_every_input_command_is_gated(self):
        self.d._dialog.answer = False
        for req in (
            {"cmd": "click", "x": 5, "y": 5},
            {"cmd": "drag", "x1": 5, "y1": 5, "x2": 9, "y2": 9},
            {"cmd": "scroll", "x": 5, "y": 5, "dy": 1},
            {"cmd": "key", "combo": "Return"},
            {"cmd": "keydown", "key": "shift"},
        ):
            self.assertEqual(self.d.handle_command(req).get("denied"), "kate", req["cmd"])
        for name in ("click", "button", "scroll", "key_combo", "key_state"):
            getattr(self.d.driver, name).assert_not_called()

    def test_each_agent_needs_its_own_permission(self):
        self.type(profile="claude")
        self.type(profile="codex", force=True)
        self.assertEqual(len(self.d._dialog.calls), 2)

    def test_user_holds_control_while_asked_and_ai_input_is_refused(self):
        seen = {}

        def while_asking():
            seen["locked"] = self.lock.held
            out = []
            t = threading.Thread(target=lambda: out.append(self.d.handle_command({"cmd": "click", "x": 1, "y": 1})))
            t.start()
            t.join(1.0)
            seen["click"] = out[0]["ok"] if out else "blocked"

        self.d._dialog.during = while_asking
        self.assertTrue(self.type()["ok"])
        self.assertEqual(seen, {"locked": False, "click": False})
        self.assertTrue(self.lock.held)

    def test_window_change_while_asking_cancels(self):
        other = [{**FOCUSED, "cls": "discord"}]
        self.d._dialog.during = lambda: setattr(self.d.kwin.list_windows, "return_value", other)
        self.assertFalse(self.type()["ok"])
        self.d.driver.type_text.assert_not_called()

    def test_typing_without_focused_window_is_refused(self):
        self.d.kwin.list_windows.return_value = []
        self.assertFalse(self.type()["ok"])
        self.assertEqual(self.d._dialog.calls, [])

    def test_empty_spot_needs_desktop_permission(self):
        self.d.kwin.list_windows.return_value = []
        self.d.handle_command({"cmd": "click", "x": 5, "y": 5})
        self.assertEqual(self.d._dialog.calls[-1][1], "masaüstü")


class TestDialog(unittest.TestCase):
    def test_buttons_answer(self):
        from bluecursor.approval_dialog import ApprovalDialog

        for label, expected in (("İzin ver", True), ("Reddet", False)):
            answers = []
            win = ApprovalDialog.build("Claude", "kate", answers.append)
            box = win.get_child()
            texts = [box.get_children()[0].get_text()]
            buttons = {b.get_label(): b for b in box.get_children()[1].get_children()}
            buttons[label].clicked()
            win.destroy()
            self.assertEqual(texts, ["Claude, kate uygulamasını kullanmak istiyor"])
            self.assertEqual(answers, [expected])


if __name__ == "__main__":
    unittest.main()
