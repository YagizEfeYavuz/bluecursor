"""Tests for the input grab helper. No real device is ever touched."""

import io
import json
import os
import sys
import unittest
from pathlib import Path

from evdev import ecodes as e

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bluecursor.grab import is_lockable, run_session

KEYBOARD = {e.EV_KEY: [e.KEY_A, e.KEY_ENTER, e.KEY_ESC]}
MOUSE = {e.EV_KEY: [e.BTN_LEFT], e.EV_REL: [e.REL_X, e.REL_Y]}
TOUCHPAD = {e.EV_KEY: [e.BTN_TOOL_FINGER, e.BTN_TOUCH], e.EV_ABS: [(e.ABS_X, None)]}
POWER_BUTTON = {e.EV_KEY: [e.KEY_POWER]}
GAMEPAD = {e.EV_KEY: [e.BTN_SOUTH], e.EV_ABS: [(e.ABS_X, None)]}
LID = {e.EV_SW: [e.SW_LID]}
CONSUMER_CONTROL = {e.EV_KEY: [e.KEY_VOLUMEUP, e.KEY_MUTE]}


class Event:
    def __init__(self, type_, code, value):
        self.type, self.code, self.value = type_, code, value


class FakeDevice:
    def __init__(self, caps, held=()):
        self.fd, self._w = os.pipe()
        self.caps = caps
        self.held = list(held)
        self.grabbed = False
        self.grab_calls = 0
        self.read_raises = None
        self._events = []

    def capabilities(self):
        return self.caps

    def active_keys(self):
        return self.held

    def grab(self):
        self.grab_calls += 1
        self.grabbed = True

    def ungrab(self):
        self.grabbed = False

    def push(self, type_, code, value):
        self._events.append(Event(type_, code, value))
        os.write(self._w, b"x")

    def read(self):
        os.read(self.fd, 64)
        if self.read_raises:
            raise self.read_raises
        events, self._events = self._events, []
        return events


class TestGrab(unittest.TestCase):
    def setUp(self):
        self.cmd_r, self.cmd_w = os.pipe()
        self.out = io.StringIO()
        self.kb = FakeDevice(KEYBOARD)
        self.mouse = FakeDevice(MOUSE)

    def events(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines()]

    def test_selects_keyboard_mouse_touchpad_only(self):
        for caps in (KEYBOARD, MOUSE, TOUCHPAD):
            self.assertTrue(is_lockable(caps))
        for caps in (POWER_BUTTON, GAMEPAD, LID, CONSUMER_CONTROL):
            self.assertFalse(is_lockable(caps))

    def test_esc_releases_all(self):
        self.kb.push(e.EV_KEY, e.KEY_ESC, 1)
        reason = run_session([self.kb, self.mouse], self.cmd_r, self.out)
        self.assertEqual(reason, "esc")
        self.assertFalse(self.kb.grabbed or self.mouse.grabbed)
        self.assertEqual(
            self.events(),
            [{"event": "locked", "devices": 2}, {"event": "released", "reason": "esc"}],
        )

    def test_watching_never_grabs_and_still_hears_esc(self):
        self.kb.held = [e.KEY_ENTER]  # no need to wait for keys to be up
        self.kb.push(e.EV_KEY, e.KEY_ESC, 1)
        self.assertEqual(run_session([self.kb, self.mouse], self.cmd_r, self.out, grab=False), "esc")
        self.assertEqual((self.kb.grab_calls, self.mouse.grab_calls), (0, 0))
        self.assertEqual(self.events()[0], {"event": "watching", "devices": 2})

    def test_held_key_is_never_grabbed(self):
        self.kb.held = [e.KEY_ENTER]
        reason = run_session([self.kb], self.cmd_r, self.out, key_wait_s=0.05)
        self.assertEqual(reason, "keys_held")
        self.assertEqual(self.kb.grab_calls, 0)

    def test_unplugged_device_does_not_crash(self):
        self.mouse.read_raises = OSError(19, "No such device")
        self.mouse.push(e.EV_REL, e.REL_X, 1)
        os.write(self.cmd_w, b"release\n")
        self.assertEqual(run_session([self.kb, self.mouse], self.cmd_r, self.out), "command")
        self.assertFalse(self.kb.grabbed)

    def test_missing_heartbeat_releases(self):
        self.assertEqual(run_session([self.kb], self.cmd_r, self.out, heartbeat_s=0.05), "heartbeat")

    def test_max_duration_releases(self):
        reason = run_session([self.kb], self.cmd_r, self.out, max_s=0.05, heartbeat_s=9)
        self.assertEqual(reason, "max")

    def test_eof_releases(self):
        os.close(self.cmd_w)
        self.assertEqual(run_session([self.kb], self.cmd_r, self.out), "eof")
        self.assertFalse(self.kb.grabbed)


if __name__ == "__main__":
    unittest.main()
