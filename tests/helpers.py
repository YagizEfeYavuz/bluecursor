"""A daemon whose screen, compositor, input driver and input lock are all fakes."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bluecursor import daemon as daemon_mod

# Assertions on messages are written in Turkish; test_i18n covers English.
os.environ.setdefault("BLUECURSOR_LANG", "tr")


class FakeDialog:
    def __init__(self) -> None:
        self.answer = True
        self.calls: list[tuple[str, str]] = []
        self.during = None  # hook run while the question is on screen

    def ask(self, agent_label: str, app: str, timeout_s: float = 60.0) -> bool:
        self.calls.append((agent_label, app))
        if self.during:
            self.during()
        return self.answer


FOCUSED = {"cls": "kate", "caption": "Kate", "x": 0, "y": 0, "w": 1366, "h": 768, "active": True}


class FakeLock:
    def __init__(self) -> None:
        self.held = False
        self.fail = False
        self.grabs = True  # the lock mode; test_no_lock covers the default

    def acquire(self, timeout_s: float = 4.0) -> bool:
        self.held = not self.fail
        return self.held

    def release(self) -> None:
        self.held = False

    def tick(self) -> None:
        pass

    @contextlib.contextmanager
    def busy(self):
        yield


def make_daemon():
    """Return (daemon, lock); `daemon.now[0]` is the fake monotonic clock."""
    with (
        mock.patch.object(daemon_mod, "OverlayManager"),
        mock.patch.object(daemon_mod, "detect_compositor_backend", return_value="hyprland"),
        mock.patch.object(daemon_mod, "HyprlandBridge"),
        mock.patch.object(daemon_mod, "InputDriver"),
    ):
        d = daemon_mod.BlueCursorDaemon()
    d.now = [1000.0]
    d._clock = lambda: d.now[0]
    lock = FakeLock()
    d._lock = lock
    d._run_on_gtk = lambda fn: fn()
    d._dialog = FakeDialog()
    d._ask_apps = True  # the opt-in question; test_no_lock covers the default
    d._glide_and_wait = lambda *a, **k: None

    state = d.overlay.state
    state.active = False
    state.theme = daemon_mod.resolve_ai_theme("claude")
    state.cursor_x = state.cursor_y = 0.0
    d.overlay.appearing.return_value = False
    d.overlay.has_icon.return_value = False
    d.overlay.activate.side_effect = lambda *a, **k: setattr(state, "active", True)
    d.overlay.deactivate.side_effect = lambda: setattr(state, "active", False)

    d.driver.screen_origin_x = d.driver.screen_origin_y = 0
    d.driver.screen_width, d.driver.screen_height = 1366, 768
    d.driver.keyboard_layout = "tr"
    d.driver.ensure_connected.return_value = {"ok": True, "w": 1366, "h": 768}
    for name in ("click", "scroll", "type_text", "key_combo", "key_state"):
        getattr(d.driver, name).side_effect = lambda *a, **k: {"ok": True}

    d.kwin.backend_name = "hyprland"
    d.kwin.get_cursor_pos.return_value = (5.0, 5.0)
    d.kwin.list_windows.return_value = [dict(FOCUSED)]
    return d, lock
