"""Batch steps that only go on if the screen shows what they expect."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon
from test_observe import FakeScreen

from bluecursor import daemon as daemon_mod


def words(*texts):
    return {"ok": True, "matches": [{"text": t, "x": 1.0, "y": 1.0} for t in texts]}


class ExpectCase(unittest.TestCase):
    after = (600, 300, 100, 50)

    def setUp(self):
        self.d, self.lock = make_daemon()
        self.screen = FakeScreen(self, self.d, after=self.after)

    def run_step(self, expect, **extra):
        return self.d.handle_command({"cmd": "batch", "profile": "claude", "steps": [
            {"cmd": "key", "combo": "Return", "expect": expect}, {"cmd": "type", "text": "x"}], **extra})


class TestExpect(ExpectCase):
    def test_change_met(self):
        res = self.run_step({"change": True})
        self.assertTrue(res["ok"], res)
        self.d.driver.type_text.assert_called_once()

    def test_change_missed(self):
        self.d.driver.key_combo.side_effect = lambda *a, **k: {"ok": True}
        res = self.run_step({"change": True})
        self.assertEqual((res["ok"], res["failed_step"], res["skipped"]), (False, 0, 1))
        self.assertIn("expectation not met", res["error"])
        self.d.driver.type_text.assert_not_called()

    def test_window(self):
        self.assertTrue(self.run_step({"window": "KATE"})["ok"])
        res = self.run_step({"window": "dolphin", "timeout_ms": 500})
        self.assertFalse(res["ok"])

    def test_text_only_in_the_changed_part(self):
        seen = []

        def ocr(img, query="", **k):
            seen.append(img.size)
            return words("Saved")

        with mock.patch.object(daemon_mod, "find_text_targets", ocr):
            self.assertTrue(self.run_step({"text": "Saved"})["ok"])
        self.assertEqual(seen, [(240, 160)])

    def test_text_in_a_region_in_screenshot_pixels(self):
        self.d._spaces["7"] = daemon_mod.ShotSpace(100, 50, 2.0)
        seen = []

        def ocr(img, query="", offset_x=0, offset_y=0, **k):
            seen.append((offset_x, offset_y, *img.size))
            return words("Saved")

        with mock.patch.object(daemon_mod, "find_text_targets", ocr):
            res = self.run_step({"text": "Saved", "region": "20,40,200,100"}, space="screenshot", client_id=7)
        self.assertTrue(res["ok"], res)
        self.assertEqual(seen, [(110, 70, 100, 50)])

    def test_text_missing(self):
        with mock.patch.object(daemon_mod, "find_text_targets", return_value=words()):
            res = self.run_step({"text": "Saved", "region": "0,0,10,10"})
        self.assertFalse(res["ok"])
        self.d.driver.type_text.assert_not_called()

    def test_unknown_key_fails_before_input(self):
        for expect in ({"chnage": True}, {}, {"change": False}, "change", {"region": "1,1,2,2"},
                       {"window": "kate", "timeout_ms": "soon"}, {"text": "a", "region": "1,2"}):
            with self.subTest(expect=expect):
                res = self.run_step(expect)
                self.assertFalse(res["ok"])
                self.assertIn("expect", res["error"])
        self.d.driver.key_combo.assert_not_called()

    def test_timeout_is_capped(self):
        start = self.d.now[0]
        self.assertFalse(self.run_step({"window": "dolphin", "timeout_ms": 999999})["ok"])
        self.assertLess(self.d.now[0] - start, 11)

    def test_expect_alone_is_a_step(self):
        res = self.d.handle_command({"cmd": "batch", "profile": "claude", "steps": [{"expect": {"window": "kate"}}]})
        self.assertTrue(res["ok"], res)

    def test_wait_with_expect_still_waits(self):
        start = self.d.now[0]
        res = self.d.handle_command({"cmd": "batch", "profile": "claude",
                                     "steps": [{"wait_ms": 2000, "expect": {"window": "kate"}}]})
        self.assertTrue(res["ok"], res)
        self.assertGreaterEqual(self.d.now[0] - start, 2)

    def test_esc_stops_the_wait(self):
        start = self.d.now[0]

        def windows():
            if self.d.now[0] - start > 1 and not self.d._esc_count:
                self.d._on_lock_released("esc")
            return [{"cls": "kate", "caption": "Kate", "x": 0, "y": 0, "w": 1366, "h": 768, "active": True}]

        self.d.kwin.list_windows.side_effect = windows
        res = self.run_step({"window": "dolphin", "timeout_ms": 10000})
        self.assertFalse(res["ok"])
        self.assertLess(self.d.now[0] - start, 2)
        self.assertTrue(any(r.get("interrupted") for r in res["results"]))
        self.d.driver.type_text.assert_not_called()


if __name__ == "__main__":
    unittest.main()
