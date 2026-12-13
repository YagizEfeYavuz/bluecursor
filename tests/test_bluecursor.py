"""Unit and integration tests for BlueCursor."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cairo

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("BLUECURSOR_LANG", "tr")

from bluecursor import mcp_server
from bluecursor.atlas import build_full_atlas, load_or_build_atlas, merge_window_landmarks, query_atlas, save_atlas
from bluecursor.client import detect_caller_profile
from bluecursor.config import (
    AI_PROFILES,
    CURSOR_SPRITE_SIZE,
    CURSOR_THEME_DIR,
    MAX_MOVE_DURATION_MS,
    MIN_MOVE_DURATION_MS,
    resolve_ai_theme,
    resolve_runtime_dir,
)
from bluecursor.context import _group_ocr_lines, collect_context
from bluecursor.daemon import MultiAILease, _adaptive_duration_ms
from bluecursor.kwin_bridge import draw_coordinate_grid
from bluecursor.locator import _build_phrase_candidates, _clean_exec_argv, _score_text_match, find_text_targets, launch_application
from bluecursor.overlay import MonitorOverlayWindow, OverlayManager, OverlayState, Ripple, ScrollHint, TrailPoint
from bluecursor.xcursor import load_cursor_pack, tint_cursor_pack, tint_sprite


class TestBlueCursorUnit(unittest.TestCase):
    def test_adaptive_duration(self) -> None:
        self.assertEqual(_adaptive_duration_ms(100, 100, 102, 102, None), 0)
        self.assertEqual(_adaptive_duration_ms(0, 0, 1000, 0, 150), 150)
        self.assertEqual(_adaptive_duration_ms(0, 0, 1000, 0, None, instant=True), 0)
        d_mid = _adaptive_duration_ms(0, 0, 400, 0, None)
        self.assertGreaterEqual(d_mid, MIN_MOVE_DURATION_MS)
        self.assertLessEqual(d_mid, MAX_MOVE_DURATION_MS)

    def test_launch_rejects_krunner(self) -> None:
        res = launch_application("krunner")
        self.assertFalse(res["ok"])
        self.assertEqual(_clean_exec_argv("spotify --uri=%U %f"), ["spotify"])

    def test_phrase_candidates_and_text_score(self) -> None:
        words = [
            {"text": "New", "x": 20.0, "y": 15.0, "bbox": [10, 10, 20, 10], "conf": 95.0, "line_key": ("1", "1", "1")},
            {"text": "Chat", "x": 45.0, "y": 15.0, "bbox": [35, 10, 20, 10], "conf": 94.0, "line_key": ("1", "1", "1")},
        ]
        cands = _build_phrase_candidates(words)
        texts = [c["text"] for c in cands]
        self.assertIn("New Chat", texts)
        self.assertGreater(_score_text_match("New Chat", "new chat"), _score_text_match("New Chat Window", "new chat"))

    def test_ocr_find_text_and_grid_offset(self) -> None:
        img = Image.new("RGB", (320, 120), (20, 24, 34))
        draw = ImageDraw.Draw(img)
        draw.text((80, 42), "PlaySong", fill=(245, 248, 255))
        res = find_text_targets(img, query="PlaySong", offset_x=100, offset_y=200)
        self.assertTrue(res["ok"])
        if res["matches"]:
            m = res["matches"][0]
            self.assertGreaterEqual(m["x"], 150.0)
            self.assertGreaterEqual(m["y"], 220.0)

        gridded = draw_coordinate_grid(img, offset_x=100, offset_y=200, scale_out=2.0)
        self.assertEqual(gridded.size, (320, 120))

    def test_cairo_rendering_pipeline(self) -> None:
        """Render frame, badge, trail, ripple, drag tether, and blue cursor offscreen."""
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        self.assertIsNotNone(display)
        mon = display.get_monitor(0)
        self.assertIsNotNone(mon)

        st = OverlayState(
            active=True,
            alpha=1.0,
            cursor_x=420.0,
            cursor_y=280.0,
            dragging=True,
            drag_start_x=220.0,
            drag_start_y=180.0,
            status_text="AI KONTROL • 2. İMLEÇ",
        )
        import time

        now = time.monotonic()
        st.trail.append(TrailPoint(360.0, 240.0, now - 0.05))
        st.trail.append(TrailPoint(420.0, 280.0, now))
        st.ripples.append(Ripple(420.0, 280.0, now - 0.08, style="left"))
        st.scroll_hints.append(ScrollHint(0, 1, now - 0.05))

        win = MonitorOverlayWindow(mon, st)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1366, 768)
        cr = cairo.Context(surf)
        win._draw_blue_frame(cr, 1366.0, 768.0, 1.0, now)
        win._draw_drag_tether(cr, st, 1.0, now)
        win._draw_trail(cr, st, 1.0, now)
        win._draw_ripples(cr, st, 1.0, now)
        win._draw_cursor_if_on_monitor(cr, st, 1.0, now)
        surf.flush()

        data = bytes(surf.get_data())
        # Verify border top edge pixel (x=100, y=2) has blue channel > 0 and alpha > 0
        idx = (2 * 1366 + 100) * 4  # BGRA in little-endian ARGB32
        b, g, r, a = data[idx], data[idx + 1], data[idx + 2], data[idx + 3]
        self.assertGreater(a, 150)
        self.assertGreater(b, r)

        # Verify cursor body near hotspot (x=424, y=288) has blue pixels
        c_idx = (288 * 1366 + 424) * 4
        cb, cg, cr_px, ca = data[c_idx], data[c_idx + 1], data[c_idx + 2], data[c_idx + 3]
        self.assertGreater(ca, 150)
        self.assertGreater(cb, cr_px)
        win.destroy()

    def test_xcursor_bibata_blue_pack(self) -> None:
        pack = load_cursor_pack(CURSOR_THEME_DIR, CURSOR_SPRITE_SIZE)
        self.assertIn("left_ptr", pack)
        self.assertIn("grabbing", pack)
        self.assertGreater(pack["left_ptr"].width, 16)
        self.assertGreater(pack["left_ptr"].xhot, 0)

    def test_mcp_server_handshake(self) -> None:
        proc = subprocess.run(
            [str(PROJECT_ROOT / "bin" / "bluecursor-mcp")],
            input=(
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
            ),
            text=True,
            capture_output=True,
            timeout=5,
            check=True,
        )
        lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "bluecursor")
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        self.assertIn("bluecursor_start", tool_names)
        self.assertIn("bluecursor_click", tool_names)
        self.assertIn("bluecursor_windows", tool_names)
        self.assertIn("bluecursor_batch", tool_names)
        self.assertIn("bluecursor_launch", tool_names)
        self.assertIn("bluecursor_find_text", tool_names)
        self.assertIn("bluecursor_click_text", tool_names)
        self.assertIn("bluecursor_click_ui", tool_names)
        self.assertIn("bluecursor_memory", tool_names)
        self.assertIn("bluecursor_context", tool_names)
        self.assertIn("bluecursor_lock", tool_names)
        self.assertIn("bluecursor_unlock", tool_names)
        self.assertIn("bluecursor_stop", tool_names)

    def test_ai_profiles_and_aliases(self) -> None:
        self.assertEqual(set(AI_PROFILES.keys()), {"antigravity", "codex", "claude"})
        self.assertEqual(resolve_ai_theme("gemini").name, "antigravity")
        codex = resolve_ai_theme("codex")
        chatgpt = resolve_ai_theme("chatgpt")
        self.assertEqual(codex.name, "codex")
        self.assertEqual(codex.label, "Codex")
        self.assertEqual(chatgpt.name, "codex")
        self.assertGreater(codex.primary_rgb[1], codex.primary_rgb[0])
        self.assertGreater(codex.primary_rgb[1], codex.primary_rgb[2])

        claude = resolve_ai_theme("claude")
        claudecode = resolve_ai_theme("claudecode")
        self.assertEqual(claude.name, "claude")
        self.assertEqual(claude.label, "Claude")
        self.assertEqual(claudecode.name, "claude")
        # Claude orange: Red dominant over Green, Green dominant over Blue
        self.assertGreater(claude.primary_rgb[0], claude.primary_rgb[1])
        self.assertGreater(claude.primary_rgb[1], claude.primary_rgb[2])

        custom = resolve_ai_theme("codex", label="MyCodex", color_hex="#ff3366")
        self.assertEqual(custom.label, "MyCodex")
        self.assertGreater(custom.primary_rgb[0], custom.primary_rgb[2])

    def test_tint_sprite_and_pack_recoloring(self) -> None:
        pack = load_cursor_pack(CURSOR_THEME_DIR, CURSOR_SPRITE_SIZE)
        orig = pack["left_ptr"]
        # Find a saturated blue body pixel in original Bibata-Modern-DodgerBlue sprite
        target_off = None
        for off in range(0, len(orig._buffer), 4):
            b, g, r, a = orig._buffer[off : off + 4]
            if a > 180 and b > r + 40:
                target_off = off
                break
        self.assertIsNotNone(target_off)

        codex_theme = resolve_ai_theme("codex")
        green_pack = tint_cursor_pack(pack, codex_theme.primary_rgb, grayscale=codex_theme.grayscale)
        sp_g = green_pack["left_ptr"]
        gb, gg, gr, ga = sp_g._buffer[target_off : target_off + 4]
        self.assertGreater(ga, 180)
        self.assertGreater(gg, gb)
        self.assertGreater(gg, gr)

        grey_rgb = (0.66, 0.70, 0.76)
        sp_m_single = tint_sprite(orig, grey_rgb, grayscale=1.0)
        grey_pack = tint_cursor_pack(pack, grey_rgb, grayscale=1.0)
        sp_m = grey_pack["left_ptr"]
        self.assertEqual(bytes(sp_m._buffer), bytes(sp_m_single._buffer))
        mb, mg, mr, ma = sp_m._buffer[target_off : target_off + 4]
        self.assertGreater(ma, 180)
        self.assertLessEqual(abs(int(mr) - int(mb)), 32)
        self.assertLessEqual(abs(int(mg) - int(mb)), 24)

    def test_overlay_renders_codex_green_and_custom_color(self) -> None:
        import time
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        self.assertIsNotNone(display)
        mon = display.get_monitor(0)
        self.assertIsNotNone(mon)
        now = time.monotonic()

        mgr = OverlayManager()
        mgr.set_profile("codex")
        self.assertEqual(mgr.state.theme.name, "codex")
        self.assertEqual(mgr.state.theme.label, "Codex")

        for theme, is_green in (
            (resolve_ai_theme("codex"), True),
            (resolve_ai_theme("antigravity", label="Custom", color_hex="#A8B2C1"), False),
        ):
            st = OverlayState(
                active=True,
                alpha=1.0,
                cursor_x=420.0,
                cursor_y=280.0,
                theme=theme,
            )
            win = MonitorOverlayWindow(mon, st)
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1366, 768)
            cr = cairo.Context(surf)
            win._draw_blue_frame(cr, 1366.0, 768.0, 1.0, now)
            win._draw_cursor_if_on_monitor(cr, st, 1.0, now)
            surf.flush()
            data = bytes(surf.get_data())

            idx = (2 * 1366 + 100) * 4
            b, g, r, a = data[idx], data[idx + 1], data[idx + 2], data[idx + 3]
            self.assertGreater(a, 150)
            c_idx = (288 * 1366 + 424) * 4
            cb, cg, cr_px, ca = data[c_idx], data[c_idx + 1], data[c_idx + 2], data[c_idx + 3]
            self.assertGreater(ca, 150)

            if is_green:
                self.assertGreater(g, b)
                self.assertGreater(g, r)
                self.assertGreater(cg, cb)
            else:
                self.assertLessEqual(abs(int(r) - int(b)), 32)
                self.assertLessEqual(abs(int(g) - int(b)), 24)
            win.destroy()

    def test_detect_caller_profile_env(self) -> None:
        with mock.patch.dict(os.environ, {"BLUECURSOR_PROFILE": "custom_ai"}, clear=False):
            self.assertEqual(detect_caller_profile(), "custom_ai")
        env_clean = {k: v for k, v in os.environ.items() if not k.startswith("BLUECURSOR_")}
        env_codex = {**env_clean, "CODEX_HOME": "/home/user/.codex"}
        with mock.patch.dict(os.environ, env_codex, clear=True):
            self.assertEqual(detect_caller_profile(), "codex")
        env_claude = {**env_clean, "CLAUDE_PROJECT_DIR": "/home/user/project"}
        with mock.patch.dict(os.environ, env_claude, clear=True):
            self.assertEqual(detect_caller_profile(), "claude")

    def test_mcp_server_profile_flag_handshake(self) -> None:
        proc = subprocess.run(
            [str(PROJECT_ROOT / "bin" / "bluecursor-mcp"), "--profile", "codex"],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n",
            text=True,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resp = json.loads(proc.stdout.strip().splitlines()[0])
        self.assertEqual(resp["result"]["serverInfo"]["name"], "bluecursor")

    def test_no_built_in_desktop_layout(self) -> None:
        # Panel and icon positions belong to one machine; they come from the user's own file.
        for content in (None, "not json", '{"x": 1}'):
            with tempfile.TemporaryDirectory() as td:
                panels = Path(td) / "panels.json"
                if content is not None:
                    panels.write_text(content)
                env = {"BLUECURSOR_BACKEND": "kwin", "BLUECURSOR_PANELS_PATH": str(panels)}
                with mock.patch.dict(os.environ, env, clear=False):
                    atlas = build_full_atlas()
            self.assertEqual(atlas["panels"], [], content)
            self.assertNotIn("bottom_dock_rect", atlas["system"])

    def test_pc_atlas_build_persist_and_query(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            panels = Path(td) / "panels.json"
            panels.write_text('[{"kind": "panel", "app": "plasmashell", "target": "my_clock", "x": 1, "y": 2}]')
            env = {"BLUECURSOR_BACKEND": "kwin", "BLUECURSOR_PANELS_PATH": str(panels)}
            installed = [{"kind": "app", "desktop_id": "org.example.App", "name": "Example"}]
            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch("bluecursor.atlas.scan_desktop_apps", return_value=installed):
                atlas = build_full_atlas(screen=(1366, 768), layout="Turkish")
        self.assertGreater(len(atlas["shortcuts"]), 10)
        self.assertEqual(atlas["apps"], installed)
        self.assertEqual([p["target"] for p in atlas["panels"]], ["my_clock"])
        self.assertGreater(len(atlas["ui_landmarks"]), 10)

        added = merge_window_landmarks(
            atlas,
            "firefox",
            (0, 0, 1366, 736),
            [{"name": "Test Element", "x": 683.0, "y": 368.0}],
            source="test",
        )
        self.assertEqual(added, 1)

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "pc_atlas.json"
            save_atlas(atlas, dest)
            loaded = load_or_build_atlas(dest)
            self.assertEqual(len(loaded["shortcuts"]), len(atlas["shortcuts"]))

            ff_hits = query_atlas(loaded, query="adres", app="firefox")
            self.assertTrue(any(h.get("shortcut") == "Ctrl+L" or h.get("target") == "address_bar" for h in ff_hits))

            test_hits = query_atlas(loaded, query="Test Element", category="ui")
            self.assertEqual(len(test_hits), 1)
            self.assertAlmostEqual(test_hits[0]["norm_x"], 0.5, places=2)

    def test_multi_ai_lease_queue_and_conflict(self) -> None:
        import threading
        import time

        lease = MultiAILease(default_ttl=5.0, default_wait_ms=100)
        acq = lease.acquire("codex", "Codex")
        self.assertTrue(acq["ok"])
        self.assertEqual(lease.holder(), "codex")

        # Instant conflict when wait_ms=0
        busy = lease.acquire("opencode", "OpenCode", wait_ms=0)
        self.assertFalse(busy["ok"])
        self.assertTrue(busy["busy"])
        self.assertEqual(busy["held_by"], "codex")

        # Non-owner release without force is rejected
        denied = lease.release("opencode", force=False)
        self.assertFalse(denied["ok"])

        # Queued waiter wakes up as soon as Codex releases
        waiter_res: dict = {}

        def _waiter() -> None:
            waiter_res.update(lease.acquire("opencode", "OpenCode", wait_ms=3000))

        th = threading.Thread(target=_waiter, daemon=True)
        th.start()
        time.sleep(0.06)
        self.assertIn("opencode", lease.status()["queue"])

        rel = lease.release("codex")
        self.assertTrue(rel["ok"])
        th.join(timeout=2.0)
        self.assertTrue(waiter_res.get("ok"))
        self.assertEqual(lease.holder(), "opencode")

        # Force release frees immediately
        forced = lease.release("antigravity", force=True)
        self.assertTrue(forced["ok"])
        self.assertIsNone(lease.holder())

    def test_context_collector_snapshot(self) -> None:
        ocr_lines = _group_ocr_lines([
            {"text": "SyntaxError:", "x": 100.0, "y": 50.0},
            {"text": "unexpected", "x": 200.0, "y": 52.0},
            {"text": "line", "x": 110.0, "y": 80.0},
            {"text": "42", "x": 150.0, "y": 80.0},
        ])
        self.assertEqual(ocr_lines, ["SyntaxError: unexpected", "line 42"])

        fake_kwin = mock.MagicMock()
        fake_kwin.list_windows.return_value = [
            {"caption": "Mozilla Firefox", "cls": "firefox", "x": 0, "y": 0, "w": 1366, "h": 736, "active": True, "minimized": False},
        ]
        with (
            mock.patch("bluecursor.context.read_wayland_selection", side_effect=["highlighted text", "copied text"]),
            mock.patch("bluecursor.context.lookup_window_process", return_value={"pid": 1234, "comm": "firefox", "cwd": "/home/user"}),
            mock.patch("bluecursor.context.find_ui_elements", return_value={"ok": True, "elements": [{"name": "Reload", "role": "button", "x": 94, "y": 26}]}),
            mock.patch("bluecursor.context.capture_screen_image", return_value=Image.new("RGB", (200, 100))),
            mock.patch("bluecursor.context.find_text_targets", return_value={"matches": [{"text": "Google", "x": 350.0, "y": 26.0}]}),
        ):
            snap = collect_context(fake_kwin, lock_state={"owner": "codex", "queue": []})

        self.assertTrue(snap["ok"])
        self.assertEqual(snap["active_window"]["cls"], "firefox")
        self.assertEqual(snap["selection_text"], "highlighted text")
        self.assertEqual(snap["clipboard_text"], "copied text")
        self.assertEqual(snap["ui_elements"][0]["name"], "Reload")
        self.assertEqual(snap["ocr_lines"], ["Google"])
        self.assertEqual(snap["lock"]["owner"], "codex")
        self.assertTrue(any(h.get("app") == "firefox" for h in snap["memorized_hints"]))

    def test_resolve_runtime_dir_stripped_env(self) -> None:
        uid = os.getuid()
        run_user = Path(f"/run/user/{uid}")
        with mock.patch.dict(os.environ, {}, clear=True):
            resolved = resolve_runtime_dir()
            if run_user.is_dir() and run_user.stat().st_uid == uid:
                self.assertEqual(resolved, run_user)
            else:
                self.assertEqual(resolved, Path(f"/tmp/bluecursor-{uid}"))

    def test_mcp_server_survives_tool_error_without_closing_transport(self) -> None:
        stdin_payload = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "bluecursor_context", "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bluecursor_memory", "arguments": {"query": "terminal", "limit": 2}}}),
        ]) + "\n"
        fake_stdout = io.StringIO()
        fake_client = mock.MagicMock()
        fake_client.request.side_effect = RuntimeError("BlueCursor daemon failed to start")
        with (
            mock.patch.object(sys, "argv", ["bluecursor-mcp", "--profile", "codex"]),
            mock.patch.object(sys, "stdin", io.StringIO(stdin_payload)),
            mock.patch.object(sys, "stdout", fake_stdout),
            mock.patch("bluecursor.mcp_server.BlueCursorClient", return_value=fake_client),
        ):
            rc = mcp_server.main()

        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in fake_stdout.getvalue().strip().splitlines() if line.strip()]
        self.assertEqual([msg["id"] for msg in lines], [1, 2, 3])
        self.assertTrue(lines[1]["result"]["isError"])
        self.assertFalse(lines[2]["result"]["isError"])

    def test_detect_compositor_backend(self) -> None:
        from bluecursor.config import detect_compositor_backend

        with mock.patch.dict(os.environ, {"BLUECURSOR_BACKEND": "kwin"}, clear=True):
            self.assertEqual(detect_compositor_backend(), "kwin")
        with mock.patch.dict(os.environ, {"BLUECURSOR_BACKEND": "hyprland"}, clear=True):
            self.assertEqual(detect_compositor_backend(), "hyprland")
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "abc_123"}, clear=True):
            self.assertEqual(detect_compositor_backend(), "hyprland")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}, clear=True):
            self.assertEqual(detect_compositor_backend(), "kwin")
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "Hyprland"}, clear=True):
            self.assertEqual(detect_compositor_backend(), "hyprland")

    def test_parse_monitors_geometry(self) -> None:
        from bluecursor.hyprland_bridge import parse_monitors_geometry

        self.assertEqual(
            parse_monitors_geometry([{"x": 0, "y": 0, "width": 1366, "height": 768, "scale": 1}]),
            (0, 0, 1366, 768),
        )
        # Scaled + rotated + multi-monitor offset
        self.assertEqual(
            parse_monitors_geometry([
                {"x": 0, "y": 0, "width": 2560, "height": 1440, "scale": 2.0, "transform": 0},
                {"x": 1280, "y": 0, "width": 1920, "height": 1080, "scale": 1.0, "transform": 1},
            ]),
            (0, 0, 1280 + 1080, 1920),
        )

    def test_hyprland_bridge_windows_focus_and_binds(self) -> None:
        from bluecursor.atlas import parse_hyprland_binds
        from bluecursor.hyprland_bridge import HyprlandBridge

        fake_clients = [
            {
                "address": "0xaaa",
                "mapped": True,
                "hidden": False,
                "visible": True,
                "at": [80, 30],
                "size": [1200, 700],
                "class": "firefox",
                "title": "GitHub",
                "workspace": {"name": "1"},
                "pid": 111,
            },
            {
                "address": "0xbbb",
                "mapped": True,
                "hidden": False,
                "visible": True,
                "at": [0, 0],
                "size": [1366, 768],
                "class": "bluecursor-overlay",
                "title": "",
                "workspace": {"name": "1"},
                "pid": 222,
            },
        ]
        fake_active = {"address": "0xaaa"}

        def fake_json(cmd: str, **_kw: object) -> object:
            if cmd == "clients":
                return fake_clients
            if cmd == "activewindow":
                return fake_active
            return {}

        hb = HyprlandBridge(on_user_cursor=lambda _x, _y: None)
        with (
            mock.patch("bluecursor.hyprland_bridge.hypr_ipc_json", side_effect=fake_json),
            mock.patch("bluecursor.hyprland_bridge.hypr_ipc", return_value="ok") as ipc_mock,
        ):
            wins = hb.list_windows()
            self.assertEqual(len(wins), 1)
            self.assertEqual(wins[0]["cls"], "firefox")
            self.assertTrue(wins[0]["active"])
            self.assertEqual((wins[0]["cx"], wins[0]["cy"]), (680, 380))

            focused = hb.focus_window("github")
            self.assertTrue(focused["ok"])
            self.assertTrue(focused["found"])
            ipc_mock.assert_called_once_with("dispatch focuswindow address:0xaaa", timeout=1.0)

            px, py, _ = hb.resolve_window_point(0.5, 0.5, window_query="firefox", norm=True, focus=False)
            self.assertAlmostEqual(px, 680.0)
            self.assertAlmostEqual(py, 380.0)

        binds = parse_hyprland_binds([
            {"mouse": False, "modmask": 65, "key": "Q", "dispatcher": "killactive", "arg": "", "description": ""},
        ])
        self.assertEqual(len(binds), 1)
        self.assertEqual(binds[0]["shortcut"], "Shift+Super+Q")
        self.assertEqual(binds[0]["combo"], "shift+super+q")

    def test_badge_visibility_and_corner_badge_draw(self) -> None:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        self.assertIsNotNone(display)
        mon = display.get_monitor(0)
        self.assertIsNotNone(mon)

        with mock.patch("bluecursor.overlay.OverlayManager._init_monitors", return_value=None):
            mgr = OverlayManager(show_badge=False)
        self.assertFalse(mgr.state.show_badge)
        mgr.set_badge_visible(True)
        self.assertTrue(mgr.state.show_badge)
        mgr.set_badge_visible(False)
        self.assertFalse(mgr.state.show_badge)

        st = OverlayState(active=True, alpha=1.0, show_badge=True, status_text="Antigravity • Aktif")
        win = MonitorOverlayWindow(mon, st)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 800, 400)
        cr = cairo.Context(surf)
        win._draw_corner_badge(cr, 800.0, st, 1.0)
        surf.flush()
        data = bytes(surf.get_data())
        # Verify corner badge drew non-transparent pixels in top-right area (x=760, y=24)
        idx = (24 * 800 + 760) * 4
        self.assertGreater(data[idx + 3], 100)
        win.destroy()

    def test_daemon_clamp_xy_negative_origin_and_geometry_refresh(self) -> None:
        from bluecursor.daemon import BlueCursorDaemon

        with (
            mock.patch("bluecursor.daemon.OverlayManager"),
            mock.patch("bluecursor.daemon.detect_compositor_backend", return_value="hyprland"),
            mock.patch("bluecursor.daemon.HyprlandBridge") as mock_bridge_cls,
        ):
            bridge = mock_bridge_cls.return_value
            bridge.backend_name = "hyprland"
            bridge.get_desktop_geometry.return_value = (-1920, -100, 3286, 1080)
            daemon = BlueCursorDaemon(show_badge=False)
            daemon.driver.refresh_geometry()

            self.assertEqual(daemon._clamp_xy(-2500, -500), (-1920.0, -100.0))
            self.assertEqual(daemon._clamp_xy(-1200, 400), (-1200.0, 400.0))
            self.assertEqual(daemon._clamp_xy(5000, 5000), (1365.0, 979.0))

    def test_paste_text_preserves_and_restores_clipboard(self) -> None:
        from bluecursor.input_driver import InputDriver

        driver = InputDriver(mock.MagicMock())
        calls: list[tuple[list[str], bytes | None]] = []

        def fake_run(cmd: list[str], input: bytes | None = None, **_kw: object) -> subprocess.CompletedProcess[Any]:
            calls.append((cmd, input))
            if cmd[:2] == ["wl-paste", "--list-types"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="text/plain;charset=utf-8\n", stderr="")
            if cmd[:2] == ["wl-paste", "--no-newline"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=b"eski pano", stderr=b"")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with (
            mock.patch("bluecursor.input_driver.subprocess.run", side_effect=fake_run),
            mock.patch("bluecursor.input_driver.time.sleep"),
            mock.patch.object(driver, "key_combo", return_value={"ok": True}) as combo_mock,
        ):
            res = driver._paste_text("merhaba dünya")

        self.assertTrue(res["ok"])
        combo_mock.assert_called_once_with("ctrl+v")
        copy_inputs = [inp for cmd, inp in calls if cmd[0] == "wl-copy"]
        self.assertEqual(copy_inputs, [b"merhaba d\xc3\xbcnya", b"eski pano"])


if __name__ == "__main__":
    unittest.main()
