"""Background daemon coordinating Wayland overlay, KWin tracking, and EIS input."""

from __future__ import annotations

import fcntl
import functools
import json
import math
import os
import signal
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from .config import (
    AI_PROFILES,
    DEFAULT_DRAG_DURATION_MS,
    DEFAULT_SCREENSHOT_PATH,
    INJECT_SUPPRESS_SEC,
    MAX_MOVE_DURATION_MS,
    MIN_MOVE_DURATION_MS,
    PID_PATH,
    RUNTIME_DIR,
    SOCKET_PATH,
    detect_compositor_backend,
    resolve_ai_theme,
)
from . import __version__
from .approval_dialog import ApprovalDialog
from .context import collect_context
from .coords import ShotSpace, localize
from .hyprland_bridge import HyprlandBridge
from .i18n import t
from .input_driver import InputDriver
from .input_lock import IDLE_RELEASE_SEC, WATCH_IDLE_SEC, InputLock, default_spawn
from .kwin_bridge import KWinBridge, capture_screen_image, capture_screenshot
from .locator import find_text_targets, find_ui_elements, launch_application
from .overlay import OverlayManager
from .permissions import AppPermissions, active_app, app_at
from .voice import AgyAgent, AgyTranscriber, ClaudeAgent, Recorder, Voice
from .watch import blank, effect, ruled, view_box, wait_until_still


def _adaptive_duration_ms(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    requested: int | None,
    instant: bool = False,
) -> int:
    if instant:
        return 0
    if requested is not None:
        return max(0, int(requested))
    dist = math.hypot(x1 - x0, y1 - y0)
    if dist < 4.0:
        return 0
    return max(MIN_MOVE_DURATION_MS, min(MAX_MOVE_DURATION_MS, int(12 + dist * 0.045)))


READONLY_CMDS = frozenset({
    "ping",
    "profiles",
    "status",
    "windows",
    "context",
    "screenshot",
    "find_text",
    "ui_tree",
    "zoom",
    "localize",
})


# Commands that drive the screen: they take the input lock first.
LOCKING_CMDS = frozenset({
    "start", "move", "hover", "click", "double_click", "right_click", "middle_click",
    "drag", "scroll", "type", "key", "keydown", "keyup", "click_text", "click_ui",
})
# Commands whose reply can say what changed on screen (`observe`: "auto" or "text").
OBSERVED_CMDS = frozenset({
    "click", "double_click", "right_click", "middle_click", "click_text", "click_ui",
    "drag", "scroll", "type", "key",
})
# Still answered after the user pressed Esc.
ALLOWED_WHEN_INTERRUPTED = READONLY_CMDS | {"stop", "unlock", "shutdown"}
INTERRUPT_BLOCK_SEC = 30.0
TYPE_CHUNK = 32  # so an Esc can stop a long text part-way
SESSION_IDLE_SEC = 120.0  # silence after which a session nobody stopped is ended
_LOCATIVE = {"claude": "'da", "codex": "'te", "antigravity": "'de"}


def lock_hint(profile: str, label: str) -> str:
    return t("lock_hint", label=label, suffix=_LOCATIVE.get(profile, "'da"))


# A batch step runs as whoever sent the batch.
BATCH_INHERITED = ("profile", "label", "color", "space", "client_id")


EXPECT_DEFAULT_MS = 3000
EXPECT_MAX_MS = 10000


def _ancestors(pid: Any) -> set[int]:
    """`pid` and the processes above it, short of init."""
    found: set[int] = set()
    try:
        current = int(pid or 0)
        while current > 1 and current not in found:
            found.add(current)
            status = Path(f"/proc/{current}/status").read_text(encoding="utf-8", errors="ignore")
            current = int(status.split("\nPPid:")[1].split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return found


def _expect_problem(expect: Any) -> str | None:
    """Why a batch step's `expect` cannot be checked, or None."""
    if isinstance(expect, dict) and set(expect) <= {"change", "window", "text", "region", "timeout_ms"}:
        try:  # both are read after the input is sent: reject them before
            int(expect.get("timeout_ms", 0))
            if "region" in expect:
                ShotSpace().region_to_desktop(expect["region"])
        except (TypeError, ValueError):
            wanted = []
        else:
            wanted = [k for k in ("change", "window", "text") if k in expect]
        if len(wanted) == 1 and (wanted[0] == "text" or "region" not in expect):
            value = expect[wanted[0]]
            if value is True if wanted[0] == "change" else isinstance(value, str) and value.strip():
                return None
    return ('bad expect: give one of {"change": true}, {"window": "name"} or '
            '{"text": "words", "region": "x,y,w,h"}, with an optional timeout_ms')


def _step_failed(cmd: str, res: dict[str, Any]) -> bool:
    if cmd == "find_text" and not res.get("matches"):
        return True
    # "window" is None when launch never saw the app's window appear.
    return not res.get("ok") or res.get("found") is False or ("window" in res and res["window"] is None)


def acquire_instance_lock(path: Path) -> Any:
    """Open file holding an exclusive flock, or None if another daemon has it."""
    fh = open(path, "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def _interrupt_result() -> dict[str, Any]:
    return {"ok": False, "error": t("interrupted"), "interrupted": True}


class MultiAILease:
    """Thread-safe FIFO lease & wait queue preventing multiple AIs from colliding."""

    def __init__(self, default_ttl: float = 30.0, default_wait_ms: int = 5000) -> None:
        self.default_ttl = default_ttl
        self.default_wait_ms = default_wait_ms
        self._cond = threading.Condition()
        self._owner: str | None = None
        self._label: str | None = None
        self._acquired_at: float = 0.0
        self._expires_at: float = 0.0
        self._waiters: list[str] = []

    def _purge_expired_unlocked(self, now: float) -> None:
        if self._owner is not None and now >= self._expires_at:
            self._owner = None
            self._label = None
            self._acquired_at = 0.0
            self._expires_at = 0.0
            self._cond.notify_all()

    def holder(self) -> str | None:
        with self._cond:
            self._purge_expired_unlocked(time.monotonic())
            return self._owner

    def status(self) -> dict[str, Any]:
        with self._cond:
            now = time.monotonic()
            self._purge_expired_unlocked(now)
            return {
                "owner": self._owner,
                "label": self._label,
                "expires_in_s": round(max(0.0, self._expires_at - now), 2) if self._owner else 0.0,
                "queue": list(self._waiters),
            }

    def acquire(
        self,
        owner: str,
        label: str,
        ttl_sec: float | None = None,
        wait_ms: int | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        ttl = max(1.0, min(120.0, float(ttl_sec if ttl_sec is not None else self.default_ttl)))
        wait_dur = max(0, int(wait_ms if wait_ms is not None else self.default_wait_ms))
        deadline = time.monotonic() + wait_dur / 1000.0
        with self._cond:
            now = time.monotonic()
            self._purge_expired_unlocked(now)

            if force:
                self._owner = owner
                self._label = label
                self._acquired_at = now
                self._expires_at = now + ttl
                self._cond.notify_all()
                return {"ok": True, "owner": owner, "label": label, "expires_in_s": round(ttl, 2), "forced": True}

            can_take = (self._owner is None and (not self._waiters or self._waiters[0] == owner)) or self._owner == owner
            if not can_take and wait_dur > 0:
                if owner not in self._waiters:
                    self._waiters.append(owner)
                try:
                    while True:
                        now = time.monotonic()
                        self._purge_expired_unlocked(now)
                        if (self._owner is None and (not self._waiters or self._waiters[0] == owner)) or self._owner == owner:
                            can_take = True
                            break
                        rem = min(deadline - now, max(0.05, self._expires_at - now))
                        if rem <= 0:
                            break
                        self._cond.wait(timeout=rem)
                finally:
                    if owner in self._waiters:
                        self._waiters.remove(owner)
                    if self._owner is None and self._waiters:
                        self._cond.notify_all()

            now = time.monotonic()
            self._purge_expired_unlocked(now)
            if (self._owner is None and (not self._waiters or self._waiters[0] == owner)) or self._owner == owner:
                self._owner = owner
                self._label = label
                if self._acquired_at <= 0.0:
                    self._acquired_at = now
                self._expires_at = now + ttl
                return {"ok": True, "owner": owner, "label": label, "expires_in_s": round(ttl, 2)}

            return {
                "ok": False,
                "busy": True,
                "error": t("cursor_busy", who=self._label or self._owner),
                "held_by": self._owner,
                "held_label": self._label,
                "expires_in_s": round(max(0.0, self._expires_at - now), 2),
                "queue": list(self._waiters),
            }

    def release(self, owner: str, force: bool = False) -> dict[str, Any]:
        with self._cond:
            now = time.monotonic()
            self._purge_expired_unlocked(now)
            if self._owner is None:
                return {"ok": True, "released": False, "owner": None}
            if not force and self._owner != owner:
                return {
                    "ok": False,
                    "busy": True,
                    "error": t("release_denied", who=self._label or self._owner),
                    "held_by": self._owner,
                    "held_label": self._label,
                    "expires_in_s": round(max(0.0, self._expires_at - now), 2),
                }
            prev = self._owner
            self._owner = None
            self._label = None
            self._acquired_at = 0.0
            self._expires_at = 0.0
            self._cond.notify_all()
            return {"ok": True, "released": True, "previous_owner": prev}


class VoiceSign:
    """The pill and the Esc watcher of a spoken command, as `voice.Voice` sees them."""

    def __init__(self, daemon: "BlueCursorDaemon") -> None:
        self._daemon = daemon

    def open(self) -> str | None:
        d = self._daemon
        # A watcher of its own: it never grabs, or the key could not come up again.
        d._maybe_apply_profile({"profile": d._voice.agent.profile})  # its colour and icon
        if not d._voice_watch.acquire():
            return "esc"
        try:
            d._run_on_gtk(d.overlay.activate)
        except Exception:
            return "screen"
        return None

    def show(self, text: str) -> None:
        d = self._daemon
        if not d.overlay.state.active:  # the agent said stop; the answer still needs showing
            d._run_on_gtk(d.overlay.activate)
        d._run_on_gtk(lambda: d.overlay.set_voice_hint(text))

    def close(self) -> None:
        d = self._daemon
        d._voice_watch.release()
        d._run_on_gtk(lambda: d.overlay.set_voice_hint(""))
        d._end_session(restore_pointer=False)


class BlueCursorDaemon:
    """Single-instance daemon owning the overlay windows and EIS input session."""

    def __init__(self, show_badge: bool = False) -> None:
        self.overlay = OverlayManager(show_badge=show_badge)
        backend = detect_compositor_backend()
        bridge_cls = HyprlandBridge if backend == "hyprland" else KWinBridge
        self.kwin: Any = bridge_cls(
            on_user_cursor=self._on_user_cursor,
            on_dbus_start=self._on_dbus_start,
            on_dbus_stop=lambda: self.overlay.deactivate(),
        )
        self.driver = InputDriver(self.kwin)

        self.user_cursor: tuple[float, float] | None = None
        self._injecting = False
        self._suppress_until = 0.0
        self._hovering = False
        self._pre_hover_cursor: tuple[float, float] | None = None
        self._user_moved_since_hover = False
        self._action_lock = threading.Lock()
        self._lease = MultiAILease()
        self._clock = time.monotonic
        # Keyboard and mouse stay with the user unless BLUECURSOR_LOCK=1; Esc is heard either way.
        grabs = os.environ.get("BLUECURSOR_LOCK", "").strip() == "1"
        self._lock = InputLock(
            functools.partial(default_spawn, grabs), self._on_lock_released,
            idle_s=IDLE_RELEASE_SEC if grabs else WATCH_IDLE_SEC, grabs=grabs,
        )
        self._interrupted_until = 0.0
        self._held_keys: set[str] = set()
        self._lock_shown = False  # the sign currently says input is locked
        self._permissions = AppPermissions()
        self._ask_apps = os.environ.get("BLUECURSOR_ASK", "").strip() == "1"  # ask before each app
        self._dialog = ApprovalDialog()
        self._awaiting_approval = False
        self._esc_count = 0
        self._holding = False  # a session kept only so the cursor stays
        self._voice_watch = InputLock(
            functools.partial(default_spawn, False), self._on_lock_released,
            idle_s=float("inf"), grabs=False,  # released when the command ends, not by idling
        )
        self._voice_agents = {"claude": ClaudeAgent(), "agy": AgyAgent()}
        self._voice = Voice(Recorder(), AgyTranscriber(), self._voice_agents["claude"], VoiceSign(self))
        self._last_command = 0.0
        self._cmd_epoch = threading.local()  # Esc presses seen when this command arrived
        self._keys_lock = threading.RLock()  # an input call and Esc's key release take turns
        self._spaces: dict[str, ShotSpace] = {}  # per MCP client: its last screenshot
        self._observing: dict[str, Any] | None = None  # the "before" of the action under way
        self._stop_event = threading.Event()
        self._server_sock: socket.socket | None = None

    def _interrupted(self) -> bool:
        if self._clock() < self._interrupted_until:
            return True
        # Esc cancels what was already under way, however long it goes on for.
        return getattr(self._cmd_epoch, "value", self._esc_count) != self._esc_count

    def _inject(self, send: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Send one input unless the user has taken control back."""
        with self._keys_lock:
            if self._interrupted():
                return _interrupt_result()
            return send()

    def _key_state(self, name: str, pressed: bool) -> dict[str, Any]:
        res = self.driver.key_state(name, pressed)
        if res.get("ok"):
            (self._held_keys.add if pressed else self._held_keys.discard)(name)
        return res

    def _set_hint(self, text: str) -> None:
        self._run_on_gtk(lambda: self.overlay.set_lock_hint(text))

    def _show_lock_state(self, locked: bool) -> None:
        th = self.overlay.state.theme
        if self._lock.grabs:
            text = lock_hint(th.name, th.label) if locked else t("lock_failed")
        else:
            # With the agent's icon on the pill there is no need to name it.
            short = t("watch_hint_short") if self.overlay.has_icon() else t("watch_hint", label=th.label)
            text = short if locked else t("watch_failed")
        self._set_hint(text)
        self._lock_shown = locked

    def _release_held_keys(self) -> None:
        with self._keys_lock:
            for key in list(self._held_keys):
                try:
                    self.driver.key_state(key, False)
                except Exception:
                    pass
            self._held_keys.clear()

    def _on_dbus_start(self) -> None:
        self._last_command = self._clock()
        self.overlay.activate(t("takeover"))

    def _batch_opens_session(self, req: dict[str, Any]) -> bool:
        """Whether this batch is the one to let go of input when it ends."""
        return (
            bool(req.get("auto_session", False)) and not req.get("silent")
            and (self._holding or not self.overlay.state.active)
        )

    def _end_session(self, restore_pointer: bool = True, keep_overlay: bool = False) -> None:
        self._release_held_keys()
        if (
            restore_pointer
            and self._hovering
            and self._pre_hover_cursor is not None
            and not self._user_moved_since_hover
        ):
            self._injecting = True
            self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
            try:
                self.driver.move_abs(*self._pre_hover_cursor)
            finally:
                self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
                self._injecting = False
        self._hovering = False
        self._pre_hover_cursor = None
        self._lock_shown = False
        self._lock.release()
        self._permissions.reset()
        # Kept: the cursor stays where it is while the model thinks about what it saw.
        self._holding = keep_overlay
        if not keep_overlay:
            self._run_on_gtk(self.overlay.deactivate)

    def _on_lock_released(self, reason: str) -> None:
        """The grab helper let go on its own (called from its reader thread)."""
        if reason not in ("esc", "max"):
            return
        if reason == "esc":
            self._esc_count += 1
            self._interrupted_until = self._clock() + INTERRUPT_BLOCK_SEC
            self._voice.cancel()
        self._end_session(restore_pointer=False)
        holder = self._lease.holder()
        if holder is not None:
            self._lease.release(holder, force=True)

    def _tick_lock(self) -> bool:
        self._lock.tick()
        self._voice_watch.tick()
        if (
            self.overlay.state.active
            and not self._voice.busy  # listening and thinking are not silence
            and self._clock() - self._last_command > SESSION_IDLE_SEC
            and self._action_lock.acquire(blocking=False)  # a running command is not silence
        ):
            try:
                self._end_session(restore_pointer=False)  # the user may be using the pointer
            finally:
                self._action_lock.release()
        # Also catches drops nobody asked for: heartbeat, helper crash, backstop.
        if self._lock_shown and not self._lock.held:
            self._lock_shown = False
            self._release_held_keys()
            if self.overlay.state.active:
                self._set_hint(t("lock_paused" if self._lock.grabs else "watch_failed"))
        return True  # keep the GLib timer

    def _on_user_cursor(self, x: float, y: float) -> None:
        now = time.monotonic()
        if self._injecting or now < self._suppress_until:
            return
        self.user_cursor = (x, y)
        if self._hovering:
            self._user_moved_since_hover = True
            self._hovering = False

    def _fresh_user_cursor(self) -> tuple[float, float] | None:
        if (
            not self._injecting
            and time.monotonic() >= self._suppress_until
            and hasattr(self.kwin, "get_cursor_pos")
        ):
            pos = self.kwin.get_cursor_pos()
            if pos is not None:
                self.user_cursor = pos
        return self.user_cursor

    def _clamp_xy(self, x: float, y: float) -> tuple[float, float]:
        ox = float(getattr(self.driver, "screen_origin_x", 0))
        oy = float(getattr(self.driver, "screen_origin_y", 0))
        w = max(1, self.driver.screen_width)
        h = max(1, self.driver.screen_height)
        return (max(ox, min(ox + float(w - 1), float(x))), max(oy, min(oy + float(h - 1), float(y))))

    def _resolve_target_xy(self, req: dict[str, Any], default_current: bool = False) -> tuple[float, float]:
        has_xy = "x" in req and "y" in req and req["x"] is not None and req["y"] is not None
        win_q = req.get("window")
        if win_q and not has_xy:
            # Default to window center if only window is given
            _, _, win = self.kwin.resolve_window_point(0.5, 0.5, window_query=str(win_q), norm=True, focus=bool(req.get("focus", True)))
            assert win is not None
            return self._clamp_xy(win["cx"], win["cy"])
        if not has_xy:
            if default_current:
                return self._clamp_xy(self.overlay.state.cursor_x, self.overlay.state.cursor_y)
            raise ValueError("Missing target coordinates (x, y)")
        if win_q:
            ax, ay, _ = self.kwin.resolve_window_point(
                float(req["x"]),
                float(req["y"]),
                window_query=str(win_q),
                norm=bool(req.get("norm", False)),
                focus=bool(req.get("focus", True)),
            )
            return self._clamp_xy(ax, ay)
        return self._clamp_xy(float(req["x"]), float(req["y"]))

    def _wait_window_match(self, query: str, timeout_ms: int = 4000, focus: bool = True) -> dict[str, Any]:
        q = query.strip().lower()
        deadline = time.monotonic() + max(0.05, timeout_ms / 1000.0)
        while True:
            for win in self.kwin.list_windows():
                cls = str(win.get("cls", "")).lower()
                cap = str(win.get("caption", "")).lower()
                if q in cls or q in cap:
                    if focus:
                        focused = self.kwin.focus_window(query)
                        if focused.get("found"):
                            return {"ok": True, "found": True, **focused}
                    return {"ok": True, "found": True, **win}
            if time.monotonic() >= deadline:
                return {"ok": False, "found": False, "timeout": True, "query": query}
            time.sleep(0.035)

    def _perform_click(
        self,
        x: float,
        y: float,
        button: str = "left",
        count: int = 1,
        dur: int | None = None,
        instant: bool = False,
        keep_pointer: bool = False,
        silent: bool = False,
        req: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.driver.ensure_connected()
        x, y = self._clamp_xy(x, y)
        label = {
            ("left", 1): t("clicking"),
            ("left", 2): t("double_clicking"),
            ("right", 1): t("right_clicking"),
            ("middle", 1): t("middle_clicking"),
        }.get((button, count), t("clicking"))

        if self._interrupted():
            return _interrupt_result()
        refusal = self._refuse_app(req or {}, (x, y))
        if refusal:
            return refusal
        if not silent:
            eff_dur = 0 if instant else dur
            self._glide_and_wait(x, y, eff_dur, label)
            if self._interrupted():
                return _interrupt_result()
            self._run_on_gtk(lambda: self.overlay.trigger_click(x, y, style=button, double=(count > 1)))

        restore_to = None if keep_pointer else self._fresh_user_cursor()
        self._injecting = True
        self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
        try:
            res = self._inject(lambda: self.driver.click(
                x, y, button_name=button, count=count, restore_to=restore_to
            ))
            self._hovering = keep_pointer
        finally:
            self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
            self._injecting = False
        res.update({"x": x, "y": y, "button": button, "count": count})
        return res

    def _run_on_gtk(self, fn: Any) -> Any:
        if threading.current_thread() is threading.main_thread():
            return fn()  # already on the GTK thread: waiting for it would deadlock
        done = threading.Event()
        box: dict[str, Any] = {}

        def wrapper() -> bool:
            try:
                box["res"] = fn()
            except Exception as exc:
                box["err"] = exc
            finally:
                done.set()
            return False

        GLib.idle_add(wrapper)
        done.wait()
        if "err" in box:
            raise box["err"]
        return box.get("res")

    def _glide_and_wait(self, x: float, y: float, duration_ms: int | None, status: str | None = None) -> None:
        arrived = threading.Event()

        def start_glide() -> None:
            if not self.overlay.state.active:
                self.overlay.activate(status or t("takeover"))
            elif status:
                self.overlay.set_status(status)
            dur = _adaptive_duration_ms(
                self.overlay.state.cursor_x,
                self.overlay.state.cursor_y,
                x,
                y,
                duration_ms,
            )
            self.overlay.glide_to(x, y, dur, on_done=arrived.set)

        self._run_on_gtk(start_glide)
        arrived.wait(timeout=5.0)

    def _maybe_apply_profile(self, req: dict[str, Any]) -> None:
        if "profile" not in req and "label" not in req and "color" not in req:
            return
        prof = req.get("profile")
        lbl = req.get("label")
        col = req.get("color")
        target = resolve_ai_theme(prof, lbl, col)
        if target != self.overlay.state.theme:
            self._run_on_gtk(lambda: self.overlay.set_profile(prof, lbl, col))

    def _caller_identity(self, req: dict[str, Any]) -> tuple[str, str]:
        th = resolve_ai_theme(req.get("profile"), req.get("label"), req.get("color"))
        owner = str(req.get("owner") or th.name)
        label = str(req.get("label") or th.label)
        return owner, label

    def handle_command(self, req: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._handle_command(req)
        finally:
            if str(req.get("cmd", "")).lower() not in ("ping", "status"):
                self._last_command = self._clock()

    def _handle_command(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = str(req.get("cmd", "")).lower()
        self._cmd_epoch.value = self._esc_count
        if cmd == "shutdown":
            with self._action_lock:
                return self._dispatch_unlocked(req)

        if cmd in ("ping", "status"):
            # Never wait behind a running command: a silent daemon looks dead.
            if cmd == "status" and self._action_lock.acquire(blocking=False):
                try:
                    if self._lease.holder() in (None, self._caller_identity(req)[0]):
                        self._maybe_apply_profile(req)
                finally:
                    self._action_lock.release()
            return self._run_cmd(req)

        # The push-to-talk key: it takes no lock, the agent it starts takes them itself.
        if cmd == "voice_start":
            name = str(req.get("agent") or os.environ.get("BLUECURSOR_VOICE_AGENT") or "claude")
            if name not in self._voice_agents:
                return {"ok": False, "error": f"unknown voice agent: {name} (claude or agy)"}
            self._interrupted_until = 0.0  # a new instruction from the user
            return self._voice.start(self._voice_agents[name])
        if cmd == "voice_stop":
            return self._voice.stop()

        if cmd not in ALLOWED_WHEN_INTERRUPTED and self._interrupted():
            return _interrupt_result()
        # Checked before any lock: the asking command holds them all while it waits.
        if self._awaiting_approval and cmd not in READONLY_CMDS:
            return {"ok": False, "error": t("approval_pending")}

        caller, caller_label = self._caller_identity(req)
        force = bool(req.get("force", False))
        wait_ms = int(req.get("wait_lock_ms", 5000))
        ttl_sec = float(req.get("ttl_sec", 30.0))

        if cmd in READONLY_CMDS:
            with self._action_lock:
                holder = self._lease.holder()
                if holder is None or holder == caller:
                    self._maybe_apply_profile(req)
                return self._dispatch_unlocked(req)

        if cmd == "unlock":
            return self._lease.release(caller, force=force)

        if cmd == "lock":
            acq = self._lease.acquire(caller, caller_label, ttl_sec=ttl_sec, wait_ms=wait_ms, force=force)
            if not acq.get("ok"):
                return acq
            with self._action_lock:
                self._maybe_apply_profile(req)
            return {**acq, "lock": self._lease.status()}

        if cmd == "stop":
            holder = self._lease.holder()
            if holder is not None and holder != caller and not force:
                acq = self._lease.acquire(caller, caller_label, ttl_sec=5.0, wait_ms=wait_ms, force=False)
                if not acq.get("ok"):
                    return acq
            with self._action_lock:
                try:
                    return self._dispatch_unlocked(req)
                finally:
                    self._lease.release(caller, force=True)

        # All other mutating commands acquire/refresh the Multi-AI FIFO lease first
        acq = self._lease.acquire(caller, caller_label, ttl_sec=ttl_sec, wait_ms=wait_ms, force=force)
        if not acq.get("ok"):
            return acq
        with self._action_lock:
            self._maybe_apply_profile(req)
            opens = cmd == "batch" and self._batch_opens_session(req)
            try:
                return self._dispatch_unlocked(req)
            finally:
                if opens:
                    self._lease.release(caller, force=True)

    def _dispatch_unlocked(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = str(req.get("cmd", "")).lower()
        if cmd not in ALLOWED_WHEN_INTERRUPTED and self._interrupted():
            return _interrupt_result()
        locked = False
        if cmd in LOCKING_CMDS or cmd == "start":
            self._holding = False  # a session someone means to keep, input and all
        if cmd in LOCKING_CMDS:
            locked = self._lock.acquire()
            if self._interrupted():  # Esc arrived while grabbing
                self._lock.release()
                return _interrupt_result()
            # Never hold input without a visible sign, silent commands included.
            if locked and not self.overlay.state.active:
                self._run_on_gtk(self.overlay.activate)
            self._show_lock_state(locked)
        # A batch converts step by step, not as a whole.
        key = None
        if req.get("space") == "screenshot" and cmd != "batch":
            key = str(req.get("client_id") or self._caller_identity(req)[0])
            req = self._to_desktop(cmd, req, self._spaces.get(key, ShotSpace()))
        with self._lock.busy():
            before = self._look_before(req) if cmd in OBSERVED_CMDS else None
            if before is not None:
                self._observing = before
            res = self._run_cmd(req)
            if before is not None and res.get("ok"):
                seen = self._look_after(req, before)
                if seen is not None:
                    res["observed"] = seen
            if before is not None:
                self._observing = None
        if key is not None:
            res = self._to_caller(cmd, req, key, res)
        if cmd in LOCKING_CMDS:
            if self._interrupted():
                self._lock.release()
                return _interrupt_result()
            res["input_locked"] = self._lock.grabs and self._lock.held
        return res

    def _refuse_app(self, req: dict[str, Any], *points: tuple[float, float]) -> dict[str, Any] | None:
        """None if the user allows the app(s) this input would reach, else the refusal.

        With points, the windows under them; without, the focused window.
        Only asks with BLUECURSOR_ASK=1.
        """
        if not self._ask_apps:
            return None

        def targets() -> list[str | None]:
            windows = self.kwin.list_windows()
            if points:
                return [app_at(windows, x, y) or t("desktop") for x, y in points]
            return [active_app(windows)]

        before = targets()
        if None in before:
            return {"ok": False, "error": t("no_focus")}
        agent = self._caller_identity(req)[1]
        asked = False
        for app in dict.fromkeys(before):
            allowed = self._permissions.check(f"{agent}:{app}")
            if allowed is None:
                allowed = self._ask_user(req, agent, app)
                self._permissions.record(f"{agent}:{app}", allowed)
                asked = True
            if not allowed:
                return {"ok": False, "error": t("denied", app=app), "denied": app}
        # The user had control while answering and may have switched windows.
        if asked and targets() != before:
            return {"ok": False, "error": t("window_changed")}
        return None

    def _ask_user(self, req: dict[str, Any], agent: str, app: str) -> bool:
        self._awaiting_approval = True
        allowed = False
        try:
            self._lock_shown = False
            self._lock.release()
            self._set_hint(t("lock_asking"))
            allowed = self._dialog.ask(agent, app)
            return allowed
        finally:
            self._awaiting_approval = False
            self._lease.acquire(*self._caller_identity(req), wait_ms=0)
            if allowed:
                self._show_lock_state(self._lock.acquire())
                self._retake_before()
            else:
                self._set_hint(t("lock_free"))  # refused: input stays free

    def _caller_space(self, req: dict[str, Any]) -> ShotSpace:
        if req.get("space") != "screenshot":
            return ShotSpace()
        return self._spaces.get(str(req.get("client_id") or self._caller_identity(req)[0]), ShotSpace())

    def _grab(self, clean: bool = False) -> Any:
        """One frame to compare: our overlay held still, or with `clean` not there at all."""
        active = self.overlay.state.active
        clean = clean or (active and self.overlay.appearing())  # half drawn it cannot be compared
        switch = self.overlay.set_screenshot_hidden if clean else self.overlay.set_observing
        if active:
            self._run_on_gtk(lambda: switch(True))
            time.sleep(0.045)
        try:
            shot = capture_screen_image()
            marks = self.overlay.marks() if active and not clean else []
            shot.info["marks"] = {(key, tuple(box)) for key, box in marks}
            return shot
        finally:
            if active:
                self._run_on_gtk(lambda: switch(False))

    def _without_marks(self, *shots: Any, moved_only: bool = True) -> list[Any]:
        """The shots with our own drawing painted out where it would read as a change."""
        before, after = shots[0].info.get("marks", set()), shots[-1].info.get("marks", set())
        ox, oy = self.driver.screen_origin_x, self.driver.screen_origin_y
        boxes = [(x - ox, y - oy, w, h) for _key, (x, y, w, h) in (before ^ after if moved_only else before)]
        return [blank(shot, boxes) for shot in shots]

    def _focused_window(self) -> dict[str, str] | None:
        for w in self.kwin.list_windows():
            if w.get("active"):
                return {"cls": str(w.get("cls") or ""), "caption": str(w.get("caption") or "")}
        return None

    def _hider(self, req: dict[str, Any]) -> Callable[[Any], Any]:
        """Paint out the window the calling agent runs in: its spinner is not our doing.

        Not when that window has the focus, since then it is what the agent works on.
        """
        pids = _ancestors(req.get("client_id"))
        windows = [w for w in self.kwin.list_windows() if not w.get("minimized")]
        own = [w for w in windows if w.get("pid") in pids]
        if not own or any(w.get("active") for w in own):
            return lambda frame: frame

        def box(w: dict[str, Any]) -> tuple[int, int, int, int]:
            return (int(w["x"]) - self.driver.screen_origin_x, int(w["y"]) - self.driver.screen_origin_y,
                    int(w["w"]), int(w["h"]))

        boxes = [box(w) for w in own]
        keep = next((box(w) for w in windows if w.get("active")), None)
        return lambda frame: blank(frame, boxes, keep)

    def _retake_before(self) -> None:
        """The user had control during a question: what moved then is not our doing."""
        before = self._observing
        if before is None or "frame" not in before:
            return
        try:  # let the dialog leave the screen first
            wait_until_still(
                capture_screen_image, clock=self._clock, sleep=time.sleep,
                interrupted=self._interrupted, react_s=0.3,
            )
            before.update(window=self._focused_window(), frame=self._grab())
        except Exception as exc:
            before["error"] = str(exc)

    def _look_before(self, req: dict[str, Any]) -> dict[str, Any] | None:
        """What `_look_after` compares against; None if the caller did not ask."""
        if req.get("observe") not in ("auto", "text"):
            return None
        try:
            return {"window": self._focused_window(), "frame": self._grab()}
        except Exception as exc:
            return {"error": str(exc)}

    def _look_after(self, req: dict[str, Any], before: dict[str, Any]) -> dict[str, Any] | None:
        """What changed, in desktop pixels; None if the user took control back.

        The input has already been sent, so a failure here is reported, not raised.
        """
        if "error" in before:
            return {"error": before["error"]}
        started = self._clock()
        try:
            hide = self._hider(req)
            settled = wait_until_still(
                lambda: hide(capture_screen_image()),
                clock=self._clock, sleep=time.sleep, interrupted=self._interrupted,
            )
            if settled is None:
                return None
            frame = self._grab()
            old, new = self._without_marks(before["frame"], frame)
            diff = effect(hide(old), hide(new))
            if diff is None and before["frame"].info.get("marks", set()) != frame.info.get("marks", set()):
                # Nothing outside the cursor: hide it once and look where it now is.
                frame = self._grab(clean=True)
                old, new = self._without_marks(before["frame"], frame, moved_only=False)
                diff = effect(hide(old), hide(new))
            seen: dict[str, Any] = {
                "changed": diff is not None,
                "settled": settled,
                "waited_ms": round((self._clock() - started) * 1000),
            }
            window = self._focused_window()
            if window and window != before["window"]:
                seen["window"] = window
            if diff is not None:
                x, y, w, h = diff["bbox"]
                seen["bbox"] = [self.driver.screen_origin_x + x, self.driver.screen_origin_y + y, w, h]
                seen["percent"] = diff["percent"]
                if req["observe"] == "auto":
                    seen["view"] = self._save_view(req, frame, diff["bbox"])
            return seen
        except Exception as exc:
            return {"error": str(exc)}

    def _save_view(self, req: dict[str, Any], frame: Any, bbox: list[int]) -> str:
        """The changed part, with rulers in the caller's screenshot pixels."""
        x, y, w, h = view_box(bbox, frame.size)
        space = self._caller_space(req)
        crop = frame.crop((x, y, x + w, y + h))
        if abs(space.scale - 1.0) > 0.01:
            crop = crop.resize((round(w * space.scale), round(h * space.scale)))
        left, top = space.to_image(self.driver.screen_origin_x + x, self.driver.screen_origin_y + y)
        path = RUNTIME_DIR / f"observed-{int(req.get('client_id') or 0)}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        ruled(crop, round(left), round(top)).save(path, compress_level=1)
        return str(path)

    def _expectation_met(
        self, expect: dict[str, Any], before: Any, space: ShotSpace, req: dict[str, Any]
    ) -> bool | None:
        """Wait for `expect`, then for the screen to stop moving. None if interrupted."""
        timeout_ms = min(EXPECT_MAX_MS, int(expect.get("timeout_ms", EXPECT_DEFAULT_MS)))
        deadline = self._clock() + timeout_ms / 1000.0
        region = space.region_to_desktop(expect["region"]) if "region" in expect else None
        while not self._interrupted():
            hide = self._hider(req)
            met = self._shows(expect, before, region, hide)
            if not met and "text" in expect and self._clock() >= deadline:
                met = self._shows(expect, before, region, hide, clean=True)  # it may be under the cursor
            if met:
                still = wait_until_still(
                    lambda: hide(capture_screen_image()), clock=self._clock, sleep=time.sleep,
                    interrupted=self._interrupted, react_s=0.0,
                )
                return None if still is None else True
            if self._clock() >= deadline:
                return False
            # Each look costs a capture, and often OCR: not too often.
            time.sleep(0.1 if "window" in expect else 0.4)
        return None

    def _shows(
        self, expect: dict[str, Any], before: Any, region: tuple[int, int, int, int] | None,
        hide: Callable[[Any], Any], clean: bool = False,
    ) -> bool:
        if "window" in expect:
            focused = self._focused_window() or {}
            wanted = expect["window"].strip().lower()
            return any(wanted in value.lower() for value in focused.values())
        frame = self._grab(clean)
        if region is None:
            old, new = self._without_marks(before, frame)
            diff = effect(hide(old), hide(new))
            if "change" in expect or diff is None:
                return diff is not None
            x, y, w, h = view_box(diff["bbox"], frame.size)  # only read what is new
        else:
            x, y = region[0] - self.driver.screen_origin_x, region[1] - self.driver.screen_origin_y
            w, h = region[2], region[3]
        ocr = find_text_targets(
            frame.crop((x, y, x + w, y + h)), query=expect["text"],
            offset_x=self.driver.screen_origin_x + x, offset_y=self.driver.screen_origin_y + y,
        )
        if not ocr.get("ok"):
            raise RuntimeError(ocr.get("error") or "OCR failed")
        return bool(ocr.get("matches"))

    def _run_step(self, step: dict[str, Any]) -> dict[str, Any]:
        """One batch step and, if it has one, its expectation."""
        expect = step.pop("expect", None)
        if expect is None:
            return self._dispatch_unlocked(step)
        problem = _expect_problem(expect)
        if problem:
            return {"ok": False, "error": problem}
        space = self._caller_space(step)
        needs_frame = "change" in expect or ("text" in expect and "region" not in expect)
        before = self._grab() if needs_frame else None
        if step.get("cmd"):
            res = self._dispatch_unlocked(step)
        else:
            time.sleep(float(step.get("wait_ms", 0)) / 1000.0)
            res = {"ok": True}
        if _step_failed(str(step.get("cmd", "")), res):
            return res
        met = self._expectation_met(expect, before, space, step)
        if met is None:
            return _interrupt_result()
        if not met:
            error = f"expectation not met: {json.dumps(expect, ensure_ascii=False)}"
            return {**res, "ok": False, "error": error}
        return res

    def _to_desktop(self, cmd: str, req: dict[str, Any], space: ShotSpace) -> dict[str, Any]:
        out = dict(req)
        if out.get("region") and not out.get("window"):
            out["region"] = space.region_to_desktop(out["region"])
        pairs = [("x1", "y1"), ("x2", "y2")] if cmd == "drag" else [("x", "y")]
        for kx, ky in pairs:
            # With `window`, x/y are relative to that window and stay as given.
            if not out.get("window") and out.get(kx) is not None and out.get(ky) is not None:
                out[kx], out[ky] = space.to_desktop(out[kx], out[ky])
        return out

    def _to_caller(self, cmd: str, req: dict[str, Any], key: str, res: dict[str, Any]) -> dict[str, Any]:
        """Move the caller to a new screenshot's space and express results in it."""
        desktop = (self.driver.screen_origin_x, self.driver.screen_origin_y)
        if cmd == "screenshot" and res.get("ok"):
            region = res.pop("region", None)
            origin = (region[0], region[1]) if region else desktop
            self._spaces[key] = ShotSpace(*origin, float(req.get("scale") or 1.0))
        elif cmd == "context" and res.get("screenshot_path"):
            win = res.get("active_window")
            self._spaces[key] = ShotSpace(*((win["x"], win["y"]) if win else desktop))
        if cmd == "localize":
            return {**res, "obj": localize(res.get("obj"), self._spaces.get(key, ShotSpace()))}
        return localize(res, self._spaces.get(key, ShotSpace()))

    def _run_cmd(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = str(req.get("cmd", "")).lower()
        if True:
            if cmd == "ping":
                return {"ok": True, "pong": True, "active": self.overlay.state.active}

            if cmd == "profiles":
                return {
                    "ok": True,
                    "current": self.overlay.state.theme.name,
                    "profiles": {
                        k: {
                            "label": v.label,
                            "hex": "#{:02X}{:02X}{:02X}".format(
                                int(v.primary_rgb[0] * 255),
                                int(v.primary_rgb[1] * 255),
                                int(v.primary_rgb[2] * 255),
                            ),
                        }
                        for k, v in AI_PROFILES.items()
                    },
                }

            if cmd == "windows":
                return {"ok": True, "windows": self.kwin.list_windows()}

            if cmd == "focus":
                query = str(req.get("query") or "")
                if not query:
                    return {"ok": False, "error": "focus requires query"}
                return self.kwin.focus_window(query)

            if cmd == "launch":
                app_name = str(req.get("app") or req.get("query") or "")
                res = launch_application(app_name)
                if not res.get("ok"):
                    return res
                if bool(req.get("wait_window", True)):
                    win_q = str(req.get("window_query") or app_name)
                    wait_res = self._wait_window_match(
                        win_q,
                        timeout_ms=int(req.get("timeout_ms") or 4000),
                        focus=True,
                    )
                    res["window"] = wait_res if wait_res.get("found") else None
                return res

            if cmd == "wait_window":
                query = str(req.get("query") or "")
                if not query:
                    return {"ok": False, "error": "wait_window requires query"}
                return self._wait_window_match(
                    query,
                    timeout_ms=int(req.get("timeout_ms") or 5000),
                    focus=bool(req.get("focus", True)),
                )

            if cmd in ("find_text", "click_text"):
                query = str(req.get("query") or "")
                win_q = req.get("window")
                region: tuple[int, int, int, int] | None = None
                if win_q:
                    if self._interrupted():
                        return _interrupt_result()
                    win = self.kwin.focus_window(str(win_q))
                    if not win.get("found") or not win.get("ok", True):
                        error = win.get("error") or f"Window not found: {win_q}"
                        return {"ok": False, "error": error, "matches": []}
                    region = (int(win["x"]), int(win["y"]), int(win["w"]), int(win["h"]))
                elif req.get("region"):
                    reg = req["region"]
                    if isinstance(reg, str):
                        parts = [int(float(v.strip())) for v in reg.split(",")]
                        region = (parts[0], parts[1], parts[2], parts[3])
                    elif isinstance(reg, (list, tuple)) and len(reg) == 4:
                        region = (int(reg[0]), int(reg[1]), int(reg[2]), int(reg[3]))
                img = capture_screen_image(region=region)
                off_x = region[0] if region else 0
                off_y = region[1] if region else 0
                ocr = find_text_targets(img, query=query, offset_x=off_x, offset_y=off_y)
                if cmd == "find_text" or not ocr.get("ok"):
                    return ocr
                matches = ocr.get("matches") or []
                idx = int(req.get("index", 0))
                if idx < 0 or idx >= len(matches):
                    return {"ok": False, "error": f"Text not found on screen: {query}", "matches": matches}
                target = matches[idx]
                click_res = self._perform_click(
                    float(target["x"]),
                    float(target["y"]),
                    button=str(req.get("button", "left")),
                    count=int(req.get("count", 1)),
                    dur=req.get("duration_ms"),
                    instant=bool(req.get("instant", False)),
                    keep_pointer=bool(req.get("keep_pointer", False)),
                    silent=bool(req.get("silent", False)),
                    req=req,
                )
                click_res["matched"] = target
                return click_res

            if cmd in ("ui_tree", "find_ui", "click_ui"):
                query = str(req.get("query") or "")
                app_q = str(req.get("app") or "")
                ui_res = find_ui_elements(query=query, app_query=app_q)
                if cmd in ("ui_tree", "find_ui") or not ui_res.get("ok"):
                    return ui_res
                elements = ui_res.get("elements") or []
                idx = int(req.get("index", 0))
                if idx < 0 or idx >= len(elements):
                    return {"ok": False, "error": f"UI element not found: {query}", "elements": elements[:10]}
                target = elements[idx]
                click_res = self._perform_click(
                    float(target["x"]),
                    float(target["y"]),
                    button=str(req.get("button", "left")),
                    count=int(req.get("count", 1)),
                    dur=req.get("duration_ms"),
                    instant=bool(req.get("instant", False)),
                    keep_pointer=bool(req.get("keep_pointer", False)),
                    silent=bool(req.get("silent", False)),
                    req=req,
                )
                click_res["matched"] = target
                return click_res

            if cmd == "batch":
                steps = req.get("steps") or []
                silent = bool(req.get("silent", False))
                instant = bool(req.get("instant", False))
                # Only let go of a session this batch opened itself.
                auto_session = self._batch_opens_session(req)
                failure: dict[str, Any] = {}
                results: list[dict[str, Any]] = []
                if auto_session:
                    results.append(self._dispatch_unlocked({"cmd": "start"}))
                observed: dict[str, Any] | None = None
                try:
                    before = self._observing = self._look_before(req)
                    for index, item in enumerate(steps):
                        try:
                            if "wait_ms" in item and "cmd" not in item and "expect" not in item:
                                time.sleep(float(item["wait_ms"]) / 1000.0)
                                res = {"ok": True, "waited_ms": item["wait_ms"]}
                            else:
                                step = dict(item)
                                step.pop("observe", None)  # the batch looks once, as a whole
                                for key in BATCH_INHERITED:
                                    if key in req:
                                        step.setdefault(key, req[key])
                                if silent:
                                    step.setdefault("silent", True)
                                if instant:
                                    step.setdefault("instant", True)
                                if step.get("cmd") == "screenshot" and not step.get("path"):
                                    step["path"] = str(RUNTIME_DIR / f"batch-{index}.png")
                                res = self._run_step(step)
                        except Exception as exc:
                            res = {"ok": False, "error": str(exc)}
                        results.append(res)
                        if _step_failed(str(item.get("cmd", "")), res):
                            failure = {
                                "failed_step": index,
                                "skipped": len(steps) - index - 1,
                                "error": res.get("error") or f"step {index} failed",
                            }
                            break
                    if before is not None and not self._interrupted():
                        observed = self._look_after(req, before)
                    self._observing = None
                finally:
                    if auto_session:
                        self._end_session(keep_overlay=True)
                reply = {"ok": not failure, **failure, "results": results}
                if observed is not None:
                    reply["observed"] = localize(observed, self._caller_space(req))
                return reply

            if cmd == "status":
                self.driver.refresh_geometry()
                cur_user = self._fresh_user_cursor()
                return {
                    "ok": True,
                    "version": __version__,
                    "locks_input": self._lock.grabs,
                    "asks_apps": self._ask_apps,
                    "active": self.overlay.state.active,
                    "backend": getattr(self.kwin, "backend_name", "kwin"),
                    "profile": self.overlay.state.theme.name,
                    "label": self.overlay.state.theme.label,
                    "ai_cursor": [round(self.overlay.state.cursor_x, 1), round(self.overlay.state.cursor_y, 1)],
                    "user_cursor": list(cur_user) if cur_user else None,
                    "screen": [self.driver.screen_width, self.driver.screen_height],
                    "layout": self.driver.keyboard_layout,
                    "badge": self.overlay.state.show_badge,
                    "lock": self._lease.status(),
                }

            if cmd == "context":
                shot_path = req.get("screenshot")
                clean = bool(req.get("clean", True))
                hid = False
                if shot_path and clean and self.overlay.state.active:
                    self._run_on_gtk(lambda: self.overlay.set_screenshot_hidden(True))
                    hid = True
                    time.sleep(0.045)
                try:
                    return collect_context(
                        self.kwin,
                        include_ocr=bool(req.get("ocr", True)),
                        include_ui=bool(req.get("ui", True)),
                        include_clipboard=bool(req.get("clipboard", True)),
                        screenshot_path=str(shot_path) if shot_path else None,
                        clean_screenshot=clean,
                        lock_state=self._lease.status(),
                        grid_local=req.get("space") == "screenshot",
                    )
                finally:
                    if hid:
                        self._run_on_gtk(lambda: self.overlay.set_screenshot_hidden(False))

            if cmd == "start":
                info = self.driver.ensure_connected()
                self.driver.refresh_geometry()
                th = self.overlay.state.theme
                status_text = req.get("status") or t("second_cursor", label=th.label)
                badge = req.get("badge")
                def _act() -> None:
                    if badge is not None:
                        self.overlay.set_badge_visible(bool(badge))
                    self.overlay.activate(str(status_text))
                self._run_on_gtk(_act)
                return {
                    "ok": True,
                    "active": True,
                    "backend": getattr(self.kwin, "backend_name", "kwin"),
                    "profile": th.name,
                    "label": th.label,
                    "screen": [info.get("w", self.driver.screen_width), info.get("h", self.driver.screen_height)],
                    "layout": info.get("layout", self.driver.keyboard_layout),
                }

            if cmd == "stop":
                self._end_session()
                return {"ok": True, "active": False}

            if cmd == "set_badge":
                visible = bool(req.get("visible", True))
                self._run_on_gtk(lambda: self.overlay.set_badge_visible(visible))
                return {"ok": True, "badge": visible}

            if cmd == "move":
                self.driver.ensure_connected()
                x, y = self._resolve_target_xy(req)
                if not req.get("silent", False):
                    dur = 0 if req.get("instant") else req.get("duration_ms")
                    self._glide_and_wait(x, y, dur, t("moving"))
                else:
                    self.overlay.state.cursor_x = x
                    self.overlay.state.cursor_y = y
                return {"ok": True, "x": x, "y": y}

            if cmd == "hover":
                self.driver.ensure_connected()
                x, y = self._resolve_target_xy(req)
                dur = 0 if req.get("instant") else req.get("duration_ms")
                self._glide_and_wait(x, y, dur, t("hovering"))
                if self._interrupted():
                    return _interrupt_result()
                cur_user = self._fresh_user_cursor()
                if not self._hovering and cur_user is not None:
                    self._pre_hover_cursor = cur_user
                    self._user_moved_since_hover = False
                self._injecting = True
                self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
                try:
                    self.driver.move_abs(x, y)
                    self._hovering = True
                finally:
                    self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
                    self._injecting = False
                return {"ok": True, "x": x, "y": y}

            if cmd in ("click", "double_click", "right_click", "middle_click"):
                x, y = self._resolve_target_xy(req, default_current=True)
                button = str(req.get("button", "left"))
                count = int(req.get("count", 1))
                if cmd == "double_click":
                    button, count = "left", 2
                elif cmd == "right_click":
                    button, count = "right", 1
                elif cmd == "middle_click":
                    button, count = "middle", 1

                return self._perform_click(
                    x,
                    y,
                    button=button,
                    count=count,
                    dur=req.get("duration_ms"),
                    instant=bool(req.get("instant", False)),
                    keep_pointer=bool(req.get("keep_pointer", False)),
                    silent=bool(req.get("silent", False)),
                    req=req,
                )

            if cmd == "drag":
                self.driver.ensure_connected()
                x1, y1 = self._clamp_xy(req["x1"], req["y1"])
                x2, y2 = self._clamp_xy(req["x2"], req["y2"])
                dur = int(req.get("duration_ms") or DEFAULT_DRAG_DURATION_MS)
                keep_pointer = bool(req.get("keep_pointer", False))
                refusal = self._refuse_app(req, (x1, y1), (x2, y2))
                if refusal:
                    return refusal

                self._glide_and_wait(x1, y1, req.get("move_duration_ms"), t("dragging"))
                if self._interrupted():
                    return _interrupt_result()
                restore_to = None if keep_pointer else self._fresh_user_cursor()

                self._injecting = True
                self._suppress_until = time.monotonic() + max(0.2, dur / 1000.0 + INJECT_SUPPRESS_SEC)
                try:
                    self.driver.move_abs(x1, y1)
                    time.sleep(0.015)
                    self.driver.button("left", True)
                    self._run_on_gtk(lambda: self.overlay.set_dragging(True, x1, y1))

                    steps = max(10, min(40, dur // 15))
                    step_sleep = (dur / 1000.0) / steps
                    try:
                        for i in range(1, steps + 1):
                            if self._interrupted():
                                break
                            frac = i / float(steps)
                            e = 4 * frac**3 if frac < 0.5 else 1 - ((-2 * frac + 2) ** 3) / 2
                            ix = x1 + (x2 - x1) * e
                            iy = y1 + (y2 - y1) * e
                            self.driver.move_abs(ix, iy)
                            if not self._interrupted():
                                self._run_on_gtk(lambda px=ix, py=iy: self.overlay.glide_to(px, py, 0))
                            time.sleep(step_sleep)
                        time.sleep(0.015)
                    finally:
                        self.driver.button("left", False)
                    if self._interrupted():
                        return _interrupt_result()
                    self._run_on_gtk(lambda: (
                        self.overlay.set_dragging(False),
                        self.overlay.trigger_click(x2, y2, style="left"),
                    ))
                    if restore_to is not None:
                        time.sleep(0.012)
                        self.driver.move_abs(*restore_to)
                finally:
                    self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
                    self._injecting = False
                return {"ok": True, "x1": x1, "y1": y1, "x2": x2, "y2": y2}

            if cmd == "scroll":
                self.driver.ensure_connected()
                x, y = self._resolve_target_xy(req, default_current=True)
                dx = int(req.get("dx", 0))
                dy = int(req.get("dy", 0))
                refusal = self._refuse_app(req, (x, y))
                if refusal:
                    return refusal
                keep_pointer = bool(req.get("keep_pointer", False))
                dur = 0 if req.get("instant") else req.get("duration_ms")
                if not req.get("silent", False):
                    self._glide_and_wait(x, y, dur, t("scrolling"))
                    if self._interrupted():
                        return _interrupt_result()
                    self._run_on_gtk(lambda: self.overlay.trigger_scroll(dx, dy))

                restore_to = None if keep_pointer else self._fresh_user_cursor()
                self._injecting = True
                self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
                try:
                    res = self._inject(lambda: self.driver.scroll(x, y, dx, dy, restore_to=restore_to))
                finally:
                    self._suppress_until = time.monotonic() + INJECT_SUPPRESS_SEC
                    self._injecting = False
                res.update({"x": x, "y": y, "dx": dx, "dy": dy})
                return res

            if cmd == "type":
                self.driver.ensure_connected()
                text = str(req.get("text", ""))
                refusal = self._refuse_app(req)
                if refusal:
                    return refusal
                paste = bool(req.get("paste", False))
                if not req.get("silent", False):
                    self._run_on_gtk(lambda: (
                        self.overlay.activate(t("typing")),
                        self.overlay.trigger_type_pulse(),
                    ))
                if paste:
                    return self._inject(lambda: self.driver.type_text(text, paste_mode=True))
                res: dict[str, Any] = {"ok": True}
                typed = 0
                target = active_app(self.kwin.list_windows())
                for i in range(0, max(len(text), 1), TYPE_CHUNK):
                    # The user keeps the mouse: do not go on typing into another window.
                    if i and active_app(self.kwin.list_windows()) != target:
                        return {"ok": False, "error": t("focus_moved"), "typed": typed}
                    chunk = text[i : i + TYPE_CHUNK]
                    res = self._inject(lambda: self.driver.type_text(chunk, paste_mode=False))
                    if not res.get("ok"):
                        return res
                    typed += int(res.get("typed") or 0)
                if "typed" in res:
                    res["typed"] = typed
                return res

            if cmd == "key":
                self.driver.ensure_connected()
                combo = str(req.get("combo", ""))
                refusal = self._refuse_app(req)
                if refusal:
                    return refusal
                if not req.get("silent", False):
                    self._run_on_gtk(lambda: (
                        self.overlay.activate(t("key", combo=combo)),
                        self.overlay.trigger_type_pulse(),
                    ))
                return self._inject(lambda: self.driver.key_combo(combo))

            if cmd in ("keydown", "keyup"):
                self.driver.ensure_connected()
                key_name = str(req.get("key", ""))
                pressed = cmd == "keydown"
                refusal = self._refuse_app(req) if pressed else None
                if refusal:
                    return refusal
                if not req.get("silent", False):
                    self._run_on_gtk(lambda: (
                        self.overlay.activate(),
                        self.overlay.trigger_type_pulse(),
                    ))
                return self._inject(lambda: self._key_state(key_name, pressed))

            if cmd == "screenshot":
                out_path = Path(req.get("path") or DEFAULT_SCREENSHOT_PATH)
                clean = bool(req.get("clean", False))
                grid = bool(req.get("grid", False))
                scale_out = float(req.get("scale") or 1.0)
                region: tuple[int, int, int, int] | None = None
                win_q = req.get("window")
                if win_q:
                    if self._interrupted():
                        return _interrupt_result()
                    win = self.kwin.focus_window(str(win_q))
                    if win.get("found"):
                        region = (int(win["x"]), int(win["y"]), int(win["w"]), int(win["h"]))
                elif req.get("region"):
                    reg = req["region"]
                    if isinstance(reg, str):
                        parts = [int(float(v.strip())) for v in reg.split(",")]
                        region = (parts[0], parts[1], parts[2], parts[3])
                    elif isinstance(reg, (list, tuple)) and len(reg) == 4:
                        region = (int(reg[0]), int(reg[1]), int(reg[2]), int(reg[3]))

                hid = False
                if clean and self.overlay.state.active:
                    self._run_on_gtk(lambda: self.overlay.set_screenshot_hidden(True))
                    hid = True
                    time.sleep(0.045)
                try:
                    saved = capture_screenshot(
                        out_path,
                        grid=grid,
                        region=region,
                        scale_out=scale_out,
                        grid_local=req.get("space") == "screenshot",
                    )
                finally:
                    if hid:
                        self._run_on_gtk(lambda: self.overlay.set_screenshot_hidden(False))
                return {
                    "ok": True,
                    "path": str(saved),
                    "image": str(saved),
                    "region": list(region) if region else None,
                    "screen": [self.driver.screen_width, self.driver.screen_height],
                }

            if cmd == "localize":
                return {"ok": True, "obj": req.get("obj")}

            if cmd == "zoom":
                if not req.get("region"):
                    return {"ok": False, "error": "zoom requires region 'x,y,w,h'"}
                reg = ShotSpace().region_to_desktop(req["region"])
                zoom = max(1.0, min(4.0, 1280 / max(1, reg[2])))
                out_path = Path(req.get("path") or RUNTIME_DIR / "zoom.png")
                saved = capture_screenshot(out_path, grid=False, region=reg, scale_out=zoom)
                return {"ok": True, "path": str(saved), "image": str(saved)}

            if cmd == "shutdown":
                GLib.idle_add(self.shutdown)
                return {"ok": True, "shutdown": True}

            return {"ok": False, "error": f"Unknown command: {cmd}"}

    def _serve_socket(self) -> None:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        if SOCKET_PATH.exists():
            try:
                SOCKET_PATH.unlink()
            except OSError:
                pass
        PID_PATH.write_text(str(os.getpid()), encoding="utf-8")

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(SOCKET_PATH))
        os.chmod(SOCKET_PATH, 0o600)
        srv.listen(16)
        srv.settimeout(0.5)
        self._server_sock = srv

        while not self._stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            f = conn.makefile("r", encoding="utf-8")
            for raw in f:
                line = raw.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                    resp = self.handle_command(req)
                except Exception as exc:
                    resp = {"ok": False, "error": str(exc)}
                try:
                    conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                except OSError:
                    break

    def run(self) -> None:
        self.kwin.register_dbus_and_tracker()
        self.driver.ensure_connected()
        signal.signal(signal.SIGTERM, lambda *_a: GLib.idle_add(self.shutdown))
        signal.signal(signal.SIGINT, lambda *_a: GLib.idle_add(self.shutdown))

        srv_thread = threading.Thread(target=self._serve_socket, daemon=True)
        srv_thread.start()
        GLib.timeout_add(500, self._tick_lock)
        Gtk.main()

    def shutdown(self) -> bool:
        self._stop_event.set()
        self._voice.shutdown()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
        self._release_held_keys()
        self._lock.release()
        self.driver.close()
        self.kwin.close()
        for p in (SOCKET_PATH, PID_PATH):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        Gtk.main_quit()
        return False


def main() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    instance = acquire_instance_lock(RUNTIME_DIR / "daemon.lock")
    if instance is None:
        return  # another daemon is running; it keeps the socket
    show_badge = "--badge" in os.sys.argv
    daemon = BlueCursorDaemon(show_badge=show_badge)
    daemon.run()


if __name__ == "__main__":
    main()
