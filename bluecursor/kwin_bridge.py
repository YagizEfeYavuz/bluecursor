"""KDE KWin Wayland bridge for EIS input sessions, cursor tracking, and screenshots."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from gi.repository import Gio, GLib
from PIL import Image, ImageDraw

from .config import (
    DBUS_BUS_NAME,
    DBUS_INTERFACE,
    DBUS_OBJECT_PATH,
    KWIN_SCRIPT_NAME,
    detect_compositor_backend,
)

# Request all pointer, absolute pointer, keyboard, touch, scroll, and button caps
EIS_CAP_ALL = 63

DBUS_INTROSPECT_XML = f"""
<node>
  <interface name="{DBUS_INTERFACE}">
    <method name="ReportUserCursor">
      <arg name="pos" type="s" direction="in"/>
    </method>
    <method name="ReportProbe">
      <arg name="payload" type="s" direction="in"/>
    </method>
    <method name="Start">
      <arg name="ok" type="b" direction="out"/>
    </method>
    <method name="Stop">
      <arg name="ok" type="b" direction="out"/>
    </method>
  </interface>
</node>
"""


class KWinBridge:
    """Manages KWin EIS connection and real-time user cursor position tracking."""

    backend_name = "kwin"

    def __init__(
        self,
        on_user_cursor: Callable[[float, float], None],
        on_dbus_start: Callable[[], None] | None = None,
        on_dbus_stop: Callable[[], None] | None = None,
    ) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._on_user_cursor = on_user_cursor
        self._on_dbus_start = on_dbus_start
        self._on_dbus_stop = on_dbus_stop
        self._owner_id: int | None = None
        self._reg_id: int | None = None
        self._script_loaded = False
        self._eis_cookie: int | None = None
        self._probe_lock = threading.Lock()
        self._probe_event = threading.Event()
        self._probe_result: Any = None

    def register_dbus_and_tracker(self) -> None:
        """Expose DBus callback object and load KWin cursor tracking script."""
        node = Gio.DBusNodeInfo.new_for_xml(DBUS_INTROSPECT_XML)
        self._reg_id = self.bus.register_object(
            DBUS_OBJECT_PATH,
            node.interfaces[0],
            self._handle_dbus_call,
            None,
            None,
        )
        self._owner_id = Gio.bus_own_name_on_connection(
            self.bus,
            DBUS_BUS_NAME,
            Gio.BusNameOwnerFlags.REPLACE | Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT,
            self._on_name_acquired,
            None,
        )

    def _on_name_acquired(self, _conn: Gio.DBusConnection, _name: str) -> None:
        self.load_cursor_tracker()

    def _handle_dbus_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        method: str,
        params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method == "ReportUserCursor":
            pos_str = params.unpack()[0]
            try:
                xs, ys = pos_str.split(",", 1)
                self._on_user_cursor(float(xs), float(ys))
            except (ValueError, IndexError):
                pass
            invocation.return_value(None)
        elif method == "ReportProbe":
            raw = params.unpack()[0]
            try:
                self._probe_result = json.loads(raw)
            except ValueError:
                self._probe_result = None
            self._probe_event.set()
            invocation.return_value(None)
        elif method == "Start":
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

    def load_cursor_tracker(self) -> None:
        """Load persistent KWin JS script that streams workspace.cursorPos changes."""
        self.unload_cursor_tracker()
        js = (
            f'function _bcEmit() {{\n'
            f'  callDBus("{DBUS_BUS_NAME}", "{DBUS_OBJECT_PATH}", "{DBUS_INTERFACE}", '
            f'"ReportUserCursor", String(workspace.cursorPos.x) + "," + String(workspace.cursorPos.y));\n'
            f'}}\n'
            f'workspace.cursorPosChanged.connect(_bcEmit);\n'
            f'_bcEmit();\n'
        )
        fd, path = tempfile.mkstemp(prefix="bluecursor_tracker_", suffix=".js")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(js)
            sid = self.bus.call_sync(
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting",
                "loadScript",
                GLib.Variant("(ss)", (path, KWIN_SCRIPT_NAME)),
                GLib.VariantType("(i)"),
                Gio.DBusCallFlags.NONE,
                -1,
                None,
            ).unpack()[0]
            if sid >= 0:
                self.bus.call_sync(
                    "org.kde.KWin",
                    f"/Scripting/Script{sid}",
                    "org.kde.kwin.Script",
                    "run",
                    None,
                    None,
                    Gio.DBusCallFlags.NONE,
                    -1,
                    None,
                )
                self._script_loaded = True
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def unload_cursor_tracker(self) -> None:
        """Unload KWin cursor tracker script if loaded."""
        try:
            self.bus.call_sync(
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting",
                "unloadScript",
                GLib.Variant("(s)", (KWIN_SCRIPT_NAME,)),
                GLib.VariantType("(b)"),
                Gio.DBusCallFlags.NONE,
                -1,
                None,
            )
        except GLib.Error:
            pass
        self._script_loaded = False

    def connect_eis(self) -> int:
        """Open a KWin EIS RemoteDesktop session and return an inheritable FD."""
        self.disconnect_eis()
        res, fd_list = self.bus.call_with_unix_fd_list_sync(
            "org.kde.KWin",
            "/org/kde/KWin/EIS/RemoteDesktop",
            "org.kde.KWin.EIS.RemoteDesktop",
            "connectToEIS",
            GLib.Variant("(i)", (EIS_CAP_ALL,)),
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )
        fd_idx, cookie = res.unpack()
        fd = fd_list.get(fd_idx)
        os.set_inheritable(fd, True)
        self._eis_cookie = int(cookie)
        return fd

    def disconnect_eis(self) -> None:
        """Close the active KWin EIS RemoteDesktop session."""
        if self._eis_cookie is None:
            return
        cookie = self._eis_cookie
        self._eis_cookie = None
        try:
            self.bus.call_sync(
                "org.kde.KWin",
                "/org/kde/KWin/EIS/RemoteDesktop",
                "org.kde.KWin.EIS.RemoteDesktop",
                "disconnect",
                GLib.Variant("(i)", (cookie,)),
                None,
                Gio.DBusCallFlags.NONE,
                -1,
                None,
            )
        except GLib.Error:
            pass

    def _run_kwin_probe(self, js_body: str, timeout: float = 1.2) -> Any:
        with self._probe_lock:
            self._probe_event.clear()
            self._probe_result = None
            probe_name = "bluecursor_oneshot_probe"
            try:
                self.bus.call_sync(
                    "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript",
                    GLib.Variant("(s)", (probe_name,)), GLib.VariantType("(b)"),
                    Gio.DBusCallFlags.NONE, -1, None,
                )
            except GLib.Error:
                pass

            fd, path = tempfile.mkstemp(prefix="bluecursor_probe_", suffix=".js")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(js_body)
                sid = self.bus.call_sync(
                    "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "loadScript",
                    GLib.Variant("(ss)", (path, probe_name)), GLib.VariantType("(i)"),
                    Gio.DBusCallFlags.NONE, -1, None,
                ).unpack()[0]
                if sid >= 0:
                    self.bus.call_sync(
                        "org.kde.KWin", f"/Scripting/Script{sid}", "org.kde.kwin.Script", "run",
                        None, None, Gio.DBusCallFlags.NONE, -1, None,
                    )
                self._probe_event.wait(timeout=timeout)
                return self._probe_result
            finally:
                try:
                    self.bus.call_sync(
                        "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript",
                        GLib.Variant("(s)", (probe_name,)), GLib.VariantType("(b)"),
                        Gio.DBusCallFlags.NONE, -1, None,
                    )
                except GLib.Error:
                    pass
                try:
                    os.unlink(path)
                except OSError:
                    pass

    def list_windows(self) -> list[dict[str, Any]]:
        """Query open KWin windows and their geometry regions without stealing focus."""
        js = f'''
        var out = [];
        var wins = workspace.windowList();
        var stack = workspace.stackingOrder || wins;
        for (var i = 0; i < wins.length; i++) {{
          var w = wins[i];
          var cls = String(w.resourceClass || "");
          if (cls === "bluecursor-overlay") continue;
          var g = w.frameGeometry;
          if (!g || g.width <= 1 || g.height <= 1) continue;
          var here = w.onAllDesktops || !w.desktops || w.desktops.indexOf(workspace.currentDesktop) >= 0;
          out.push({{
            on_screen: Boolean(here && !w.desktopWindow && !w.dock),
            focus_rank: stack.length - stack.indexOf(w),
            caption: String(w.caption || ""),
            cls: cls,
            x: Math.round(g.x),
            y: Math.round(g.y),
            w: Math.round(g.width),
            h: Math.round(g.height),
            cx: Math.round(g.x + g.width / 2),
            cy: Math.round(g.y + g.height / 2),
            active: Boolean(w.active),
            minimized: Boolean(w.minimized)
          }});
        }}
        callDBus("{DBUS_BUS_NAME}", "{DBUS_OBJECT_PATH}", "{DBUS_INTERFACE}", "ReportProbe", JSON.stringify(out));
        '''
        res = self._run_kwin_probe(js)
        return res if isinstance(res, list) else []

    def focus_window(self, query: str) -> dict[str, Any]:
        """Activate/unminimize the first KWin window matching class or caption."""
        q_json = json.dumps(query.lower())
        js = f'''
        var q = {q_json};
        var wins = workspace.windowList();
        var match = null;
        for (var i = 0; i < wins.length; i++) {{
          var w = wins[i];
          var cls = String(w.resourceClass || "").toLowerCase();
          var cap = String(w.caption || "").toLowerCase();
          if (cls === "bluecursor-overlay") continue;
          if (cls.indexOf(q) !== -1 || cap.indexOf(q) !== -1) {{
            match = w;
            break;
          }}
        }}
        if (match) {{
          if (match.minimized) match.minimized = false;
          workspace.activeWindow = match;
          var g = match.frameGeometry;
          callDBus("{DBUS_BUS_NAME}", "{DBUS_OBJECT_PATH}", "{DBUS_INTERFACE}", "ReportProbe", JSON.stringify({{
            ok: true,
            found: true,
            caption: String(match.caption || ""),
            cls: String(match.resourceClass || ""),
            x: Math.round(g.x),
            y: Math.round(g.y),
            w: Math.round(g.width),
            h: Math.round(g.height),
            cx: Math.round(g.x + g.width / 2),
            cy: Math.round(g.y + g.height / 2)
          }}));
        }} else {{
          callDBus("{DBUS_BUS_NAME}", "{DBUS_OBJECT_PATH}", "{DBUS_INTERFACE}", "ReportProbe", JSON.stringify({{
            ok: false, found: false
          }}));
        }}
        '''
        res = self._run_kwin_probe(js)
        return res if isinstance(res, dict) else {"ok": False, "found": False}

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

        win = self.focus_window(window_query) if focus else next(
            (w for w in self.list_windows() if window_query.lower() in str(w.get("cls", "")).lower()
             or window_query.lower() in str(w.get("caption", "")).lower()),
            {"found": False},
        )
        if not win.get("found"):
            raise RuntimeError(f"Window not found for query: {window_query}")
        wx = float(win["x"])
        wy = float(win["y"])
        ww = max(1.0, float(win["w"]))
        wh = max(1.0, float(win["h"]))
        if norm:
            return (wx + max(0.0, min(1.0, float(x))) * ww, wy + max(0.0, min(1.0, float(y))) * wh, win)
        return (wx + float(x), wy + float(y), win)

    def close(self) -> None:
        """Clean up KWin script, EIS session, and DBus registration."""
        self.unload_cursor_tracker()
        self.disconnect_eis()
        if self._owner_id is not None:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = None
        if self._reg_id is not None:
            self.bus.unregister_object(self._reg_id)
            self._reg_id = None


def _capture_kwin_image() -> tuple[Image.Image, float]:
    """Capture workspace pixels directly via KWin ScreenShot2 DBus pipe (~35ms)."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    r_fd, w_fd = os.pipe()
    fd_list = Gio.UnixFDList.new_from_array([w_fd])
    chunks: list[bytes] = []

    def _drain() -> None:
        try:
            while True:
                block = os.read(r_fd, 262144)
                if not block:
                    break
                chunks.append(block)
        finally:
            os.close(r_fd)

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    try:
        res = bus.call_with_unix_fd_list_sync(
            "org.kde.KWin",
            "/org/kde/KWin/ScreenShot2",
            "org.kde.KWin.ScreenShot2",
            "CaptureWorkspace",
            GLib.Variant("(a{sv}h)", ({"include-cursor": GLib.Variant("b", True)}, 0)),
            GLib.VariantType("(a{sv})"),
            Gio.DBusCallFlags.NONE,
            2000,
            fd_list,
            None,
        )
        fd_list = None
    except Exception:
        fd_list = None
        reader.join(timeout=1.0)
        raise

    reader.join(timeout=2.0)
    meta = res[0].unpack()[0]
    w = int(meta["width"])
    h = int(meta["height"])
    stride = int(meta.get("stride", w * 4))
    scale = float(meta.get("scale", 1.0) or 1.0)
    raw_bytes = b"".join(chunks)
    if len(raw_bytes) < stride * h:
        raise RuntimeError(f"Short ScreenShot2 pipe read: {len(raw_bytes)} < {stride * h}")
    im = Image.frombytes("RGB", (w, h), raw_bytes, "raw", "BGRX", stride, 1)
    if abs(scale - 1.0) > 0.01:
        im = im.resize((max(1, round(w / scale)), max(1, round(h / scale))), Image.Resampling.BILINEAR)
    return im, scale


def capture_screen_image(region: tuple[int, int, int, int] | None = None) -> Image.Image:
    """Capture full logical desktop or cropped region as an RGB PIL Image."""
    if detect_compositor_backend() == "hyprland":
        from .hyprland_bridge import capture_hyprland_image

        return capture_hyprland_image(region=region)

    try:
        im, _ = _capture_kwin_image()
    except Exception:
        fd, tmp_png = tempfile.mkstemp(prefix="bc_fallback_", suffix=".png")
        os.close(fd)
        try:
            env = os.environ.copy()
            env.setdefault("QT_LOGGING_RULES", "*.debug=false")
            subprocess.run(
                ["spectacle", "-b", "-n", "-f", "-o", tmp_png],
                check=True,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with Image.open(tmp_png) as src:
                im = src.convert("RGB")
        finally:
            try:
                os.unlink(tmp_png)
            except OSError:
                pass

    if region is not None:
        rx, ry, rw, rh = region
        x0 = max(0, min(im.width - 1, int(rx)))
        y0 = max(0, min(im.height - 1, int(ry)))
        x1 = max(x0 + 1, min(im.width, x0 + max(1, int(rw))))
        y1 = max(y0 + 1, min(im.height, y0 + max(1, int(rh))))
        im = im.crop((x0, y0, x1, y1))
    return im


def capture_screenshot(
    output_path: Path,
    grid: bool = False,
    region: tuple[int, int, int, int] | None = None,
    scale_out: float = 1.0,
    grid_local: bool = False,
) -> Path:
    """Capture desktop/region screenshot fast via ScreenShot2 and optionally overlay desktop grid."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    im = capture_screen_image(region=region)
    offset_x = int(region[0]) if region else 0
    offset_y = int(region[1]) if region else 0
    if scale_out and abs(scale_out - 1.0) > 0.01:
        new_w = max(1, round(im.width * scale_out))
        new_h = max(1, round(im.height * scale_out))
        im = im.resize((new_w, new_h), Image.Resampling.BILINEAR)
    if grid and grid_local:
        im = draw_coordinate_grid(im)  # labels are this image's own pixels
    elif grid:
        im = draw_coordinate_grid(im, offset_x=offset_x, offset_y=offset_y, scale_out=scale_out or 1.0)
    if output_path.suffix.lower() in (".jpg", ".jpeg"):
        im.save(output_path, format="JPEG", quality=88)
    else:
        im.save(output_path, format="PNG", compress_level=1)
    return output_path


def draw_coordinate_grid(
    im: Image.Image,
    step: int = 100,
    minor_step: int = 50,
    offset_x: int = 0,
    offset_y: int = 0,
    scale_out: float = 1.0,
) -> Image.Image:
    """Overlay crisp 100px major + 50px minor desktop-coordinate grid onto an Image."""
    out = im.convert("RGB").copy()
    draw = ImageDraw.Draw(out, "RGBA")
    w, h = out.size
    logical_w = w / max(0.1, scale_out)
    logical_h = h / max(0.1, scale_out)

    # Minor 50px sub-grid
    first_mx = ((offset_x // minor_step) + 1) * minor_step
    for lx in range(first_mx, offset_x + int(logical_w), minor_step):
        if lx % step == 0:
            continue
        px = round((lx - offset_x) * scale_out)
        draw.line([(px, 0), (px, h)], fill=(56, 189, 248, 40), width=1)

    first_my = ((offset_y // minor_step) + 1) * minor_step
    for ly in range(first_my, offset_y + int(logical_h), minor_step):
        if ly % step == 0:
            continue
        py = round((ly - offset_y) * scale_out)
        draw.line([(0, py), (w, py)], fill=(56, 189, 248, 40), width=1)

    # Major 100px labeled grid in true desktop coordinates
    first_x = ((offset_x // step) + 1) * step
    for lx in range(first_x, offset_x + int(logical_w), step):
        px = round((lx - offset_x) * scale_out)
        draw.line([(px, 0), (px, h)], fill=(56, 189, 248, 105), width=1)
        draw.rectangle([px + 2, 2, px + 38, 16], fill=(8, 18, 38, 205))
        draw.text((px + 4, 3), str(lx), fill=(186, 230, 253, 255))

    first_y = ((offset_y // step) + 1) * step
    for ly in range(first_y, offset_y + int(logical_h), step):
        py = round((ly - offset_y) * scale_out)
        draw.line([(0, py), (w, py)], fill=(56, 189, 248, 105), width=1)
        draw.rectangle([2, py + 2, 38, py + 16], fill=(8, 18, 38, 205))
        draw.text((4, py + 3), str(ly), fill=(186, 230, 253, 255))

    return out
