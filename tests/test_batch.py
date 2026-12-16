"""Batches stop at the first failure and return their screenshots."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon

from bluecursor import daemon as daemon_mod
from bluecursor import mcp_server


class TestBatch(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = make_daemon()

    def batch(self, *steps, **extra):
        return self.d.handle_command({"cmd": "batch", "steps": list(steps), **extra})

    def test_stops_at_first_failure(self):
        self.d.kwin.focus_window.return_value = {"ok": False, "found": False}
        res = self.batch({"cmd": "focus", "query": "yok"}, {"cmd": "type", "text": "x"})
        self.assertEqual((res["ok"], res["failed_step"], res["skipped"]), (False, 0, 1))
        self.assertTrue(res["error"])
        self.d.driver.type_text.assert_not_called()

    def test_every_kind_of_failure_stops(self):
        self.d._wait_window_match = lambda *a, **k: {"ok": False, "found": False}
        self.d.driver.key_combo.side_effect = RuntimeError("helper died")
        found = mock.patch.object(daemon_mod, "find_text_targets", return_value={"ok": True, "matches": []})
        launched = mock.patch.object(daemon_mod, "launch_application", return_value={"ok": True})
        with found, launched, mock.patch.object(daemon_mod, "capture_screen_image"):
            for step in (
                {"cmd": "click_text", "query": "yok"},
                {"cmd": "wait_window", "query": "yok"},
                {"cmd": "launch", "app": "yok"},
                {"cmd": "key", "combo": "Return"},
            ):
                with self.subTest(step["cmd"]):
                    res = self.batch(step, {"cmd": "type", "text": "x"})
                    self.assertEqual((res["ok"], res["failed_step"]), (False, 0))
        self.d.driver.type_text.assert_not_called()

    def test_auto_session_lets_go_of_input_after_failure(self):
        self.d.kwin.focus_window.return_value = {"ok": False, "found": False}
        self.batch({"cmd": "focus", "query": "yok"}, auto_session=True)
        self.assertFalse(self.lock.held)
        self.assertTrue(self.d.overlay.state.active)  # the cursor stays

    def test_inner_batch_keeps_open_session(self):
        self.d.handle_command({"cmd": "start"})
        self.batch({"cmd": "key", "combo": "Return"}, auto_session=True)
        self.assertTrue(self.lock.held)
        self.assertTrue(self.d.overlay.state.active)
        self.assertEqual(self.d._lease.holder(), "antigravity")

    def test_steps_run_as_the_batch_caller(self):
        seen = []
        real = self.d._run_cmd
        self.d._run_cmd = lambda req: seen.append(req) or real(req)
        self.batch({"cmd": "key", "combo": "Return"}, profile="claude", space="screenshot", client_id=7)
        self.assertEqual((seen[-1]["profile"], seen[-1]["space"], seen[-1]["client_id"]), ("claude", "screenshot", 7))

    def test_pathless_screenshot_steps_get_their_own_files(self):
        with mock.patch.object(daemon_mod, "capture_screenshot", side_effect=lambda p, **k: p):
            res = self.batch({"cmd": "screenshot"}, {"cmd": "screenshot"})
        images = [r["image"] for r in res["results"]]
        self.assertEqual(len(set(images)), 2)

    def test_mcp_returns_images_for_screenshot_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"{i}.png" for i in range(2)]
            for p in paths:
                p.write_bytes(b"png")
            client = mock.Mock()
            client.request.return_value = {"ok": True, "results": [{"ok": True, "image": str(p)} for p in paths]}
            out = mcp_server._call_tool(client, "bluecursor_batch", {"steps": []})
        self.assertEqual([c["type"] for c in out["content"]], ["text", "image", "image"])


if __name__ == "__main__":
    unittest.main()
