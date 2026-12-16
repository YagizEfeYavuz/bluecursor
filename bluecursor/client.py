"""CLI client and socket transport for BlueCursor."""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .atlas import build_full_atlas, get_atlas_path, load_or_build_atlas, merge_window_landmarks, query_atlas, save_atlas
from .i18n import t
from .config import (
    DEFAULT_SCREENSHOT_PATH,
    PID_PATH,
    PROJECT_ROOT,
    RUNTIME_DIR,
    SOCKET_PATH,
    ensure_session_env,
)


def detect_caller_profile() -> str:
    """Detect calling AI agent from environment variables or parent process ancestry."""
    explicit = os.environ.get("BLUECURSOR_PROFILE", "").strip().lower()
    if explicit:
        return explicit
    if os.environ.get("CODEX_HOME") or os.environ.get("CODEX_CLI_PATH") or os.environ.get("CODEX_THREAD_ID"):
        return "codex"
    if os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("CLAUDE_CODE_ENTRY"):
        return "claude"

    pid = os.getppid()
    for _ in range(10):
        if pid <= 1:
            break
        try:
            stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore").lower()
            rparen = stat_txt.rfind(")")
            comm = stat_txt[stat_txt.find("(") + 1 : rparen].lower() if rparen > 0 else ""
            fields = stat_txt[rparen + 2 :].split() if rparen > 0 else []
            ppid = int(fields[1]) if len(fields) > 1 else 0
        except OSError:
            break

        hay = f"{comm} {cmdline}"
        if "codex" in hay or "/usr/lib/chatgpt" in hay:
            return "codex"
        if "claude" in hay:
            return "claude"
        if "antigravity" in hay:
            return "antigravity"
        pid = ppid
    return "antigravity"


def daemon_mismatch(client: Any) -> str | None:
    """What is running, if the daemon is not this version; None if it is.

    The daemon outlives an upgrade, and an old one silently ignores new request keys.
    """
    if client.__dict__.get("_daemon_current"):
        return None
    running = client.request({"cmd": "status"}, timeout=5.0).get("version")
    if running == __version__:
        client._daemon_current = True
        return None
    return t("stale_daemon", running=running or "< 1.1.0", version=__version__)


class BlueCursorClient:
    """Client talking to the BlueCursor Unix socket daemon (auto-spawning if needed)."""

    def __init__(self, auto_start: bool = True) -> None:
        self.auto_start = auto_start

    def ensure_daemon(self) -> None:
        if self._can_ping():
            return
        if not self.auto_start:
            raise RuntimeError("BlueCursor daemon is not running")

        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        log_path = RUNTIME_DIR / "bluecursor-daemon.log"
        env = os.environ.copy()
        ensure_session_env(env)
        env["PYTHONPATH"] = f"{PROJECT_ROOT}:{env.get('PYTHONPATH', '')}".rstrip(":")
        with open(log_path, "ab") as log_file:
            subprocess.Popen(
                [sys.executable, "-m", "bluecursor.daemon"],
                cwd=str(PROJECT_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=log_file,
                start_new_session=True,
            )

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self._can_ping():
                return
            time.sleep(0.025)
        raise RuntimeError(f"BlueCursor daemon failed to start; see {log_path}")

    def _can_ping(self) -> bool:
        if not SOCKET_PATH.exists():
            return False
        try:
            res = self._raw_request({"cmd": "ping"}, timeout=0.6)
            return bool(res.get("ok"))
        except TimeoutError:
            return True  # busy, not dead: spawning another would orphan this one
        except OSError:
            return False

    def _raw_request(self, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(SOCKET_PATH))
            s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        if not data:
            raise RuntimeError("Empty response from BlueCursor daemon")
        return json.loads(data.decode("utf-8"))

    def request(self, payload: dict[str, Any], timeout: float = 90.0) -> dict[str, Any]:
        self.ensure_daemon()
        return self._raw_request(payload, timeout=timeout)

    def stop_daemon(self) -> dict[str, Any]:
        if self._can_ping():
            return self._raw_request({"cmd": "shutdown"}, timeout=3.0)
        if PID_PATH.exists():
            try:
                pid = int(PID_PATH.read_text(encoding="utf-8").strip())
                os.kill(pid, signal.SIGTERM)
                return {"ok": True, "killed": pid}
            except (ValueError, ProcessLookupError, OSError):
                pass
        return {"ok": True, "already_stopped": True}


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--profile", default=argparse.SUPPRESS, help="AI profile (antigravity, codex, claude)")
    common.add_argument("--label", default=argparse.SUPPRESS, help="Override cursor corner badge text")
    common.add_argument("--color", default=argparse.SUPPRESS, help="Override theme hex color (e.g. #10A37F)")
    common.add_argument("--wait-lock-ms", type=int, default=argparse.SUPPRESS, help="Max ms to wait in Multi-AI queue (0 = instant fail if busy)")
    common.add_argument("--force", action="store_true", default=argparse.SUPPRESS, help="Force acquire/release Multi-AI lock")
    common.add_argument("--ttl", type=float, default=argparse.SUPPRESS, help="Multi-AI lease TTL in seconds")

    p = argparse.ArgumentParser(
        prog="bluecursor",
        parents=[common],
        description="Dedicated AI 2nd cursor and screen-frame desktop controller.",
    )
    sub = p.add_subparsers(dest="subcmd", required=True)

    s_start = sub.add_parser("start", parents=[common], help="Show screen frame and AI 2nd cursor")
    s_start.add_argument("--status", default=None, help="Optional status pill text")
    s_start.add_argument("--badge", action="store_true", help="Show corner status pill badge")

    sub.add_parser("stop", parents=[common], help="Fade out and hide screen frame and 2nd cursor")
    sub.add_parser("status", parents=[common], help="Show current daemon, profile, and cursor state")
    sub.add_parser("profiles", parents=[common], help="List all AI theme profiles and colors")

    s_mv = sub.add_parser("move", parents=[common], help="Smoothly glide 2nd cursor to (x, y)")
    s_mv.add_argument("x", type=float)
    s_mv.add_argument("y", type=float)
    s_mv.add_argument("--duration", type=int, default=None, help="Glide duration in ms")
    s_mv.add_argument("--instant", action="store_true", help="Zero animation delay")
    s_mv.add_argument("--window", default=None, help="Interpret (x, y) relative to matching window")
    s_mv.add_argument("--norm", action="store_true", help="With --window, interpret (x, y) as 0..1 fraction")

    s_hv = sub.add_parser("hover", parents=[common], help="Glide AI cursor and keep OS pointer hovering at (x, y)")
    s_hv.add_argument("x", type=float)
    s_hv.add_argument("y", type=float)
    s_hv.add_argument("--duration", type=int, default=None)
    s_hv.add_argument("--instant", action="store_true")
    s_hv.add_argument("--window", default=None)
    s_hv.add_argument("--norm", action="store_true")

    for cname, chelp in (
        ("click", "Glide AI cursor and click at (x, y) or current position"),
        ("double-click", "Glide AI cursor and double-click"),
        ("right-click", "Glide AI cursor and right-click"),
        ("middle-click", "Glide AI cursor and middle-click"),
    ):
        sc = sub.add_parser(cname, parents=[common], help=chelp)
        sc.add_argument("x", type=float, nargs="?", default=None)
        sc.add_argument("y", type=float, nargs="?", default=None)
        if cname == "click":
            sc.add_argument("--button", choices=("left", "right", "middle"), default="left")
            sc.add_argument("--count", type=int, default=1)
        sc.add_argument("--duration", type=int, default=None)
        sc.add_argument("--instant", action="store_true", help="Zero glide delay before clicking")
        sc.add_argument("--window", default=None, help="Click relative to matching window")
        sc.add_argument("--norm", action="store_true", help="With --window, interpret (x, y) in 0..1")
        sc.add_argument("--keep-pointer", action="store_true", help="Do not restore user's OS cursor after clicking")

    s_dr = sub.add_parser("drag", help="Drag from (x1, y1) to (x2, y2)")
    s_dr.add_argument("x1", type=float)
    s_dr.add_argument("y1", type=float)
    s_dr.add_argument("x2", type=float)
    s_dr.add_argument("y2", type=float)
    s_dr.add_argument("--duration", type=int, default=None)
    s_dr.add_argument("--keep-pointer", action="store_true")

    s_sc = sub.add_parser("scroll", help="Scroll at (x, y) or current cursor position")
    s_sc.add_argument("x", type=float, nargs="?", default=None)
    s_sc.add_argument("y", type=float, nargs="?", default=None)
    s_sc.add_argument("--dx", type=int, default=0, help="Horizontal wheel steps (+right / -left)")
    s_sc.add_argument("--dy", type=int, default=0, help="Vertical wheel steps (+down / -up)")
    s_sc.add_argument("--up", type=int, default=0, help="Convenience: scroll up N wheel steps")
    s_sc.add_argument("--down", type=int, default=0, help="Convenience: scroll down N wheel steps")
    s_sc.add_argument("--duration", type=int, default=None)
    s_sc.add_argument("--instant", action="store_true")
    s_sc.add_argument("--window", default=None)
    s_sc.add_argument("--norm", action="store_true")
    s_sc.add_argument("--keep-pointer", action="store_true")

    s_ty = sub.add_parser("type", parents=[common], help="Type UTF-8 text (Turkish & Unicode supported)")
    s_ty.add_argument("text", help="Text to type")
    s_ty.add_argument("--paste", action="store_true", help="Use clipboard paste (Ctrl+V)")

    s_ky = sub.add_parser("key", parents=[common], help="Press key or combo (e.g. Return, ctrl+c, alt+Tab)")
    s_ky.add_argument("combo")

    s_kd = sub.add_parser("keydown", parents=[common], help="Press and hold a key (e.g. shift, ctrl, a)")
    s_kd.add_argument("key")

    s_ku = sub.add_parser("keyup", parents=[common], help="Release a held key")
    s_ku.add_argument("key")

    s_ss = sub.add_parser("screenshot", help="Capture fast desktop/window/region PNG via KWin ScreenShot2")
    s_ss.add_argument("path", nargs="?", default=str(DEFAULT_SCREENSHOT_PATH))
    s_ss.add_argument("--clean", action="store_true", help="Temporarily hide overlay during capture")
    s_ss.add_argument("--grid", action="store_true", help="Overlay 50/100px desktop coordinate grid")
    s_ss.add_argument("--window", default=None, help="Crop screenshot to matching window")
    s_ss.add_argument("--region", default=None, help="Crop region 'x,y,w,h'")
    s_ss.add_argument("--scale", type=float, default=1.0, help="Zoom output scale (e.g. 2.0)")

    sub.add_parser("windows", help="List open KWin window regions in JSON (no overlay shown)")
    s_fo = sub.add_parser("focus", help="Focus an open window by class or title")
    s_fo.add_argument("query")

    s_la = sub.add_parser("launch", help="Launch app directly via .desktop/binary (NEVER uses KRunner)")
    s_la.add_argument("app", help="App name or command (e.g. spotify, kitty, firefox)")
    s_la.add_argument("--no-wait", action="store_true", help="Do not wait for window to appear")
    s_la.add_argument("--window-query", default=None, help="Override window match substring")
    s_la.add_argument("--timeout", type=int, default=4000, help="Wait timeout in ms")

    s_ww = sub.add_parser("wait-window", help="Wait until a matching KWin window appears and focus it")
    s_ww.add_argument("query")
    s_ww.add_argument("--timeout", type=int, default=5000)
    s_ww.add_argument("--no-focus", action="store_true")

    s_ft = sub.add_parser("find-text", help="Find visible UI text and exact center (x, y) via OCR")
    s_ft.add_argument("query", nargs="?", default="")
    s_ft.add_argument("--window", default=None)
    s_ft.add_argument("--region", default=None, help="Limit OCR to 'x,y,w,h'")

    s_ct = sub.add_parser("click-text", parents=[common], help="Find visible UI text and click its exact center (x, y)")
    s_ct.add_argument("query")
    s_ct.add_argument("--window", default=None)
    s_ct.add_argument("--region", default=None, help="Limit OCR to 'x,y,w,h'")
    s_ct.add_argument("--index", type=int, default=0)
    s_ct.add_argument("--button", choices=("left", "right", "middle"), default="left")
    s_ct.add_argument("--count", type=int, default=1)
    s_ct.add_argument("--instant", action="store_true")
    s_ct.add_argument("--keep-pointer", action="store_true")

    s_ui = sub.add_parser("ui-tree", help="Query AT-SPI2 accessible desktop UI elements & bounds")
    s_ui.add_argument("query", nargs="?", default="")
    s_ui.add_argument("--app", default="")

    s_cu = sub.add_parser("click-ui", parents=[common], help="Click exact center of matching AT-SPI2 accessible widget")
    s_cu.add_argument("query")
    s_cu.add_argument("--app", default="")
    s_cu.add_argument("--index", type=int, default=0)
    s_cu.add_argument("--button", choices=("left", "right", "middle"), default="left")
    s_cu.add_argument("--count", type=int, default=1)
    s_cu.add_argument("--instant", action="store_true")
    s_cu.add_argument("--keep-pointer", action="store_true")

    s_bt = sub.add_parser("batch", parents=[common], help="Execute a JSON list of actions in one atomic call")
    s_bt.add_argument("actions_json", nargs="?", default="-", help="JSON array or '-' for stdin")
    s_bt.add_argument("--auto-session", action="store_true", help="Auto start before and stop after batch")
    s_bt.add_argument("--silent", action="store_true", help="Run without showing BlueCursor overlay")
    s_bt.add_argument("--instant", action="store_true", help="Zero glide delay on all steps")

    s_mem = sub.add_parser("memory", parents=[common], help="Search memorized PC shortcuts, apps, panels, and UI landmarks")
    s_mem.add_argument("query", nargs="*", help="Keywords such as 'firefox address bar', 'file manager', 'discord mute'")
    s_mem.add_argument("--category", choices=("shortcuts", "apps", "panels", "ui"), default=None)
    s_mem.add_argument("--app", default=None)
    s_mem.add_argument("--limit", type=int, default=15)

    s_mz = sub.add_parser("memorize", parents=[common], help="Passively scan PC shortcuts, apps, panels, and open window UIs into persistent atlas")
    s_mz.add_argument("--app", default=None, help="Optionally scan a matching open window via AT-SPI/OCR")
    s_mz.add_argument("--scan-open", action="store_true", help="Scan all non-minimized open windows passively (no clicks)")

    s_ctx = sub.add_parser("context", parents=[common], help="Collect active window, selection, clipboard, UI tree, OCR, and atlas hints")
    s_ctx.add_argument("--no-ocr", action="store_true", help="Skip active-window OCR line extraction")
    s_ctx.add_argument("--no-ui", action="store_true", help="Skip AT-SPI2 UI tree inspection")
    s_ctx.add_argument("--no-clipboard", action="store_true", help="Skip Wayland clipboard & primary selection")
    s_ctx.add_argument("--screenshot", default=None, help="Optional PNG path to save cropped active window screenshot")
    s_ctx.add_argument("--no-clean", action="store_true", help="Keep BlueCursor overlay visible in screenshot")

    sub.add_parser("lock", parents=[common], help="Acquire Multi-AI session lock (or wait in queue)")
    sub.add_parser("unlock", parents=[common], help="Release Multi-AI session lock")

    s_vo = sub.add_parser("voice", help="Push-to-talk: bind `start` to a key press and `stop` to its release")
    s_vo.add_argument("action", choices=["start", "stop"])
    s_vo.add_argument("--agent", choices=["claude", "agy"], help="Who gets the command (default: claude)")

    s_dm = sub.add_parser("daemon", help="Manage background daemon")
    s_dm.add_argument("action", choices=("ensure", "stop", "restart"))

    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.subcmd == "memory":
        atlas = load_or_build_atlas()
        q_text = " ".join(args.query).strip()
        matches = query_atlas(atlas, query=q_text, category=args.category, app=args.app, limit=args.limit)
        out = {
            "ok": True,
            "atlas_path": str(get_atlas_path()),
            "counts": {
                "shortcuts": len(atlas.get("shortcuts", [])),
                "apps": len(atlas.get("apps", [])),
                "panels": len(atlas.get("panels", [])),
                "ui_landmarks": len(atlas.get("ui_landmarks", [])),
            },
            "system": atlas.get("system", {}),
            "query": q_text,
            "matches": matches,
        }
        print(json.dumps(out, ensure_ascii=False))
        return 0

    client = BlueCursorClient(auto_start=True)

    profile = getattr(args, "profile", None) or detect_caller_profile()
    label_override = getattr(args, "label", None)
    color_override = getattr(args, "color", None)
    wait_lock_ms = getattr(args, "wait_lock_ms", None)
    force_flag = getattr(args, "force", None)
    ttl_sec = getattr(args, "ttl", None)

    def _req(payload: dict[str, Any], timeout: float = 90.0) -> dict[str, Any]:
        body = dict(payload)
        body.setdefault("profile", profile)
        if label_override is not None:
            body.setdefault("label", label_override)
        if color_override is not None:
            body.setdefault("color", color_override)
        if wait_lock_ms is not None:
            body.setdefault("wait_lock_ms", int(wait_lock_ms))
        if force_flag is not None:
            body.setdefault("force", bool(force_flag))
        if ttl_sec is not None:
            body.setdefault("ttl_sec", float(ttl_sec))
        return client.request(body, timeout=timeout)

    if args.subcmd == "daemon":
        if args.action == "stop":
            res = client.stop_daemon()
        elif args.action == "restart":
            client.stop_daemon()
            time.sleep(0.25)
            client.ensure_daemon()
            res = client.request({"cmd": "status"})
        else:
            client.ensure_daemon()
            res = client.request({"cmd": "status"})
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.subcmd == "start":
        payload: dict[str, Any] = {"cmd": "start", "status": args.status}
        if args.badge:
            payload["badge"] = True
        res = _req(payload)
    elif args.subcmd == "stop":
        res = _req({"cmd": "stop"})
    elif args.subcmd == "status":
        res = _req({"cmd": "status"})
    elif args.subcmd == "profiles":
        res = _req({"cmd": "profiles"})
    elif args.subcmd == "voice":
        body = {"cmd": f"voice_{args.action}"}
        if args.agent:
            body["agent"] = args.agent
        res = client.request(body, timeout=15.0)
    elif args.subcmd == "lock":
        res = _req({"cmd": "lock"})
    elif args.subcmd == "unlock":
        res = _req({"cmd": "unlock"})
    elif args.subcmd == "context":
        shot = str(Path(args.screenshot).expanduser().resolve()) if args.screenshot else None
        res = _req({
            "cmd": "context",
            "ocr": not args.no_ocr,
            "ui": not args.no_ui,
            "clipboard": not args.no_clipboard,
            "screenshot": shot,
            "clean": not args.no_clean,
        })
    elif args.subcmd == "move":
        res = _req({
            "cmd": "move",
            "x": args.x,
            "y": args.y,
            "duration_ms": args.duration,
            "instant": args.instant,
            "window": args.window,
            "norm": args.norm,
        })
    elif args.subcmd == "hover":
        res = _req({
            "cmd": "hover",
            "x": args.x,
            "y": args.y,
            "duration_ms": args.duration,
            "instant": args.instant,
            "window": args.window,
            "norm": args.norm,
        })
    elif args.subcmd in ("click", "double-click", "right-click", "middle-click"):
        cmd_name = args.subcmd.replace("-", "_")
        payload = {
            "cmd": cmd_name,
            "x": args.x,
            "y": args.y,
            "duration_ms": args.duration,
            "instant": args.instant,
            "window": args.window,
            "norm": args.norm,
            "keep_pointer": args.keep_pointer,
        }
        if args.subcmd == "click":
            payload["button"] = args.button
            payload["count"] = args.count
        res = _req(payload)
    elif args.subcmd == "drag":
        res = _req({
            "cmd": "drag",
            "x1": args.x1,
            "y1": args.y1,
            "x2": args.x2,
            "y2": args.y2,
            "duration_ms": args.duration,
            "keep_pointer": args.keep_pointer,
        })
    elif args.subcmd == "scroll":
        dy = args.dy + args.down - args.up
        res = _req({
            "cmd": "scroll",
            "x": args.x,
            "y": args.y,
            "dx": args.dx,
            "dy": dy,
            "duration_ms": args.duration,
            "instant": args.instant,
            "window": args.window,
            "norm": args.norm,
            "keep_pointer": args.keep_pointer,
        })
    elif args.subcmd == "type":
        res = _req({"cmd": "type", "text": args.text, "paste": args.paste})
    elif args.subcmd == "key":
        res = _req({"cmd": "key", "combo": args.combo})
    elif args.subcmd in ("keydown", "keyup"):
        res = _req({"cmd": args.subcmd, "key": args.key})
    elif args.subcmd == "screenshot":
        out = Path(args.path).expanduser().resolve()
        res = _req({
            "cmd": "screenshot",
            "path": str(out),
            "clean": args.clean,
            "grid": args.grid,
            "window": args.window,
            "region": args.region,
            "scale": args.scale,
        })
    elif args.subcmd == "windows":
        res = _req({"cmd": "windows"})
    elif args.subcmd == "focus":
        res = _req({"cmd": "focus", "query": args.query})
    elif args.subcmd == "launch":
        res = _req({
            "cmd": "launch",
            "app": args.app,
            "wait_window": not args.no_wait,
            "window_query": args.window_query,
            "timeout_ms": args.timeout,
        })
    elif args.subcmd == "wait-window":
        res = _req({
            "cmd": "wait_window",
            "query": args.query,
            "timeout_ms": args.timeout,
            "focus": not args.no_focus,
        })
    elif args.subcmd == "find-text":
        res = _req({"cmd": "find_text", "query": args.query, "window": args.window, "region": args.region})
    elif args.subcmd == "click-text":
        res = _req({
            "cmd": "click_text",
            "query": args.query,
            "window": args.window,
            "region": args.region,
            "index": args.index,
            "button": args.button,
            "count": args.count,
            "instant": args.instant,
            "keep_pointer": args.keep_pointer,
        })
    elif args.subcmd == "ui-tree":
        res = _req({"cmd": "ui_tree", "query": args.query, "app": args.app})
    elif args.subcmd == "click-ui":
        res = _req({
            "cmd": "click_ui",
            "query": args.query,
            "app": args.app,
            "index": args.index,
            "button": args.button,
            "count": args.count,
            "instant": args.instant,
            "keep_pointer": args.keep_pointer,
        })
    elif args.subcmd == "batch":
        raw_text = sys.stdin.read() if args.actions_json == "-" else args.actions_json
        actions = json.loads(raw_text)
        if not isinstance(actions, list):
            raise ValueError("batch expects a JSON array of action objects")
        if any("expect" in step for step in actions) and (stale := daemon_mismatch(client)):
            print(json.dumps({"ok": False, "error": stale}, ensure_ascii=False))
            return 1
        res = _req(
            {
                "cmd": "batch",
                "steps": actions,
                "auto_session": args.auto_session,
                "silent": args.silent,
                "instant": args.instant,
            },
            timeout=180.0,
        )
    elif args.subcmd == "memorize":
        status_info = _req({"cmd": "status"})
        screen = tuple(status_info.get("screen") or [1366, 768])
        layout = str(status_info.get("layout") or "Turkish")
        prev_atlas = load_or_build_atlas()
        atlas = build_full_atlas(screen=(int(screen[0]), int(screen[1])), layout=layout)
        existing_keys = {(e.get("app", "").lower(), e.get("target", "").lower()) for e in atlas.get("ui_landmarks", [])}
        for prev_item in prev_atlas.get("ui_landmarks", []):
            k = (str(prev_item.get("app", "")).lower(), str(prev_item.get("target", "")).lower())
            if k not in existing_keys:
                atlas["ui_landmarks"].append(prev_item)
                existing_keys.add(k)
        added_ui = 0
        if args.scan_open or args.app:
            wins_res = _req({"cmd": "windows"})
            for w in wins_res.get("windows", []):
                if w.get("minimized"):
                    continue
                cls_name = str(w.get("cls") or "")
                if not cls_name or cls_name in ("plasmashell", "python3.14"):
                    continue
                if args.app and args.app.lower() not in cls_name.lower() and args.app.lower() not in str(w.get("caption", "")).lower():
                    continue
                rect = (int(w["x"]), int(w["y"]), int(w["w"]), int(w["h"]))
                ui_res = _req({"cmd": "ui_tree", "app": cls_name, "query": ""})
                added_ui += merge_window_landmarks(atlas, cls_name, rect, ui_res.get("elements", []), source="atspi")
                if w.get("active"):
                    ft_res = _req({"cmd": "find_text", "query": "", "window": cls_name})
                    added_ui += merge_window_landmarks(atlas, cls_name, rect, ft_res.get("matches", []), source="ocr")
        saved = save_atlas(atlas)
        res = {
            "ok": True,
            "atlas_path": str(saved),
            "added_live_landmarks": added_ui,
            "counts": {
                "shortcuts": len(atlas["shortcuts"]),
                "apps": len(atlas["apps"]),
                "panels": len(atlas["panels"]),
                "ui_landmarks": len(atlas["ui_landmarks"]),
            },
        }
    else:
        raise ValueError(f"Unsupported command: {args.subcmd}")

    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
