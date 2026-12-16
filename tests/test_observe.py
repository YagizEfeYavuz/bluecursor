"""Actions report what changed on screen."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon
from test_watch import frame

from bluecursor import daemon as daemon_mod
from bluecursor import mcp_server

SIZE = (1366, 768)
EMPTY = frame(size=SIZE)


class FakeScreen:
    """Fake capture and clock; `self.now_showing` changes when input is sent."""

    def __init__(self, test, d, after=(600, 300, 100, 50)):
        self.now_showing = EMPTY
        self.hidden = False
        self.captures: list[bool] = []  # was the overlay held still (observing) for each one
        self.fail = False
        changed = frame(after, size=SIZE) if after else EMPTY

        def send(*a, **k):
            self.now_showing = changed
            return {"ok": True}

        d.driver.click.side_effect = send
        d.driver.key_combo.side_effect = send
        d.overlay.set_observing.side_effect = lambda on: setattr(self, "hidden", on)

        def capture(region=None):
            if self.fail:
                raise RuntimeError("grim failed")
            self.captures.append(self.hidden)
            return self.now_showing

        def sleep(seconds):
            d.now[0] += seconds

        for patch in (
            mock.patch.object(daemon_mod, "capture_screen_image", capture),
            mock.patch.object(daemon_mod.time, "sleep", sleep),
        ):
            patch.start()
            test.addCleanup(patch.stop)


class TestObserve(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = make_daemon()
        self.screen = FakeScreen(self, self.d)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(daemon_mod, "RUNTIME_DIR", Path(tmp.name))
        patch.start()
        self.addCleanup(patch.stop)

    def key(self, **extra):
        return self.d.handle_command({"cmd": "key", "combo": "Return", "profile": "claude", **extra})

    def test_reports_the_changed_box_in_screenshot_pixels(self):
        self.d._spaces["7"] = daemon_mod.ShotSpace(100, 50, 2.0)
        res = self.key(observe="text", space="screenshot", client_id=7)
        seen = res["observed"]
        self.assertEqual((seen["changed"], seen["settled"]), (True, True))
        self.assertEqual(seen["bbox"], [1000, 500, 200, 100])
        self.assertGreater(seen["waited_ms"], 0)

    def test_nothing_changed(self):
        self.d.driver.key_combo.side_effect = lambda *a, **k: {"ok": True}
        seen = self.key(observe="auto")["observed"]
        self.assertEqual(seen["changed"], False)
        self.assertNotIn("bbox", seen)
        self.assertNotIn("view", seen)

    def test_off_by_default_takes_no_frames(self):
        self.assertNotIn("observed", self.key())
        self.assertEqual(self.screen.captures, [])

    def test_overlay_holds_still_only_while_capturing(self):
        self.key()  # the app is allowed, so no question in between
        self.key(observe="text")
        captures = self.screen.captures
        self.assertEqual((captures[0], captures[-1]), (True, True))
        self.assertEqual(set(captures[1:-1]), {False})
        self.assertFalse(self.screen.hidden)

    def test_capture_failure_keeps_the_action_ok(self):
        self.screen.fail = True
        res = self.key(observe="auto")
        self.assertTrue(res["ok"])
        self.assertIn("grim failed", res["observed"]["error"])
        self.d.driver.key_combo.assert_called_once()

    def test_esc_while_waiting(self):
        def esc(*a, **k):
            self.d._on_lock_released("esc")
            return EMPTY

        with mock.patch.object(daemon_mod, "wait_until_still", lambda capture, **k: esc() and None):
            res = self.key(observe="auto")
        self.assertTrue(res["interrupted"])
        self.assertNotIn("observed", res)

    def test_refused_action_is_not_observed(self):
        self.d._dialog.answer = False
        res = self.key(observe="auto")
        self.assertFalse(res["ok"])
        self.assertNotIn("observed", res)

    def test_what_happened_during_the_question_is_not_a_change(self):
        self.d.driver.key_combo.side_effect = lambda *a, **k: {"ok": True}

        def answer():  # the user had control and the screen moved on
            self.screen.now_showing = frame((10, 100, 300, 300), size=SIZE)

        self.d._dialog.during = answer
        self.assertFalse(self.key(observe="text")["observed"]["changed"])

    def test_window_change_is_named(self):
        def switch(*a, **k):
            self.d.kwin.list_windows.return_value = [
                {"cls": "dolphin", "caption": "Ev", "x": 0, "y": 0, "w": 1366, "h": 768, "active": True}
            ]
            return {"ok": True}

        self.d.driver.key_combo.side_effect = switch
        self.assertEqual(self.key(observe="text")["observed"]["window"], {"cls": "dolphin", "caption": "Ev"})

    def test_batch_observes_once(self):
        self.d.handle_command({"cmd": "start", "profile": "claude"})
        self.key()  # the app is allowed, so no question in between
        self.screen.now_showing = EMPTY
        res = self.d.handle_command({"cmd": "batch", "observe": "text", "profile": "claude", "steps": [
            {"cmd": "key", "combo": "a", "observe": "auto"}, {"cmd": "key", "combo": "b"}]})
        self.assertTrue(res["ok"])
        self.assertEqual(res["observed"]["bbox"], [600, 300, 100, 50])
        self.assertEqual([r for r in res["results"] if "observed" in r], [])
        self.assertEqual([hidden for hidden in self.screen.captures if hidden], [True, True])

    def test_view_is_labelled_in_caller_space(self):
        self.d._spaces["7"] = daemon_mod.ShotSpace(100, 50, 2.0)
        with mock.patch.object(daemon_mod, "ruled", side_effect=lambda im, left, top: im) as rulers:
            seen = self.key(observe="auto", space="screenshot", client_id=7)["observed"]
        with Image.open(seen["view"]) as view:
            self.assertEqual(view.size, (480, 320))
        self.assertEqual(rulers.call_args[0][1:], (860, 390))

    def test_text_mode_writes_no_view(self):
        self.assertNotIn("view", self.key(observe="text")["observed"])


class TestOwnWindowIsNotAnEffect(unittest.TestCase):
    """The agent's own app animates while it works: that is not what its action did."""

    def seen(self, after, focused="kate"):
        d, _lock = make_daemon()
        FakeScreen(self, d, after=after)
        d.kwin.list_windows.return_value = [
            {"cls": "kate", "caption": "Kate", "pid": 900, "x": 0, "y": 0, "w": 600, "h": 768,
             "active": focused == "kate"},
            {"cls": "claude", "caption": "Claude", "pid": 500, "x": 600, "y": 0, "w": 766, "h": 768,
             "active": focused == "claude"},
        ]
        with mock.patch.object(daemon_mod, "_ancestors", lambda pid: {int(pid), 500} if pid else set()):
            return d.handle_command(
                {"cmd": "key", "combo": "a", "observe": "text", "client_id": 7, "profile": "claude"}
            )["observed"]

    def test_change_inside_it_is_ignored(self):
        self.assertFalse(self.seen((900, 300, 100, 50))["changed"])

    def test_change_elsewhere_counts(self):
        self.assertTrue(self.seen((100, 300, 100, 50))["changed"])

    def test_it_counts_when_it_is_the_target(self):
        self.assertTrue(self.seen((900, 300, 100, 50), focused="claude")["changed"])

    def test_ancestors_of_this_process(self):
        import os

        chain = daemon_mod._ancestors(os.getpid())
        self.assertIn(os.getppid(), chain)
        self.assertNotIn(1, chain)
        self.assertEqual(daemon_mod._ancestors(None), set())


class TestMcp(unittest.TestCase):
    def call(self, name, reply, args=None):
        client = mock.Mock()
        client.request.return_value = reply
        out = mcp_server._call_tool(client, name, args or {})
        return client.request.call_args[0][0], out

    def test_mcp_asks_for_auto(self):
        for name in ("click", "click_text", "click_ui", "drag", "scroll", "type", "key", "batch"):
            sent, _ = self.call(f"bluecursor_{name}", {"ok": True})
            self.assertEqual(sent["observe"], "auto", name)
        sent, _ = self.call("bluecursor_key", {"ok": True}, {"observe": "off"})
        self.assertEqual(sent["observe"], "off")
        sent, _ = self.call("bluecursor_focus", {"ok": True})
        self.assertNotIn("observe", sent)

    def test_mcp_attaches_the_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = Path(tmp) / "v.png"
            view.write_bytes(b"png")
            for name in ("bluecursor_key", "bluecursor_batch"):
                _, out = self.call(name, {"ok": True, "observed": {"changed": True, "view": str(view)}})
                self.assertEqual([c["type"] for c in out["content"]], ["text", "image"], name)

    def test_context_skips_ocr_unless_asked(self):
        sent, _ = self.call("bluecursor_context", {"ok": True})
        self.assertFalse(sent["ocr"])


if __name__ == "__main__":
    unittest.main()
