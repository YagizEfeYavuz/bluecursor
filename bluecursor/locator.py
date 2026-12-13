"""Deterministic target locators (AT-SPI2 UI tree, fast OCR text finder) and direct app launcher."""

from __future__ import annotations

from collections import deque
import configparser
import io
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageStat

_TESS_LANG_CACHE: str | None = None
_PLACEHOLDER_RE = re.compile(r"%[fFuUdDnNickvm]")

DESKTOP_SEARCH_DIRS = (
    Path.home() / ".local" / "share" / "applications",
    Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
)


def _iter_desktop_entries() -> list[dict[str, str]]:
    seen_ids: set[str] = set()
    entries: list[dict[str, str]] = []
    for base in DESKTOP_SEARCH_DIRS:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.desktop")):
            did = path.name
            if did in seen_ids:
                continue
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(path, encoding="utf-8")
            except Exception:
                continue
            if not cp.has_section("Desktop Entry"):
                continue
            sec = cp["Desktop Entry"]
            if sec.get("NoDisplay", "").lower() == "true" or sec.get("Hidden", "").lower() == "true":
                continue
            exec_line = sec.get("Exec", "").strip()
            if not exec_line:
                continue
            seen_ids.add(did)
            entries.append({
                "id": did,
                "stem": path.stem.lower(),
                "path": str(path),
                "name": sec.get("Name", path.stem).strip(),
                "generic": sec.get("GenericName", "").strip(),
                "exec": exec_line,
            })
    return entries


def _clean_exec_argv(exec_line: str) -> list[str]:
    tokens = shlex.split(exec_line)
    cleaned: list[str] = []
    for tok in tokens:
        if _PLACEHOLDER_RE.fullmatch(tok) or _PLACEHOLDER_RE.search(tok) and tok.endswith(("%u", "%U", "%f", "%F")):
            continue
        sub = _PLACEHOLDER_RE.sub("", tok).strip()
        if sub:
            cleaned.append(sub)
    return cleaned


def launch_application(query_or_cmd: str) -> dict[str, Any]:
    """Launch a desktop application or executable directly without using KRunner."""
    raw = query_or_cmd.strip()
    if not raw:
        return {"ok": False, "error": "launch requires app name or command"}
    if "krunner" in raw.lower():
        return {"ok": False, "error": "KRunner usage is disabled; pass app name directly"}

    q_lower = raw.lower()
    entries = _iter_desktop_entries()

    best: dict[str, str] | None = None
    best_rank = 0
    for ent in entries:
        rank = 0
        exe_base = Path(_clean_exec_argv(ent["exec"])[0]).name.lower() if _clean_exec_argv(ent["exec"]) else ""
        if ent["id"].lower() == q_lower or ent["stem"] == q_lower:
            rank = 100
        elif ent["name"].lower() == q_lower:
            rank = 90
        elif exe_base == q_lower:
            rank = 85
        elif q_lower in ent["stem"] or q_lower in ent["name"].lower():
            rank = 60
        elif q_lower in ent["generic"].lower() or q_lower in exe_base:
            rank = 40
        if rank > best_rank:
            best_rank = rank
            best = ent

    if best is not None:
        if shutil.which("gtk-launch"):
            try:
                proc = subprocess.Popen(
                    ["gtk-launch", best["id"]],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return {
                    "ok": True,
                    "method": "gtk-launch",
                    "desktop_id": best["id"],
                    "name": best["name"],
                    "pid": proc.pid,
                }
            except OSError:
                pass

        argv = _clean_exec_argv(best["exec"])
        if argv:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {
                "ok": True,
                "method": "exec",
                "desktop_id": best["id"],
                "name": best["name"],
                "argv": argv,
                "pid": proc.pid,
            }

    # Direct command invocation fallback
    argv = shlex.split(raw)
    resolved = shutil.which(argv[0]) if argv else None
    if resolved:
        proc = subprocess.Popen(
            [resolved, *argv[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"ok": True, "method": "direct", "name": argv[0], "argv": argv, "pid": proc.pid}

    return {"ok": False, "error": f"Application not found: {raw}"}


def _detect_tess_lang() -> str | None:
    global _TESS_LANG_CACHE
    if _TESS_LANG_CACHE is not None:
        return _TESS_LANG_CACHE or None
    if not shutil.which("tesseract"):
        _TESS_LANG_CACHE = ""
        return None
    proc = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=3)
    langs = [ln.strip() for ln in proc.stdout.splitlines()[1:] if ln.strip() and ln.strip() != "osd"]
    if "tur" in langs and "eng" in langs:
        _TESS_LANG_CACHE = "tur+eng"
    elif "eng" in langs:
        _TESS_LANG_CACHE = "eng"
    elif "tur" in langs:
        _TESS_LANG_CACHE = "tur"
    elif "afr" in langs:
        _TESS_LANG_CACHE = "afr"
    elif langs:
        _TESS_LANG_CACHE = langs[0]
    else:
        _TESS_LANG_CACHE = ""
    return _TESS_LANG_CACHE or None


def _run_tesseract_tsv(
    img: Image.Image,
    lang: str,
    invert: bool,
    offset_x: int = 0,
    offset_y: int = 0,
    coord_scale: float = 1.0,
) -> list[dict[str, Any]]:
    gray = img.convert("L")
    if invert:
        gray = ImageOps.invert(gray)
    upscale = 2 if max(gray.width, gray.height) <= 500 else 1
    work = gray.resize((gray.width * upscale, gray.height * upscale), Image.Resampling.BILINEAR) if upscale > 1 else gray
    buf = io.BytesIO()
    work.save(buf, format="PPM")

    env = os.environ.copy()
    env["OMP_THREAD_LIMIT"] = "1"
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", lang, "--psm", "11", "--dpi", "96", "tsv"],
        input=buf.getvalue(),
        capture_output=True,
        env=env,
        timeout=15,
    )
    if proc.returncode != 0:
        return []

    words: list[dict[str, Any]] = []
    divisor = float(upscale) * coord_scale
    for raw_line in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = raw_line.split("\t")
        if len(cols) < 12:
            continue
        text = cols[11].strip()
        if not text:
            continue
        try:
            conf = float(cols[10])
            bx = int(cols[6]) / divisor
            by = int(cols[7]) / divisor
            bw = int(cols[8]) / divisor
            bh = int(cols[9]) / divisor
        except ValueError:
            continue
        if bw <= 1 or bh <= 1:
            continue
        x0 = offset_x + bx
        y0 = offset_y + by
        words.append({
            "text": text,
            "x": round(x0 + bw / 2.0, 1),
            "y": round(y0 + bh / 2.0, 1),
            "bbox": [round(x0), round(y0), round(bw), round(bh)],
            "conf": round(conf, 1),
            "line_key": (cols[2], cols[3], cols[4]),
        })
    return words


def _build_phrase_candidates(words: list[dict[str, Any]], max_words: int = 6) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = list(words)
    n = len(words)
    for i in range(n):
        w0 = words[i]
        x0, y0, bw0, bh0 = w0["bbox"]
        x1 = x0 + bw0
        y1 = y0 + bh0
        parts = [w0["text"]]
        confs = [w0["conf"]]
        for j in range(i + 1, min(n, i + max_words)):
            wj = words[j]
            if wj["line_key"] != w0["line_key"]:
                break
            jx, jy, jw, jh = wj["bbox"]
            if jx - x1 > max(48, bh0 * 3.5):
                break
            x0 = min(x0, jx)
            y0 = min(y0, jy)
            x1 = max(x1, jx + jw)
            y1 = max(y1, jy + jh)
            parts.append(wj["text"])
            confs.append(wj["conf"])
            candidates.append({
                "text": " ".join(parts),
                "x": round((x0 + x1) / 2.0, 1),
                "y": round((y0 + y1) / 2.0, 1),
                "bbox": [x0, y0, x1 - x0, y1 - y0],
                "conf": round(sum(confs) / len(confs), 1),
                "line_key": w0["line_key"],
            })
    return candidates


def _score_text_match(candidate_text: str, query: str) -> float:
    c = candidate_text.strip().lower()
    q = query.strip().lower()
    if not q:
        return 1.0
    if c == q:
        return 100.0
    if q in c:
        return 75.0 - min(25.0, (len(c) - len(q)) * 0.5)
    q_tokens = q.split()
    if len(q_tokens) > 1 and all(tok in c for tok in q_tokens):
        return 55.0
    return 0.0


def find_text_targets(
    img: Image.Image,
    query: str = "",
    offset_x: int = 0,
    offset_y: int = 0,
    coord_scale: float = 1.0,
) -> dict[str, Any]:
    """Locate visible UI text labels and exact centers via fast OCR."""
    lang = _detect_tess_lang()
    if not lang:
        return {"ok": False, "error": "tesseract or traineddata not installed", "matches": []}

    mean_luma = ImageStat.Stat(img.convert("L")).mean[0]
    primary_invert = mean_luma < 128.0

    def _search_pass(invert_flag: bool) -> list[dict[str, Any]]:
        words = _run_tesseract_tsv(
            img, lang=lang, invert=invert_flag, offset_x=offset_x, offset_y=offset_y, coord_scale=coord_scale
        )
        if not query.strip():
            return [
                {k: v for k, v in item.items() if k != "line_key"}
                for item in words[:150]
            ]
        pool = _build_phrase_candidates(words)
        hits: list[dict[str, Any]] = []
        seen_boxes: set[tuple[int, int]] = set()
        for item in pool:
            score = _score_text_match(item["text"], query)
            if score <= 0.0:
                continue
            center_key = (int(item["x"] // 6), int(item["y"] // 6))
            if center_key in seen_boxes:
                continue
            seen_boxes.add(center_key)
            hits.append({
                "text": item["text"],
                "x": item["x"],
                "y": item["y"],
                "bbox": item["bbox"],
                "conf": item["conf"],
                "score": round(score, 1),
            })
        hits.sort(key=lambda m: (m["score"], m["conf"]), reverse=True)
        return hits

    import time as _time
    t_start = _time.monotonic()
    matches = _search_pass(primary_invert)
    if query.strip() and not matches and (_time.monotonic() - t_start) < 2.0:
        matches = _search_pass(not primary_invert)

    return {"ok": True, "lang": lang, "query": query, "matches": matches[:25]}


def find_ui_elements(
    query: str = "",
    app_query: str = "",
    max_depth: int = 12,
    max_nodes: int = 2500,
) -> dict[str, Any]:
    """Query AT-SPI2 accessible desktop elements and exact screen bounding boxes."""
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except Exception as exc:
        return {"ok": False, "error": f"Atspi unavailable: {exc}", "elements": []}

    desktop = Atspi.get_desktop(0)
    if desktop is None:
        return {"ok": False, "error": "Atspi desktop unavailable", "elements": []}

    q_lower = query.strip().lower()
    app_q = app_query.strip().lower()
    elements: list[dict[str, Any]] = []
    visited = 0

    for i in range(desktop.get_child_count()):
        if visited >= max_nodes:
            break
        app = desktop.get_child_at_index(i)
        if app is None:
            continue
        app_name = str(app.get_name() or "")
        if app_q and app_q not in app_name.lower():
            continue

        queue: deque[tuple[Any, int]] = deque([(app, 0)])
        while queue and visited < max_nodes:
            node, depth = queue.popleft()
            visited += 1
            if node is None:
                continue
            name = str(node.get_name() or "").strip()
            role = str(node.get_role_name() or "")
            label = name
            if not label:
                try:
                    txt_iface = node.get_text_iface()
                    if txt_iface is not None:
                        ch_count = min(120, txt_iface.get_character_count())
                        if ch_count > 0:
                            label = str(txt_iface.get_text(0, ch_count) or "").strip()
                except Exception:
                    pass

            if label and depth > 0:
                score = _score_text_match(label, q_lower) if q_lower else 1.0
                if score > 0.0:
                    try:
                        comp = node.get_component_iface()
                        if comp is not None:
                            ext = comp.get_extents(Atspi.CoordType.SCREEN)
                            if ext.width > 1 and ext.height > 1:
                                elements.append({
                                    "app": app_name,
                                    "role": role,
                                    "name": label[:160],
                                    "x": round(ext.x + ext.width / 2.0, 1),
                                    "y": round(ext.y + ext.height / 2.0, 1),
                                    "bbox": [int(ext.x), int(ext.y), int(ext.width), int(ext.height)],
                                    "score": round(score, 1),
                                })
                    except Exception:
                        pass

            if depth < max_depth:
                try:
                    cc = min(120, node.get_child_count())
                    for ci in range(cc):
                        ch = node.get_child_at_index(ci)
                        if ch is not None:
                            queue.append((ch, depth + 1))
                except Exception:
                    pass

    if q_lower:
        elements.sort(key=lambda e: e["score"], reverse=True)
    return {"ok": True, "visited": visited, "elements": elements[:40]}
