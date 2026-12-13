"""Bugs found by the 1.0.1 review."""

import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon

from bluecursor import daemon as daemon_mod
from bluecursor import mcp_server
from bluecursor.config import ensure_session_env
from bluecursor.hyprland_bridge import HyprlandBridge

WINDOW = {"cls": "kate", "caption": "Kate", "x": 0, "y": 0, "w": 1366, "h": 768, "active": True}


def press_esc(d, lock):
    d._on_lock_released("esc")
    lock.held = False


class TestEscIsNotForgotten(unittest.TestCase):
    def test_batch_stays_cancelled_after_a_long_wait(self):
        d, lock = make_daemon()

        def sleep(seconds):
            if seconds >= 1:
                press_esc(d, lock)
            d.now[0] += seconds

        with mock.patch.object(daemon_mod.time, "sleep", sleep):
            res = d.handle_command({"cmd": "batch", "profile": "claude", "steps": [
                {"cmd": "start"}, {"wait_ms": 31000}, {"cmd": "key", "combo": "Return"}]})
        self.assertFalse(res["ok"])
        d.driver.key_combo.assert_not_called()
        self.assertFalse(lock.held)

    def test_a_new_command_works_once_the_block_is_over(self):
        d, lock = make_daemon()
        d.handle_command({"cmd": "start", "profile": "claude"})
        press_esc(d, lock)
        d.now[0] += 31
        self.assertTrue(d.handle_command({"cmd": "key", "combo": "Return", "profile": "claude"})["ok"])


class TestNothingIsSentAfterEsc(unittest.TestCase):
    def _esc_while_reading_windows(self, req):
        d, lock = make_daemon()
        d.handle_command({"cmd": "start", "profile": "claude"})

        def windows():
            press_esc(d, lock)
            return [dict(WINDOW)]

        d.kwin.list_windows.side_effect = windows
        res = d.handle_command({**req, "profile": "claude"})
        self.assertTrue(res.get("interrupted"), req)
        return d

    def test_every_kind_of_input(self):
        for req, method in (
            ({"cmd": "key", "combo": "Return"}, "key_combo"),
            ({"cmd": "keydown", "key": "ctrl"}, "key_state"),
            ({"cmd": "click", "x": 1, "y": 1, "silent": True}, "click"),
            ({"cmd": "scroll", "x": 1, "y": 1, "dy": 3, "silent": True}, "scroll"),
            ({"cmd": "type", "text": "x", "paste": True}, "type_text"),
        ):
            d = self._esc_while_reading_windows(req)
            getattr(d.driver, method).assert_not_called()
            self.assertEqual(d._held_keys, set())

    def test_esc_during_keydown_still_releases_the_key(self):
        d, lock = make_daemon()
        d.handle_command({"cmd": "start", "profile": "claude"})
        esc = threading.Thread(target=press_esc, args=(d, lock))

        def key_state(name, pressed):
            if pressed:
                esc.start()
                esc.join(0.2)  # Esc has to wait until the key is recorded
            return {"ok": True}

        d.driver.key_state.side_effect = key_state
        d.handle_command({"cmd": "keydown", "key": "ctrl", "profile": "claude"})
        esc.join(2)
        self.assertEqual(d.driver.key_state.call_args_list[-1], mock.call("ctrl", False))
        self.assertEqual(d._held_keys, set())


class TestHeldKeys(unittest.TestCase):
    def test_released_when_the_lock_drops_on_its_own(self):
        d, lock = make_daemon()
        d.handle_command({"cmd": "keydown", "key": "ctrl", "profile": "claude"})
        lock.held = False
        d._tick_lock()
        d.driver.key_state.assert_called_with("ctrl", False)
        self.assertEqual(d._held_keys, set())

    def test_kept_when_there_never_was_a_lock(self):
        d, lock = make_daemon()
        lock.fail = True
        d.handle_command({"cmd": "keydown", "key": "ctrl", "profile": "claude"})
        d._tick_lock()
        self.assertEqual(d._held_keys, {"ctrl"})


class TestNoFocusStealAfterEsc(unittest.TestCase):
    def test_reading_a_window_does_not_focus_it(self):
        d, lock = make_daemon()
        d.handle_command({"cmd": "start", "profile": "claude"})
        press_esc(d, lock)
        for cmd in ("screenshot", "find_text"):
            res = d.handle_command({"cmd": cmd, "window": "kate", "query": "x", "profile": "claude"})
            self.assertTrue(res.get("interrupted"), cmd)
        d.kwin.focus_window.assert_not_called()


class TestHyprlandFocus(unittest.TestCase):
    CLIENTS = [{"address": "0xaaa", "mapped": True, "visible": True, "at": [10, 20], "size": [800, 600],
                "class": "firefox", "title": "Docs", "workspace": {"name": "1"}, "pid": 1}]

    def _focus(self, replies):
        sent = []

        def ipc(cmd, **_kw):
            sent.append(cmd)
            return replies["lua" if "hl.dsp" in cmd else "classic"]

        hb = HyprlandBridge(on_user_cursor=lambda _x, _y: None)
        self.addCleanup(mock.patch.stopall)
        mock.patch("bluecursor.hyprland_bridge.hypr_ipc", side_effect=ipc).start()
        mock.patch("bluecursor.hyprland_bridge.hypr_ipc_json",
                   side_effect=lambda cmd, **_kw: self.CLIENTS if cmd == "clients" else {}).start()
        return hb, sent

    def test_lua_config_uses_the_lua_dispatcher(self):
        hb, sent = self._focus({"classic": "error: ')' expected near 'address'", "lua": "ok"})
        self.assertTrue(hb.focus_window("firefox")["ok"])
        self.assertEqual(sent[-1], 'dispatch hl.dsp.focus({ window = "address:0xaaa" })')

    def test_failure_is_reported_and_nothing_is_aimed_at_the_window(self):
        hb, _ = self._focus({"classic": "Invalid dispatcher", "lua": "warning: window not found"})
        res = hb.focus_window("firefox")
        self.assertFalse(res["ok"])
        self.assertTrue(res["found"])
        with self.assertRaisesRegex(RuntimeError, res["error"]):
            hb.resolve_window_point(0.5, 0.5, window_query="firefox", norm=True)

    def test_click_text_does_not_click_an_unfocused_window(self):
        d, _ = make_daemon()
        d.kwin.focus_window.return_value = {**WINDOW, "ok": False, "found": True, "error": "no focus"}
        res = d.handle_command({"cmd": "click_text", "query": "New", "window": "kate", "profile": "claude"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "no focus")
        d.driver.click.assert_not_called()


class TestBatchDefault(unittest.TestCase):
    def test_mcp_batch_closes_its_session_unless_told_not_to(self):
        for args, expected in (({"steps": []}, True), ({"steps": [], "auto_session": False}, False)):
            client = mock.Mock()
            client.request.return_value = {"ok": True, "results": []}
            mcp_server._call_tool(client, "bluecursor_batch", args, default_profile="claude")
            self.assertIs(client.request.call_args.args[0]["auto_session"], expected)


class TestStrippedEnvironment(unittest.TestCase):
    def test_desktop_variables_are_found_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            socks = []
            for name in ("wayland-1", "bus"):
                s = socket.socket(socket.AF_UNIX)
                s.bind(os.path.join(tmp, name))
                socks.append(s)
            Path(tmp, "wayland-1.lock").write_text("")
            env = {"XDG_RUNTIME_DIR": tmp}
            ensure_session_env(env)
            self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-1")
            self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], f"unix:path={tmp}/bus")
            env = {"XDG_RUNTIME_DIR": tmp, "WAYLAND_DISPLAY": "mine"}
            ensure_session_env(env)
            self.assertEqual(env["WAYLAND_DISPLAY"], "mine")
            for s in socks:
                s.close()

    def test_hyprland_names_its_own_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            socks = []
            for name in ("wayland-0", "wayland-1"):
                s = socket.socket(socket.AF_UNIX)
                s.bind(os.path.join(tmp, name))
                socks.append(s)
            Path(tmp, "hypr", "sig").mkdir(parents=True)
            Path(tmp, "hypr", "sig", "hyprland.lock").write_text("1297\nwayland-1\n")
            env = {"XDG_RUNTIME_DIR": tmp}
            ensure_session_env(env)
            self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-1")
            for s in socks:
                s.close()


if __name__ == "__main__":
    unittest.main()
