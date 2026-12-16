"""Zero-dependency stdio MCP server exposing BlueCursor computer-control tools."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .atlas import get_atlas_path, load_or_build_atlas, query_atlas
from .client import BlueCursorClient, daemon_mismatch, detect_caller_profile
from .config import DEFAULT_SCREENSHOT_PATH

TOOLS = [
    {
        "name": "bluecursor_start",
        "description": "Activate BlueCursor mode: displays the glowing blue screen border and dedicated AI 2nd blue cursor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Optional status text in the badge."},
                "badge": {"type": "boolean", "description": "Show or hide corner status badge.", "default": False},
            },
        },
    },
    {
        "name": "bluecursor_stop",
        "description": "End BlueCursor mode: hides the screen border and AI cursor. Call when the task is done, then tell the user exactly, Turkish users: \"İşlemi bitirdim. Kontrolü geri sana verdim.\" Everyone else, in their language: \"I'm done. You have control again.\"",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bluecursor_status",
        "description": "Get screen dimensions, AI 2nd cursor coordinates, user cursor coordinates, and active status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bluecursor_windows",
        "description": "List open KWin/Hyprland window regions (x, y, w, h, cx, cy) without showing the cursor overlay.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bluecursor_focus",
        "description": "Activate and focus an open window by class or caption substring.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {"query": {"type": "string"}},
        },
    },
    {
        "name": "bluecursor_launch",
        "description": "Launch an app directly via .desktop/binary and wait for its window (NEVER use KRunner/Alt+Space).",
        "inputSchema": {
            "type": "object",
            "required": ["app"],
            "properties": {
                "app": {"type": "string"},
                "wait_window": {"type": "boolean", "default": True},
                "window_query": {"type": "string"},
                "timeout_ms": {"type": "integer", "default": 4000},
            },
        },
    },
    {
        "name": "bluecursor_wait_window",
        "description": "Wait until a window matching query opens on KWin/Hyprland and focus it immediately.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "timeout_ms": {"type": "integer", "default": 5000},
                "focus": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "bluecursor_find_text",
        "description": "Locate visible UI text labels and exact pixel center (x, y) via fast OCR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "window": {"type": "string", "description": "Optional window query to crop OCR to that window"},
                "region": {"type": "string", "description": "Optional crop 'x,y,w,h' for ultra-fast OCR"},
            },
        },
    },
    {
        "name": "bluecursor_click_text",
        "description": "Find visible UI text on screen or inside a window and click its exact pixel center.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "window": {"type": "string"},
                "region": {"type": "string"},
                "index": {"type": "integer", "default": 0},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "count": {"type": "integer", "default": 1},
                "instant": {"type": "boolean", "default": False},
                "keep_pointer": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "bluecursor_ui_tree",
        "description": "Inspect AT-SPI2 accessible UI widgets and exact screen bounding boxes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "app": {"type": "string"},
            },
        },
    },
    {
        "name": "bluecursor_click_ui",
        "description": "Click the exact center of a matching AT-SPI2 accessible widget.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "app": {"type": "string"},
                "index": {"type": "integer", "default": 0},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "count": {"type": "integer", "default": 1},
                "instant": {"type": "boolean", "default": False},
                "keep_pointer": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "bluecursor_batch",
        "description": (
            "Run a sequence of BlueCursor steps (each {cmd, ...}) in one call. Stops at the first failed step; "
            "screenshot steps come back as images and `observed` says what changed overall. A step may carry "
            "`expect`, checked before the next one runs: {change: true}, {window: name} (focused window) or "
            "{text: words, region?: 'x,y,w,h'} (without region, only the changed part is read); "
            "timeout_ms inside it, default 3000, at most 10000."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["steps"],
            "properties": {
                "steps": {"type": "array", "items": {"type": "object"}},
                "auto_session": {"type": "boolean", "default": True},
                "instant": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "bluecursor_screenshot",
        "description": "Capture a screenshot PNG (full, window, or region). Its pixels become the coordinate space: click, drag, scroll and every returned x/y use them directly, with no offset or scale math.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional output PNG path."},
                "clean": {"type": "boolean", "description": "Hide BlueCursor overlay during capture.", "default": False},
                "grid": {"type": "boolean", "description": "Draw 50/100px desktop coordinate grid.", "default": False},
                "window": {"type": "string", "description": "Crop to matching window"},
                "region": {"type": "string", "description": "Crop 'x,y,w,h'"},
                "scale": {"type": "number", "default": 1.0},
            },
        },
    },
    {
        "name": "bluecursor_zoom",
        "description": "Show a region of the screen magnified, to read small text. Does not change the coordinate space: keep clicking with your last screenshot's pixels.",
        "inputSchema": {
            "type": "object",
            "required": ["region"],
            "properties": {"region": {"type": "string", "description": "'x,y,w,h' in last-screenshot pixels"}},
        },
    },
    {
        "name": "bluecursor_move",
        "description": "Smoothly glide the dedicated blue 2nd cursor to (x, y) without moving the user's real cursor.",
        "inputSchema": {
            "type": "object",
            "required": ["x", "y"],
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "duration_ms": {"type": "integer"},
            },
        },
    },
    {
        "name": "bluecursor_click",
        "description": "Glide blue 2nd cursor to (x, y), click, and restore the user's OS cursor. x,y are pixels of the last screenshot you received (desktop pixels before any screenshot); with `window` they are relative to that window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "window": {"type": "string"},
                "norm": {"type": "boolean", "default": False},
                "instant": {"type": "boolean", "default": False},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                "count": {"type": "integer", "default": 1},
                "keep_pointer": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "bluecursor_drag",
        "description": "Glide to (x1, y1) and drag smoothly to (x2, y2).",
        "inputSchema": {
            "type": "object",
            "required": ["x1", "y1", "x2", "y2"],
            "properties": {
                "x1": {"type": "number"},
                "y1": {"type": "number"},
                "x2": {"type": "number"},
                "y2": {"type": "number"},
                "duration_ms": {"type": "integer"},
            },
        },
    },
    {
        "name": "bluecursor_scroll",
        "description": "Glide blue 2nd cursor to (x, y) and scroll wheel steps (+dy down, -dy up).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "dx": {"type": "integer", "default": 0},
                "dy": {"type": "integer", "default": 0},
            },
        },
    },
    {
        "name": "bluecursor_type",
        "description": "Type UTF-8 text using the live keyboard layout (supports Turkish characters).",
        "inputSchema": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string"},
                "paste": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "bluecursor_key",
        "description": "Press a key or key combination such as Return, Escape, ctrl+c, alt+Tab.",
        "inputSchema": {
            "type": "object",
            "required": ["combo"],
            "properties": {"combo": {"type": "string"}},
        },
    },
    {
        "name": "bluecursor_keydown",
        "description": "Hold down a key (e.g. shift, ctrl, alt, super) until bluecursor_keyup.",
        "inputSchema": {
            "type": "object",
            "required": ["key"],
            "properties": {"key": {"type": "string"}},
        },
    },
    {
        "name": "bluecursor_keyup",
        "description": "Release a previously held key.",
        "inputSchema": {
            "type": "object",
            "required": ["key"],
            "properties": {"key": {"type": "string"}},
        },
    },
    {
        "name": "bluecursor_memory",
        "description": "Search the PC's memorized keyboard shortcuts, .desktop apps, Plasma dock/tray/desktop icon positions, and normalized UI button locations before guessing coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query (e.g. 'firefox adres', 'discord mikrofon', 'terminal', 'Meta+E')."},
                "category": {"type": "string", "enum": ["shortcuts", "apps", "panels", "ui"]},
                "app": {"type": "string", "description": "Optional app filter (e.g. firefox, discord, plasmashell, antigravity)."},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "bluecursor_context",
        "description": "Collect full read-only desktop context in one call: active window, visible windows, selected text, clipboard, AT-SPI UI elements, OCR text lines, memorized atlas hints, and Multi-AI lock status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ocr": {"type": "boolean", "default": False, "description": "Extract OCR text lines from active window (takes seconds)."},
                "ui": {"type": "boolean", "default": True, "description": "Inspect AT-SPI accessible UI elements."},
                "clipboard": {"type": "boolean", "default": True, "description": "Read Wayland selection & clipboard."},
                "screenshot": {"type": "boolean", "default": False, "description": "Also capture and attach active-window PNG with ruler grid."},
            },
        },
    },
    {
        "name": "bluecursor_lock",
        "description": "Acquire (or wait in queue for) the exclusive Multi-AI cursor lock before a multi-step flow.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ttl_sec": {"type": "number", "default": 30.0},
                "wait_lock_ms": {"type": "integer", "default": 5000},
                "force": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "bluecursor_unlock",
        "description": "Release the Multi-AI cursor lock so other queued AIs can proceed.",
        "inputSchema": {
            "type": "object",
            "properties": {"force": {"type": "boolean", "default": False}},
        },
    },
]


# These report what changed on screen; `observe` picks how much.
OBSERVED_TOOLS = frozenset(
    f"bluecursor_{name}" for name in ("click", "click_text", "click_ui", "drag", "scroll", "type", "key", "batch")
)
_OBSERVE = {
    "type": "string",
    "enum": ["auto", "text", "off"],
    "default": "auto",
    "description": "Report in `observed` what changed: auto adds an image of the changed part, text does not.",
}
for _tool in TOOLS:
    if _tool["name"] in OBSERVED_TOOLS:
        _tool["inputSchema"]["properties"]["observe"] = _OBSERVE


def _write_msg(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _image_content(path: Path) -> dict[str, Any]:
    return {"type": "image", "data": base64.b64encode(path.read_bytes()).decode("ascii"), "mimeType": "image/png"}


def _view_content(res: dict[str, Any]) -> list[dict[str, Any]]:
    view = (res.get("observed") or {}).get("view")
    return [_image_content(Path(view))] if view and Path(view).is_file() else []


def _call_tool(
    client: BlueCursorClient,
    name: str,
    args: dict[str, Any],
    default_profile: str = "antigravity",
    default_label: str | None = None,
    default_color: str | None = None,
) -> dict[str, Any]:
    def _send(payload: dict[str, Any], timeout: float = 90.0) -> dict[str, Any]:
        body = dict(payload)
        # Coordinates from and to this server are pixels of the last screenshot it showed.
        body.setdefault("space", "screenshot")
        if name in OBSERVED_TOOLS:
            body.setdefault("observe", "auto")
        body.setdefault("client_id", os.getpid())
        body.setdefault("profile", default_profile)
        if default_label is not None:
            body.setdefault("label", default_label)
        if default_color is not None:
            body.setdefault("color", default_color)
        return client.request(body, timeout=timeout)

    stale = daemon_mismatch(client) if name in OBSERVED_TOOLS else None
    if stale and any("expect" in step for step in args.get("steps") or []):
        # It would run every step unchecked while the caller believes it stops.
        text = json.dumps({"ok": False, "error": stale}, ensure_ascii=False)
        return {"content": [{"type": "text", "text": text}], "isError": True}

    if name == "bluecursor_start":
        res = _send({"cmd": "start", **args})
    elif name == "bluecursor_stop":
        res = _send({"cmd": "stop"})
    elif name == "bluecursor_status":
        res = _send({"cmd": "status"})
    elif name == "bluecursor_move":
        res = _send({"cmd": "move", **args})
    elif name == "bluecursor_click":
        res = _send({"cmd": "click", **args})
    elif name == "bluecursor_drag":
        res = _send({"cmd": "drag", **args})
    elif name == "bluecursor_scroll":
        res = _send({"cmd": "scroll", **args})
    elif name == "bluecursor_type":
        res = _send({"cmd": "type", **args})
    elif name == "bluecursor_key":
        res = _send({"cmd": "key", **args})
    elif name == "bluecursor_keydown":
        res = _send({"cmd": "keydown", **args})
    elif name == "bluecursor_keyup":
        res = _send({"cmd": "keyup", **args})
    elif name == "bluecursor_windows":
        res = _send({"cmd": "windows"})
    elif name == "bluecursor_focus":
        res = _send({"cmd": "focus", **args})
    elif name == "bluecursor_launch":
        res = _send({"cmd": "launch", **args})
    elif name == "bluecursor_wait_window":
        res = _send({"cmd": "wait_window", **args})
    elif name == "bluecursor_find_text":
        res = _send({"cmd": "find_text", **args})
    elif name == "bluecursor_click_text":
        res = _send({"cmd": "click_text", **args})
    elif name == "bluecursor_ui_tree":
        res = _send({"cmd": "ui_tree", **args})
    elif name == "bluecursor_click_ui":
        res = _send({"cmd": "click_ui", **args})
    elif name == "bluecursor_memory":
        atlas = load_or_build_atlas()
        matches = query_atlas(
            atlas,
            query=str(args.get("query") or ""),
            category=args.get("category"),
            app=args.get("app"),
            limit=int(args.get("limit") or 15),
        )
        if matches:
            try:  # memory is local; it must still answer when the daemon is down
                matches = _send({"cmd": "localize", "obj": matches}).get("obj", matches)
            except (RuntimeError, OSError):
                pass
        res = {
            "ok": True,
            "atlas_path": str(get_atlas_path()),
            "system": atlas.get("system", {}),
            "matches": matches,
        }
    elif name == "bluecursor_lock":
        res = _send({"cmd": "lock", **args})
    elif name == "bluecursor_unlock":
        res = _send({"cmd": "unlock", **args})
    elif name == "bluecursor_context":
        want_shot = args.get("screenshot", False)
        shot_path = None
        if isinstance(want_shot, str) and want_shot.strip():
            shot_path = str(Path(want_shot).expanduser().resolve())
        elif want_shot:
            shot_path = str(DEFAULT_SCREENSHOT_PATH)
        res = _send({
            "cmd": "context",
            "ocr": bool(args.get("ocr", False)),
            "ui": bool(args.get("ui", True)),
            "clipboard": bool(args.get("clipboard", True)),
            "screenshot": shot_path,
            "clean": True,
        })
        ctx_content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]
        if shot_path and res.get("ok") and Path(shot_path).exists():
            ctx_content.append(_image_content(Path(shot_path)))
        return {"content": ctx_content, "isError": not res.get("ok", False)}
    elif name == "bluecursor_batch":
        res = _send({"cmd": "batch", "auto_session": True, **args}, timeout=180.0)
        if stale:
            res["warning"] = stale
        batch_content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]
        for step_res in res.get("results") or []:
            shot = Path(str(step_res.get("image") or ""))
            if shot.is_file():
                batch_content.append(_image_content(shot))
        batch_content += _view_content(res)
        return {"content": batch_content, "isError": not res.get("ok", False)}
    elif name == "bluecursor_zoom":
        res = _send({"cmd": "zoom", "region": args.get("region")})
        zoom_content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]
        if res.get("ok") and Path(str(res.get("image"))).is_file():
            zoom_content.append(_image_content(Path(res["image"])))
        return {"content": zoom_content, "isError": not res.get("ok", False)}
    elif name == "bluecursor_screenshot":
        path = str(Path(args.get("path") or DEFAULT_SCREENSHOT_PATH).expanduser().resolve())
        res = _send({
            "cmd": "screenshot",
            "path": path,
            "clean": bool(args.get("clean", False)),
            "grid": bool(args.get("grid", False)),
            "window": args.get("window"),
            "region": args.get("region"),
            "scale": args.get("scale", 1.0),
        })
        content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]
        p = Path(path)
        if res.get("ok") and p.exists():
            content.append(_image_content(p))
        return {"content": content, "isError": not res.get("ok", False)}
    else:
        return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}

    if stale:
        res["warning"] = stale
    return {
        "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}, *_view_content(res)],
        "isError": not res.get("ok", False),
    }


def main() -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--label", default=None)
    ap.add_argument("--color", default=None)
    cli_args, _ = ap.parse_known_args()
    default_profile = cli_args.profile or detect_caller_profile()

    client = BlueCursorClient(auto_start=True)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = req.get("id")
        method = req.get("method", "")

        if method == "initialize":
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "bluecursor", "version": __version__},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = req.get("params") or {}
            try:
                result = _call_tool(
                    client,
                    str(params.get("name", "")),
                    dict(params.get("arguments") or {}),
                    default_profile=default_profile,
                    default_label=cli_args.label,
                    default_color=cli_args.color,
                )
            except Exception as exc:
                result = {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                    "isError": True,
                }
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": result})
        elif req_id is not None:
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
