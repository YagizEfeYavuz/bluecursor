"""Hyprland Wayland bridge for UNIX IPC window control, cursor tracking, and grim screenshots."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from gi.repository import Gio, GLib
from PIL import Image

from .config import (
    DBUS_BUS_NAME,
    DBUS_INTERFACE,
    DBUS_OBJECT_PATH,
    resolve_runtime_dir,
)

DBUS_INTROSPECT_XML = f"""
<node>
  <interface name="{DBUS_INTERFACE}">
    <method name="Start">
      <arg name="ok" type="b" direction="out"/>
    </method>
    <method name="Stop">
      <arg name="ok" type="b" direction="out"/>
    </method>
  </interface>
</node>
"""


def find_hyprland_socket() -> Path | None:
    """Locate the active Hyprland command socket (.socket.sock)."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    runtime_dir = resolve_runtime_dir()
    if sig:
        for base in (runtime_dir / "hypr", Path("/tmp/hypr")):
            cand = base / sig / ".socket.sock"
            if cand.is_socket():
                return cand

    # Fallback when env vars are stripped: pick newest live Hyprland socket
    candidates: list[tuple[float, Path]] = []
    for base in (runtime_dir / "hypr", Path("/tmp/hypr")):
        if not base.is_dir():
            continue
        for cand in base.glob("*/.socket.sock"):
            try:
                if cand.is_socket():
                    candidates.append((cand.stat().st_mtime, cand))
            except OSError:
                continue
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]
    return None


def hypr_ipc(cmd: str, timeout: float = 1.5, sock_path: Path | None = None) -> str:
    """Send a single request directly over Hyprland's UNIX IPC socket."""
    path = sock_path or find_hyprland_socket()
    if path is None:
        raise RuntimeError("Hyprland IPC socket not found")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(path))
        s.sendall(cmd.encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            data = s.recv(65536)
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks).decode("utf-8", errors="replace")


def hypr_ipc_json(cmd: str, timeout: float = 1.5, sock_path: Path | None = None) -> Any:
    """Execute a JSON Hyprland IPC query (j/<cmd>) and parse the response."""
    raw = hypr_ipc(f"j/{cmd}", timeout=timeout, sock_path=sock_path).strip()
    if not raw:
        return None
    return json.loads(raw)


def parse_monitors_geometry(monitors: list[dict[str, Any]]) -> tuple[int, int, int, int]:
    """Compute logical desktop bounding box (origin_x, origin_y, width, height) from Hyprland monitors."""
    if not monitors:
        return (0, 0, 1366, 768)
    min_x = 10**9
    min_y = 10**9
    max_x = -10**9
    max_y = -10**9
    for m in monitors:
        if m.get("disabled"):
            continue
        mx = int(m.get("x", 0))
        my = int(m.get("y", 0))
        scale = float(m.get("scale", 1.0) or 1.0)
        raw_w = float(m.get("width", 1366))
        raw_h = float(m.get("height", 768))
        transform = int(m.get("transform", 0) or 0)
        if transform in (1, 3, 5, 7):
            raw_w, raw_h = raw_h, raw_w
        lw = max(1, round(raw_w / scale))
        lh = max(1, round(raw_h / scale))
        min_x = min(min_x, mx)
        min_y = min(min_y, my)
        max_x = max(max_x, mx + lw)
        max_y = max(max_y, my + lh)
    if max_x <= min_x or max_y <= min_y:
        return (0, 0, 1366, 768)
    return (min_x, min_y, max_x - min_x, max_y - min_y)


def capture_hyprland_image(region: tuple[int, int, int, int] | None = None) -> Image.Image:
    """Capture desktop or region screenshot directly via grim in logical pixel coordinates."""
    cmd = ["grim", "-s", "1", "-t", "ppm"]
    if region is not None:
        rx, ry, rw, rh = region
        x0 = int(rx)
        y0 = int(ry)
        w = max(1, int(rw))
        h = max(1, int(rh))
        cmd.extend(["-g", f"{x0},{y0} {w}x{h}"])
    cmd.append("-")
    proc = subprocess.run(cmd, capture_output=True, check=True, timeout=5.0)
    with Image.open(io.BytesIO(proc.stdout)) as src:
        return src.convert("RGB")


class HyprlandBridge:
    """Manages Hyprland IPC window queries, cursor position tracking, and DBus Start/Stop."""

    backend_name = "hyprland"

    def __init__(
        self,
        on_user_cursor: Callable[[float, float], None],
        on_dbus_start: Callable[[], None] | None = None,
        on_dbus_stop: Callable[[], None] | None = None,
        poll_interval_sec: float = 0.045,
    ) -> None:
        self._on_user_cursor = on_user_cursor
        self._on_dbus_start = on_dbus_start
        self._on_dbus_stop = on_dbus_stop
        self._poll_interval = max(0.015, float(poll_interval_sec))
        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._last_cursor: tuple[float, float] | None = None
        self._bus: Gio.DBusConnection | None = None
        self._owner_id: int | None = None
        self._reg_id: int | None = None

    def register_dbus_and_tracker(self) -> None:
        """Register optional DBus Start/Stop hooks and start Hyprland cursor position polling."""
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            node = Gio.DBusNodeInfo.new_for_xml(DBUS_INTROSPECT_XML)
            self._reg_id = self._bus.register_object(
                DBUS_OBJECT_PATH,
                node.interfaces[0],
                self._handle_dbus_call,
                None,
                None,
            )
            self._owner_id = Gio.bus_own_name_on_connection(
                self._bus,
                DBUS_BUS_NAME,
                Gio.BusNameOwnerFlags.REPLACE | Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT,
                None,
                None,
            )
        except Exception:
            self._bus = None

        # Seed initial cursor position immediately
        pos = self.get_cursor_pos()
        if pos is not None:
            self._last_cursor = pos
            self._on_user_cursor(pos[0], pos[1])

        if self._poll_thread is None or not self._poll_thread.is_alive():
            self._stop_event.clear()
            self._poll_thread = threading.Thread(
                target=self._poll_cursor_loop, name="bluecursor-hypr-cursor", daemon=True
            )
            self._poll_thread.start()

    def _handle_dbus_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        method: str,
        _params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method == "Start":
            if self._on_dbus_start:
                self._on_dbus_start()
            invocation.return_value(GLib.Variant("(b)", (True,)))
        elif method == "Stop":
            if self._on_dbus_stop:
                self._on_dbus_stop()
            invocation.return_value(GLib.Variant("(b)", (True,)))
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                f"Unknown method: {method}",
            )

    def _poll_cursor_loop(self) -> None:
        while not self._stop_event.is_set():
            pos = self.get_cursor_pos()
            if pos is not None and pos != self._last_cursor:
                self._last_cursor = pos
                try:
                    self._on_user_cursor(pos[0], pos[1])
                except Exception:
                    pass
            self._stop_event.wait(self._poll_interval)

    def get_cursor_pos(self) -> tuple[float, float] | None:
        """Read current live OS cursor coordinates from Hyprland IPC (~0.2ms)."""
        try:
            data = hypr_ipc_json("cursorpos", timeout=0.5)
            if isinstance(data, dict) and "x" in data and "y" in data:
                return (float(data["x"]), float(data["y"]))
        except Exception:
            pass
        return None

    def get_desktop_geometry(self) -> tuple[int, int, int, int]:
        """Return logical desktop bounding box (origin_x, origin_y, width, height)."""
        try:
            mons = hypr_ipc_json("monitors", timeout=1.0)
            if isinstance(mons, list):
                return parse_monitors_geometry(mons)
        except Exception:
            pass
        return (0, 0, 1366, 768)

    def get_keyboard_layout(self) -> tuple[str, str]:
        """Read primary keyboard layout & variant from Hyprland devices."""
        try:
            devs = hypr_ipc_json("devices", timeout=1.0)
            if isinstance(devs, dict):
                kbds = devs.get("keyboards") or []
                chosen = next((k for k in kbds if k.get("main")), None)
                if chosen is None and kbds:
                    chosen = kbds[0]
                if isinstance(chosen, dict):
                    layout = str(chosen.get("layout") or "").split(",")[0].strip()
                    variant = str(chosen.get("variant") or "").split(",")[0].strip()
                    return (layout or "tr", variant)
        except Exception:
            pass
        return ("tr", "")

    def list_windows(self) -> list[dict[str, Any]]:
        """Query mapped Hyprland clients and return normalized window descriptors."""
        try:
            clients = hypr_ipc_json("clients", timeout=1.2) or []
            active_win = hypr_ipc_json("activewindow", timeout=0.8) or {}
        except Exception:
            return []

        active_addr = str(active_win.get("address") or "") if isinstance(active_win, dict) else ""
        # "visible" stays true on other workspaces, so ask what the monitors show.
        try:
            monitors = hypr_ipc_json("monitors", timeout=1.0) or []
        except Exception:
            monitors = []
        special = {(m.get("specialWorkspace") or {}).get("name") for m in monitors} - {"", None}
        shown = special | ({(m.get("activeWorkspace") or {}).get("name") for m in monitors} - {"", None})
        out: list[dict[str, Any]] = []
        for c in clients:
            if not isinstance(c, dict):
                continue
            if not c.get("mapped", True):
                continue
            cls = str(c.get("class") or c.get("initialClass") or "")
            if cls == "bluecursor-overlay":
                continue
            at = c.get("at") or [0, 0]
            sz = c.get("size") or [0, 0]
            x, y = int(at[0]), int(at[1])
            w, h = int(sz[0]), int(sz[1])
            if w <= 1 or h <= 1:
                continue
            addr = str(c.get("address") or "")
            hidden = bool(c.get("hidden", False))
            visible = bool(c.get("visible", not hidden))
            out.append({
                "caption": str(c.get("title") or c.get("initialTitle") or ""),
                "cls": cls,
                "pid": int(c.get("pid") or 0),
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "cx": round(x + w / 2),
                "cy": round(y + h / 2),
                "active": bool(active_addr and addr == active_addr),
                "minimized": hidden or not visible,
                "address": addr,
                "workspace": (c.get("workspace") or {}).get("name", ""),
                "pid": int(c.get("pid") or 0),
                "floating": bool(c.get("floating", False)),
                "fullscreen": bool(c.get("fullscreen", 0)),
                "focus_rank": int(c.get("focusHistoryID", 0)),
                "on_screen": not shown or bool(c.get("pinned")) or (c.get("workspace") or {}).get("name") in shown,
                "special": (c.get("workspace") or {}).get("name") in special,
            })
        return out

    def focus_window(self, query: str) -> dict[str, Any]:
        """Focus the first Hyprland window matching class or title substring."""
        q = query.strip().lower()
        if not q:
            return {"ok": False, "found": False}
        wins = self.list_windows()
        # Prefer visible / non-minimized windows first, then any mapped window
        ordered = sorted(wins, key=lambda w: (bool(w.get("minimized")), not bool(w.get("active"))))
        match = next(
            (
                w
                for w in ordered
                if q in str(w.get("cls", "")).lower() or q in str(w.get("caption", "")).lower()
            ),
            None,
        )
        if match is None:
            return {"ok": False, "found": False}

        addr = str(match.get("address") or "")
        focused = True
        if addr:
            focused = self._dispatch_focus(addr)
            if focused:
                time.sleep(0.03)
                # Refresh geometry in case focusing switched workspace or tiled layout
                match = next((w for w in self.list_windows() if w.get("address") == addr), match)

        return {
            "ok": focused,
            **({} if focused else {"error": f"could not focus the window: {match['cls']}"}),
            "found": True,
            "caption": match["caption"],
            "cls": match["cls"],
            "x": match["x"],
            "y": match["y"],
            "w": match["w"],
            "h": match["h"],
            "cx": match["cx"],
            "cy": match["cy"],
            "address": addr,
        }

    def _dispatch_focus(self, addr: str) -> bool:
        """Lua configs take hl.dsp calls, classic ones the dispatcher name."""
        for dispatch in (
            f"dispatch focuswindow address:{addr}",
            f'dispatch hl.dsp.focus({{ window = "address:{addr}" }})',
        ):
            try:
                if hypr_ipc(dispatch, timeout=1.0).strip() == "ok":
                    return True
            except Exception:
                continue
        return False

    def resolve_window_point(
        self,
        x: float,
        y: float,
        window_query: str | None = None,
        norm: bool = False,
        focus: bool = True,
    ) -> tuple[float, float, dict[str, Any] | None]:
        """Convert absolute or window-relative/normalized coordinates into desktop (x, y)."""
        if not window_query:
            return (float(x), float(y), None)

        if focus:
            win = self.focus_window(window_query)
        else:
            q = window_query.lower()
            found_win = next(
                (
                    w
                    for w in self.list_windows()
                    if q in str(w.get("cls", "")).lower() or q in str(w.get("caption", "")).lower()
                ),
                None,
            )
            win = {"found": True, **found_win} if found_win else {"found": False}

        if not win.get("found"):
            raise RuntimeError(f"Window not found for query: {window_query}")
        if not win.get("ok", True):
            raise RuntimeError(win["error"])
        wx = float(win["x"])
        wy = float(win["y"])
        ww = max(1.0, float(win["w"]))
        wh = max(1.0, float(win["h"]))
        if norm:
            return (wx + max(0.0, min(1.0, float(x))) * ww, wy + max(0.0, min(1.0, float(y))) * wh, win)
        return (wx + float(x), wy + float(y), win)

    def close(self) -> None:
        """Stop cursor poller and clean up DBus registration."""
        self._stop_event.set()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=0.5)
            self._poll_thread = None
        if self._owner_id is not None:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = None
        if self._reg_id is not None and self._bus is not None:
            self._bus.unregister_object(self._reg_id)
            self._reg_id = None
