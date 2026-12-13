"""Automatic read-only desktop context collector (window, selection, clipboard, OCR, AT-SPI, atlas)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

from .atlas import load_or_build_atlas, query_atlas
from .kwin_bridge import capture_screen_image, capture_screenshot
from .locator import find_text_targets, find_ui_elements


def read_wayland_selection(primary: bool = False, max_chars: int = 2000) -> str:
    """Safely read text from Wayland clipboard or primary selection via wl-paste."""
    base = ["wl-paste"]
    if primary:
        base.append("--primary")
    try:
        types_proc = subprocess.run(
            [*base, "--list-types"],
            capture_output=True,
            text=True,
            timeout=0.5,
        )
        if types_proc.returncode != 0:
            return ""
        mime_lines = [m.strip().lower() for m in types_proc.stdout.splitlines() if m.strip()]
        if not any(m.startswith("text/") or "utf8" in m or m == "text" for m in mime_lines):
            return ""
        text_mime = next((m for m in mime_lines if m.startswith("text/plain")), None)
        cmd = [*base, "--no-newline"]
        if text_mime:
            cmd.extend(["--type", text_mime])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=0.6)
        if proc.returncode != 0:
            return ""
        txt = proc.stdout.strip("\x00\r\n ")
        if len(txt) > max_chars:
            return txt[:max_chars] + "…"
        return txt
    except Exception:
        return ""


def lookup_window_process(cls_name: str) -> dict[str, Any] | None:
    """Best-effort lookup of PID and cwd for the active window's class name."""
    target = (cls_name or "").strip().lower()
    if not target:
        return None
    token = target.split(".")[-1]
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return None
    my_uid = os.getuid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != my_uid:
                continue
            comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip().lower()
            cmdline = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
            if token not in comm and target not in cmdline.lower():
                continue
            cwd = ""
            try:
                cwd = str((entry / "cwd").resolve())
            except OSError:
                pass
            return {
                "pid": int(entry.name),
                "comm": comm,
                "cwd": cwd,
                "cmdline": cmdline[:200],
            }
        except OSError:
            continue
    return None


def _group_ocr_lines(matches: list[dict[str, Any]], max_lines: int = 40) -> list[str]:
    """Combine OCR word boxes on the same line into readable top-to-bottom strings."""
    if not matches:
        return []
    ordered = sorted(matches, key=lambda m: (round(float(m.get("y", 0.0)) / 14.0), float(m.get("x", 0.0))))
    lines: list[list[str]] = []
    last_y: float | None = None
    for m in ordered:
        text = str(m.get("text") or "").strip()
        if not text:
            continue
        y = float(m.get("y", 0.0))
        if last_y is None or abs(y - last_y) > 14.0:
            lines.append([text])
            last_y = y
        else:
            lines[-1].append(text)
    rendered = [" ".join(words) for words in lines if words]
    return rendered[: max(1, max_lines)]


def collect_context(
    kwin: Any,
    *,
    include_ocr: bool = True,
    include_ui: bool = True,
    include_clipboard: bool = True,
    screenshot_path: str | None = None,
    clean_screenshot: bool = True,
    lock_state: dict[str, Any] | None = None,
    max_ocr_lines: int = 40,
    max_ui_elements: int = 40,
    grid_local: bool = False,
) -> dict[str, Any]:
    """Collect read-only snapshot of active window, selection, UI tree, OCR lines, and atlas hints."""
    windows = kwin.list_windows()
    visible = [
        {
            "caption": w.get("caption", ""),
            "cls": w.get("cls", ""),
            "x": w.get("x", 0),
            "y": w.get("y", 0),
            "w": w.get("w", 0),
            "h": w.get("h", 0),
            "active": bool(w.get("active")),
        }
        for w in windows
        if not w.get("minimized")
        and not str(w.get("cls") or "").startswith("python3")
        and w.get("cls") != "bluecursor-overlay"
    ]
    active = next((w for w in visible if w.get("active")), None)
    if active is None and visible:
        active = next((w for w in visible if w.get("cls") not in ("plasmashell", "waybar")), visible[0])

    active_cls = str((active or {}).get("cls") or "")
    selection_text = read_wayland_selection(primary=True) if include_clipboard else ""
    clipboard_text = read_wayland_selection(primary=False) if include_clipboard else ""
    proc_info = lookup_window_process(active_cls) if active_cls else None

    ui_elements: list[dict[str, Any]] = []
    if include_ui and active_cls:
        try:
            ui_res = find_ui_elements(query="", app_query=active_cls)
            ui_elements = list(ui_res.get("elements") or [])[:max_ui_elements]
        except Exception:
            ui_elements = []

    ocr_lines: list[str] = []
    if include_ocr and active is not None and int(active.get("w", 0)) > 20 and int(active.get("h", 0)) > 20:
        region = (int(active["x"]), int(active["y"]), int(active["w"]), int(active["h"]))
        try:
            img = capture_screen_image(region=region)
            ocr_res = find_text_targets(img, query="", offset_x=region[0], offset_y=region[1])
            ocr_lines = _group_ocr_lines(ocr_res.get("matches", []), max_lines=max_ocr_lines)
        except Exception:
            ocr_lines = []

    saved_shot = None
    if screenshot_path:
        reg = (int(active["x"]), int(active["y"]), int(active["w"]), int(active["h"])) if active else None
        saved_shot = str(capture_screenshot(Path(screenshot_path).expanduser().resolve(), grid=True, region=reg, grid_local=grid_local))

    atlas_hints: list[dict[str, Any]] = []
    if active_cls:
        try:
            atlas = load_or_build_atlas()
            atlas_hints = query_atlas(atlas, query="", app=active_cls, limit=10)
        except Exception:
            atlas_hints = []

    return {
        "ok": True,
        "captured_at": int(time.time()),
        "active_window": active,
        "visible_windows": visible,
        "process": proc_info,
        "selection_text": selection_text,
        "clipboard_text": clipboard_text,
        "ui_elements": ui_elements,
        "ocr_lines": ocr_lines,
        "memorized_hints": atlas_hints,
        "lock": lock_state or {},
        "screenshot_path": saved_shot,
        "clean_screenshot": bool(clean_screenshot and screenshot_path),
    }
