"""The AI cursor stays on screen while the model thinks, and while the daemon looks."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon
from test_watch import frame

from bluecursor import daemon as daemon_mod
from bluecursor.overlay import MonitorOverlayWindow, OverlayManager, OverlayState

KEY = {"cmd": "key", "combo": "Return", "profile": "claude"}
BATCH = {"cmd": "batch", "auto_session": True, "profile": "claude",
         "steps": [{"cmd": "key", "combo": "Return"}]}
CURSOR = (100, 100, 20, 20)
TARGET = (400, 300, 20, 20)


class TestStaysBetweenCalls(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = make_daemon()

    def send(self, req=BATCH):
        return self.d.handle_command(dict(req))

    def pass_time(self, seconds):
        self.d.now[0] += seconds
        self.d._tick_lock()

    @property
    def shown(self):
        return self.d.overlay.state.active

    def test_batch_keeps_the_cursor_but_lets_go_of_input(self):
        for _ in range(2):
            res = self.send()
            self.assertTrue(res["ok"])
            self.assertTrue(self.shown)
            self.assertFalse(self.lock.held)
            self.assertIsNone(self.d._lease.holder())
        self.d.overlay.deactivate.assert_not_called()

    def test_it_goes_after_a_long_silence(self):
        self.send()
        self.pass_time(daemon_mod.SESSION_IDLE_SEC - 1)
        self.assertTrue(self.shown)
        self.pass_time(2)
        self.assertFalse(self.shown)

    def test_any_command_but_status_puts_it_off(self):
        self.send(KEY)
        for _ in range(3):
            self.d.now[0] += daemon_mod.SESSION_IDLE_SEC - 1
            self.send({"cmd": "windows"})
            self.pass_time(0)
            self.assertTrue(self.shown)
        self.d.now[0] += daemon_mod.SESSION_IDLE_SEC + 1
        self.send({"cmd": "status"})
        self.pass_time(0)
        self.assertFalse(self.shown)

    def test_a_running_command_is_not_silence(self):
        self.send()
        self.d.now[0] += daemon_mod.SESSION_IDLE_SEC + 1
        with self.d._action_lock:
            self.d._tick_lock()
        self.assertTrue(self.shown)

    def test_stop_hides_it_at_once(self):
        self.send()
        self.send({"cmd": "stop", "profile": "claude"})
        self.assertFalse(self.shown)


class Screen:
    """A desktop with the AI cursor drawn on it unless the overlay is hidden."""

    def __init__(self, test, d):
        self.d, self.at, self.changed = d, CURSOR, []
        self.hidden = self.observing = False
        self.clean_grabs = 0
        d.overlay.state.active = True
        d.overlay.set_screenshot_hidden.side_effect = lambda on: setattr(self, "hidden", on)
        d.overlay.set_observing.side_effect = lambda on: setattr(self, "observing", on)
        d.overlay.marks.side_effect = lambda: [(("cursor", *self.at), self.at)]
        for patch in (
            mock.patch.object(daemon_mod, "capture_screen_image", self.capture),
            mock.patch.object(daemon_mod.time, "sleep", lambda s: d.now.__setitem__(0, d.now[0] + s)),
        ):
            patch.start()
            test.addCleanup(patch.stop)

    def capture(self, region=None):
        self.clean_grabs += self.hidden
        return frame(*self.changed, *([] if self.hidden else [self.at]), size=(1366, 768))

    def on_click(self, *changes):
        def click(*a, **k):
            self.at = TARGET  # the glide
            self.changed = list(changes)
            return {"ok": True}

        self.d.driver.click.side_effect = click


class TestStaysWhileLooking(unittest.TestCase):
    def setUp(self):
        self.d, _ = make_daemon()
        self.screen = Screen(self, self.d)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(daemon_mod, "RUNTIME_DIR", Path(tmp.name))
        patch.start()
        self.addCleanup(patch.stop)

    def click(self):
        return self.d.handle_command(
            {"cmd": "click", "x": 400, "y": 300, "observe": "text", "profile": "claude"}
        )["observed"]

    def test_a_cursor_that_only_moved_is_not_a_change(self):
        self.screen.on_click()
        self.assertFalse(self.click()["changed"])

    def test_change_elsewhere_is_seen_without_hiding(self):
        self.screen.on_click((800, 500, 100, 40))
        self.assertEqual(self.click()["bbox"], [800, 500, 100, 40])
        self.assertEqual(self.screen.clean_grabs, 0)

    def test_change_under_the_cursor_is_still_found(self):
        self.screen.on_click((405, 305, 8, 8))
        seen = self.click()
        self.assertEqual((seen["changed"], seen.get("bbox")), (True, [405, 305, 8, 8]))
        self.assertEqual(self.screen.clean_grabs, 1)

    def test_overlay_marks_cover_the_border_cursor_and_hint(self):
        sprite = mock.Mock(xhot=4, yhot=2)
        sprite.surface.get_width.return_value = sprite.surface.get_height.return_value = 28
        geo = mock.Mock(x=0, y=0, width=1366, height=768)
        overlay = mock.Mock(windows=[mock.Mock(_geo=geo)], _sprites={"left_ptr": sprite})
        state = overlay.state
        state.active, state.cursor_x, state.cursor_y = True, 100.0, 100.0
        state.theme.label, state.lock_hint = "Claude", "working"
        state.voice_hint = ""
        marks = dict((key[0], box) for key, box in OverlayManager.marks(overlay))
        self.assertEqual(marks["cursor"], (95, 97, 30, 30))
        self.assertLessEqual({"tag", "hint", "top", "bottom", "left", "right"}, set(marks))
        self.assertEqual(marks["bottom"], (0, 744, 1366, 24))
        state.voice_hint = "a much longer line about what it is doing"
        wider = dict((key[0], box) for key, box in OverlayManager.marks(overlay))["hint"]
        self.assertGreater(wider[2], marks["hint"][2])  # a changing status is ours, not the action's
        state.active = False
        self.assertEqual(OverlayManager.marks(overlay), [])

    def test_an_observed_frame_is_not_caught_mid_fade(self):
        window = mock.Mock()
        window.state = OverlayState(active=True, observing=True, alpha=0.0)
        window._geo = mock.Mock(x=0, y=0, width=200, height=100)
        window.get_allocated_width.return_value = 200
        window.get_allocated_height.return_value = 100
        MonitorOverlayWindow._on_draw(window, None, mock.Mock())
        self.assertEqual(window._draw_blue_frame.call_args.args[3], 1.0)
        self.assertEqual(window._draw_cursor_if_on_monitor.call_args.args[2], 1.0)
        window._draw_trail.assert_not_called()

    def test_a_frame_of_an_overlay_still_appearing_is_taken_without_it(self):
        self.d.overlay.appearing.side_effect = [True, False, False]
        self.screen.on_click((800, 500, 100, 40))  # elsewhere: no second look is needed
        self.assertEqual(self.click()["bbox"], [800, 500, 100, 40])
        self.assertEqual(self.screen.clean_grabs, 1)

    def test_an_overlay_is_appearing_for_a_moment_after_being_shown(self):
        overlay = mock.Mock(state=OverlayState())
        with mock.patch("bluecursor.overlay.time.monotonic", return_value=100.0):
            OverlayManager.activate(overlay)
            self.assertTrue(OverlayManager.appearing(overlay))
        with mock.patch("bluecursor.overlay.time.monotonic", return_value=101.0):
            self.assertFalse(OverlayManager.appearing(overlay))
            OverlayManager.activate(overlay)  # already on screen: nothing new appears
            self.assertFalse(OverlayManager.appearing(overlay))

    def test_looking_does_not_hide_the_cursor(self):
        self.d.handle_command({**KEY, "observe": "text"})
        self.d.overlay.set_screenshot_hidden.assert_not_called()
        self.d.overlay.set_observing.assert_any_call(True)
        self.assertFalse(self.screen.observing)

    def test_expected_text_under_the_cursor_gets_one_clean_look(self):
        def ocr(image, **kw):
            covered = image.getpixel((5, 5)) != frame().getpixel((0, 0))
            return {"ok": True, "matches": [] if covered else ["Done"]}

        self.screen.at = (0, 0, 20, 20)
        with mock.patch.object(daemon_mod, "find_text_targets", ocr):
            res = self.d.handle_command({**BATCH, "steps": [
                {"cmd": "key", "combo": "Return",
                 "expect": {"text": "Done", "region": "0,0,200,100", "timeout_ms": 500}},
            ]})
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.screen.clean_grabs, 1)


if __name__ == "__main__":
    unittest.main()
