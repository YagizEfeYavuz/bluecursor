"""Persistent PC shortcut, app, panel, and normalized UI landmark memory for BlueCursor."""

from __future__ import annotations

import configparser
import json
import os
import time
from pathlib import Path
from typing import Any

from .config import detect_compositor_backend
from .i18n import language

DEFAULT_ATLAS_PATH = Path.home() / ".config" / "bluecursor" / "pc_atlas.json"
_KDE_SHORTCUTS_PATH = Path.home() / ".config" / "kglobalshortcutsrc"
_PLASMA_APPLETS_PATH = Path.home() / ".config" / "plasma-org.kde.plasma.desktop-appletsrc"
_KWINRC_PATH = Path.home() / ".config" / "kwinrc"
_APP_DIRS = (
    Path("/usr/share/applications"),
    Path.home() / ".local" / "share" / "applications",
)


def get_atlas_path() -> Path:
    env = os.environ.get("BLUECURSOR_ATLAS_PATH", "").strip()
    return Path(env).expanduser() if env else DEFAULT_ATLAS_PATH


def _norm_combo(raw: str) -> str:
    """Normalize KDE shortcut string (e.g. Meta+Ctrl+Left) into BlueCursor combo style."""
    primary = raw.split("\t")[0].strip()
    if not primary or primary.lower() == "none":
        return ""
    tokens = [t.strip() for t in primary.split("+")]
    mapped = ["super" if t.lower() == "meta" else t for t in tokens]
    return "+".join(mapped)


def parse_kde_global_shortcuts(path: Path | None = None) -> list[dict[str, Any]]:
    """Read active KDE/KWin/Plasma/App global shortcuts from kglobalshortcutsrc."""
    src = path or _KDE_SHORTCUTS_PATH
    if not src.is_file():
        return []
    cur = ""
    items: list[dict[str, Any]] = []
    for line in src.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1]
            continue
        if "=" not in s or "InverseAction" in cur:
            continue
        action, val = s.split("=", 1)
        if action.startswith("_k_"):
            continue
        parts = val.split(",")
        raw_sc = parts[0].strip() if parts else ""
        if not raw_sc or raw_sc.lower() == "none":
            continue
        desc = parts[2].strip() if len(parts) > 2 else ""
        app = cur
        if cur.startswith("services]["):
            app = cur[len("services][") :]
        items.append({
            "kind": "shortcut",
            "scope": "global",
            "app": app,
            "action": action,
            "shortcut": raw_sc.replace("\t", " / "),
            "combo": _norm_combo(raw_sc),
            "description": desc,
        })
    return items


def scan_desktop_apps(app_dirs: tuple[Path, ...] = _APP_DIRS) -> list[dict[str, Any]]:
    """Collect launchable .desktop entries for deterministic KRunner-free launching."""
    by_id: dict[str, dict[str, Any]] = {}
    for directory in app_dirs:
        if not directory.is_dir():
            continue
        for desktop_file in sorted(directory.glob("*.desktop")):
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(desktop_file, encoding="utf-8")
            except Exception:
                continue
            if not cp.has_section("Desktop Entry"):
                continue
            ent = cp["Desktop Entry"]
            if ent.get("NoDisplay", "").lower() == "true" or ent.get("Hidden", "").lower() == "true":
                continue
            exec_cmd = ent.get("Exec", "").strip()
            if not exec_cmd:
                continue
            by_id[desktop_file.stem] = {
                "kind": "app",
                "desktop_id": desktop_file.stem,
                "name": ent.get("Name", desktop_file.stem),
                "generic_name": ent.get("GenericName", ""),
                "exec": exec_cmd.split()[0],
                "categories": ent.get("Categories", ""),
            }
    return list(by_id.values())


def scan_plasma_config(
    applets_path: Path | None = None,
    kwin_path: Path | None = None,
) -> dict[str, Any]:
    """Read Plasma panel/tray applets and KWin virtual desktop / tiling settings."""
    ap = applets_path or _PLASMA_APPLETS_PATH
    kw = kwin_path or _KWINRC_PATH
    plasma_plugins: list[str] = []
    hidden_tray: list[str] = []
    extra_tray: list[str] = []
    if ap.is_file():
        for line in ap.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s.startswith("plugin="):
                plug = s.split("=", 1)[1].strip()
                if plug not in plasma_plugins:
                    plasma_plugins.append(plug)
            elif s.startswith("hiddenItems="):
                hidden_tray = [x for x in s.split("=", 1)[1].split(",") if x]
            elif s.startswith("extraItems="):
                extra_tray = [x for x in s.split("=", 1)[1].split(",") if x]

    desktops = 4
    if kw.is_file():
        for line in kw.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip().startswith("Number="):
                try:
                    desktops = int(line.strip().split("=", 1)[1])
                except ValueError:
                    pass
                break

    return {
        "plugins": plasma_plugins,
        "tray_extra": extra_tray,
        "tray_hidden": hidden_tray,
        "virtual_desktops": desktops,
        "tiling_ratios": [0.25, 0.5, 0.25],
    }


def load_user_panels() -> list[dict[str, Any]]:
    """KDE panel / desktop icon targets the user listed for their own screen.

    Plasma does not expose their pixel positions, so they come from
    ~/.config/bluecursor/panels.json (a list of {kind, app, target, label, x, y}).
    """
    env = os.environ.get("BLUECURSOR_PANELS_PATH", "").strip()
    src = Path(env).expanduser() if env else DEFAULT_ATLAS_PATH.with_name("panels.json")
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


# The built-in hints in both languages: (Turkish, English).
_HINT_TEXTS = (
    ("Adres çubuğuna odaklan", "Focus the address bar"),
    ("Yeni sekme aç", "Open a new tab"),
    ("Sekmeyi kapat", "Close the tab"),
    ("Kapatılan sekmeyi geri aç", "Reopen the closed tab"),
    ("Geçmiş kenar çubuğu", "History sidebar"),
    ("Yer imleri yöneticisi", "Bookmarks manager"),
    ("Sayfada bul", "Find in page"),
    ("Hızlı kanal / DM geçişi", "Switch channel or DM"),
    ("Mikrofonu sustur / aç", "Mute or unmute the microphone"),
    ("Kulaklığı kapat / aç", "Deafen or undeafen"),
    ("Kanal içinde ara", "Search in the channel"),
    ("Kullanıcı ayarları", "User settings"),
    ("Komut paleti", "Command palette"),
    ("Dosyaya hızlı git", "Go to file"),
    ("Dahili terminali aç/kapat", "Show or hide the terminal"),
    ("Klasör yolu çubuğuna yaz", "Type in the folder path bar"),
    ("Dosya ara", "Search files"),
    ("Yeni klasör oluştur", "New folder"),
    ("Gizli dosyaları göster/gizle", "Show or hide hidden files"),
    ("Yeni terminal sekmesi", "New terminal tab"),
    ("Seçili metni kopyala", "Copy the selection"),
    ("Panodan yapıştır", "Paste from the clipboard"),
    ("Kenar Çubuğu Aç/Kapat", "Show or hide the sidebar"),
    ("Geri", "Back"),
    ("Yenile", "Reload"),
    ("Adres / Arama Çubuğu (Ctrl+L önerilir)", "Address / search bar (prefer Ctrl+L)"),
    ("Dikey Sekme: Yeni Sekme", "Vertical tabs: new tab"),
    ("Firefox Ana Menü (Hamburger)", "Firefox main menu (hamburger)"),
    ("Yer İmleri (Sol Alt)", "Bookmarks (bottom left)"),
    ("Geçmiş (Sol Alt)", "History (bottom left)"),
    ("Sunucu Listesi (Sol Sütun)", "Server list (left column)"),
    ("Mikrofon Sustur", "Mute microphone"),
    ("Kulaklık Sağırlaştır", "Deafen"),
    ("Kullanıcı Ayarları", "User Settings"),
    ("Mesaj Yazma Kutusu", "Message box"),
    ("Dosya Ekle (+)", "Attach file (+)"),
    ("Discord Arama", "Discord search"),
    ("Dosyalarda Ara", "Search in Files"),
    ("Ev Klasörü (Kenar Çubuğu)", "Home folder (sidebar)"),
    ("İndirilenler (Kenar Çubuğu)", "Downloads (sidebar)"),
    ("Liste / Izgara Görünümü", "List / grid view"),
    ("Chat Giriş Kutusu", "Chat input box"),
)


def _localized(atlas: dict[str, Any]) -> dict[str, Any]:
    """Put the built-in hints, also those saved earlier, into the current language."""
    english = language() == "en"
    table = {tr if english else en: en if english else tr for tr, en in _HINT_TEXTS}
    for bucket, field in (("shortcuts", "description"), ("ui_landmarks", "label")):
        for entry in atlas.get(bucket) or []:
            # "source" marks what was read off the screen: that stays as the app wrote it.
            if not entry.get("source") and entry.get(field) in table:
                entry[field] = table[entry[field]]
    return atlas


def _builtin_app_shortcuts_and_landmarks() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Curated per-app shortcuts + verified normalized window UI landmarks."""
    shortcuts = [
        {"kind": "shortcut", "scope": "app", "app": "firefox", "action": "focus_address_bar", "shortcut": "Ctrl+L", "combo": "ctrl+l", "description": "Adres çubuğuna odaklan"},
        {"kind": "shortcut", "scope": "app", "app": "firefox", "action": "new_tab", "shortcut": "Ctrl+T", "combo": "ctrl+t", "description": "Yeni sekme aç"},
        {"kind": "shortcut", "scope": "app", "app": "firefox", "action": "close_tab", "shortcut": "Ctrl+W", "combo": "ctrl+w", "description": "Sekmeyi kapat"},
        {"kind": "shortcut", "scope": "app", "app": "firefox", "action": "reopen_tab", "shortcut": "Ctrl+Shift+T", "combo": "ctrl+shift+t", "description": "Kapatılan sekmeyi geri aç"},
        {"kind": "shortcut", "scope": "app", "app": "firefox", "action": "history", "shortcut": "Ctrl+H", "combo": "ctrl+h", "description": "Geçmiş kenar çubuğu"},
        {"kind": "shortcut", "scope": "app", "app": "firefox", "action": "bookmarks", "shortcut": "Ctrl+Shift+O", "combo": "ctrl+shift+o", "description": "Yer imleri yöneticisi"},
        {"kind": "shortcut", "scope": "app", "app": "firefox", "action": "find_in_page", "shortcut": "Ctrl+F", "combo": "ctrl+f", "description": "Sayfada bul"},
        {"kind": "shortcut", "scope": "app", "app": "discord", "action": "quick_switcher", "shortcut": "Ctrl+K", "combo": "ctrl+k", "description": "Hızlı kanal / DM geçişi"},
        {"kind": "shortcut", "scope": "app", "app": "discord", "action": "toggle_mute", "shortcut": "Ctrl+Shift+M", "combo": "ctrl+shift+m", "description": "Mikrofonu sustur / aç"},
        {"kind": "shortcut", "scope": "app", "app": "discord", "action": "toggle_deafen", "shortcut": "Ctrl+Shift+D", "combo": "ctrl+shift+d", "description": "Kulaklığı kapat / aç"},
        {"kind": "shortcut", "scope": "app", "app": "discord", "action": "search_channel", "shortcut": "Ctrl+F", "combo": "ctrl+f", "description": "Kanal içinde ara"},
        {"kind": "shortcut", "scope": "app", "app": "discord", "action": "user_settings", "shortcut": "Ctrl+,", "combo": "ctrl+comma", "description": "Kullanıcı ayarları"},
        {"kind": "shortcut", "scope": "app", "app": "antigravity", "action": "command_palette", "shortcut": "Ctrl+Shift+P", "combo": "ctrl+shift+p", "description": "Komut paleti"},
        {"kind": "shortcut", "scope": "app", "app": "antigravity", "action": "quick_open", "shortcut": "Ctrl+P", "combo": "ctrl+p", "description": "Dosyaya hızlı git"},
        {"kind": "shortcut", "scope": "app", "app": "antigravity", "action": "toggle_terminal", "shortcut": "Ctrl+`", "combo": "ctrl+grave", "description": "Dahili terminali aç/kapat"},
        {"kind": "shortcut", "scope": "app", "app": "org.gnome.Nautilus", "action": "focus_path", "shortcut": "Ctrl+L", "combo": "ctrl+l", "description": "Klasör yolu çubuğuna yaz"},
        {"kind": "shortcut", "scope": "app", "app": "org.gnome.Nautilus", "action": "search", "shortcut": "Ctrl+F", "combo": "ctrl+f", "description": "Dosya ara"},
        {"kind": "shortcut", "scope": "app", "app": "org.gnome.Nautilus", "action": "new_folder", "shortcut": "Ctrl+Shift+N", "combo": "ctrl+shift+n", "description": "Yeni klasör oluştur"},
        {"kind": "shortcut", "scope": "app", "app": "org.gnome.Nautilus", "action": "show_hidden", "shortcut": "Ctrl+H", "combo": "ctrl+h", "description": "Gizli dosyaları göster/gizle"},
        {"kind": "shortcut", "scope": "app", "app": "kitty", "action": "new_tab", "shortcut": "Ctrl+Shift+T", "combo": "ctrl+shift+t", "description": "Yeni terminal sekmesi"},
        {"kind": "shortcut", "scope": "app", "app": "kitty", "action": "copy", "shortcut": "Ctrl+Shift+C", "combo": "ctrl+shift+c", "description": "Seçili metni kopyala"},
        {"kind": "shortcut", "scope": "app", "app": "kitty", "action": "paste", "shortcut": "Ctrl+Shift+V", "combo": "ctrl+shift+v", "description": "Panodan yapıştır"},
    ]

    landmarks = [
        {"kind": "ui", "app": "firefox", "target": "sidebar_toggle", "label": "Kenar Çubuğu Aç/Kapat", "norm_x": 0.015, "norm_y": 0.035},
        {"kind": "ui", "app": "firefox", "target": "back_button", "label": "Geri", "norm_x": 0.031, "norm_y": 0.035, "shortcut": "Alt+Left"},
        {"kind": "ui", "app": "firefox", "target": "reload_button", "label": "Yenile", "norm_x": 0.069, "norm_y": 0.035, "shortcut": "Ctrl+R"},
        {"kind": "ui", "app": "firefox", "target": "address_bar", "label": "Adres / Arama Çubuğu (Ctrl+L önerilir)", "norm_x": 0.30, "norm_y": 0.035, "shortcut": "Ctrl+L"},
        {"kind": "ui", "app": "firefox", "target": "vertical_new_tab", "label": "Dikey Sekme: Yeni Sekme", "norm_x": 0.084, "norm_y": 0.171, "shortcut": "Ctrl+T"},
        {"kind": "ui", "app": "firefox", "target": "menu_button", "label": "Firefox Ana Menü (Hamburger)", "norm_x": 0.955, "norm_y": 0.035},
        {"kind": "ui", "app": "firefox", "target": "sidebar_bookmarks", "label": "Yer İmleri (Sol Alt)", "norm_x": 0.018, "norm_y": 0.965, "shortcut": "Ctrl+Shift+O"},
        {"kind": "ui", "app": "firefox", "target": "sidebar_history", "label": "Geçmiş (Sol Alt)", "norm_x": 0.083, "norm_y": 0.965, "shortcut": "Ctrl+H"},
        {"kind": "ui", "app": "discord", "target": "server_rail", "label": "Sunucu Listesi (Sol Sütun)", "norm_x": 0.025, "norm_y": 0.35},
        {"kind": "ui", "app": "discord", "target": "mic_mute", "label": "Mikrofon Sustur", "norm_x": 0.152, "norm_y": 0.944, "shortcut": "Ctrl+Shift+M"},
        {"kind": "ui", "app": "discord", "target": "deafen", "label": "Kulaklık Sağırlaştır", "norm_x": 0.194, "norm_y": 0.944, "shortcut": "Ctrl+Shift+D"},
        {"kind": "ui", "app": "discord", "target": "settings_gear", "label": "Kullanıcı Ayarları", "norm_x": 0.244, "norm_y": 0.944, "shortcut": "Ctrl+,"},
        {"kind": "ui", "app": "discord", "target": "message_input", "label": "Mesaj Yazma Kutusu", "norm_x": 0.440, "norm_y": 0.947},
        {"kind": "ui", "app": "discord", "target": "attach_plus", "label": "Dosya Ekle (+)", "norm_x": 0.291, "norm_y": 0.947},
        {"kind": "ui", "app": "discord", "target": "search_bar", "label": "Discord Arama", "norm_x": 0.873, "norm_y": 0.097, "shortcut": "Ctrl+F"},
        {"kind": "ui", "app": "org.gnome.Nautilus", "target": "search_button", "label": "Dosyalarda Ara", "norm_x": 0.022, "norm_y": 0.044, "shortcut": "Ctrl+F"},
        {"kind": "ui", "app": "org.gnome.Nautilus", "target": "sidebar_home", "label": "Ev Klasörü (Kenar Çubuğu)", "norm_x": 0.095, "norm_y": 0.125},
        {"kind": "ui", "app": "org.gnome.Nautilus", "target": "sidebar_downloads", "label": "İndirilenler (Kenar Çubuğu)", "norm_x": 0.095, "norm_y": 0.770},
        {"kind": "ui", "app": "org.gnome.Nautilus", "target": "view_toggle", "label": "Liste / Izgara Görünümü", "norm_x": 0.880, "norm_y": 0.044},
        {"kind": "ui", "app": "antigravity", "target": "new_conversation", "label": "New Conversation", "norm_x": 0.080, "norm_y": 0.174},
        {"kind": "ui", "app": "antigravity", "target": "chat_input", "label": "Chat Giriş Kutusu", "norm_x": 0.280, "norm_y": 0.930},
        {"kind": "ui", "app": "antigravity", "target": "settings", "label": "Settings", "norm_x": 0.045, "norm_y": 0.976},
    ]
    return shortcuts, landmarks


def parse_hyprland_binds(binds: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Read active Hyprland keybinds via UNIX IPC (j/binds) into normalized shortcuts."""
    if binds is None:
        try:
            from .hyprland_bridge import hypr_ipc_json

            raw = hypr_ipc_json("binds", timeout=1.0)
            binds = raw if isinstance(raw, list) else []
        except Exception:
            binds = []

    mod_flags = (
        (1, "Shift", "shift"),
        (4, "Ctrl", "ctrl"),
        (8, "Alt", "alt"),
        (64, "Super", "super"),
    )
    items: list[dict[str, Any]] = []
    for b in binds:
        if not isinstance(b, dict) or b.get("mouse"):
            continue
        key = str(b.get("key") or "").strip()
        if not key:
            continue
        mask = int(b.get("modmask") or 0)
        disp = str(b.get("dispatcher") or "").strip()
        arg = str(b.get("arg") or "").strip()
        desc = str(b.get("description") or "").strip() or (f"{disp} {arg}".strip() if disp else "")
        pretty_mods = [p for bit, p, _ in mod_flags if mask & bit]
        combo_mods = [c for bit, _, c in mod_flags if mask & bit]
        pretty = "+".join([*pretty_mods, key])
        combo = "+".join([*combo_mods, key.lower()])
        items.append({
            "kind": "shortcut",
            "scope": "global",
            "app": "hyprland",
            "action": disp or "bind",
            "shortcut": pretty,
            "combo": combo,
            "description": desc,
        })
    return items


def parse_hyprland_layers(layers: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Read active Hyprland layer-shell bars/panels via UNIX IPC (j/layers)."""
    if layers is None:
        try:
            from .hyprland_bridge import hypr_ipc_json

            raw = hypr_ipc_json("layers", timeout=1.0)
            layers = raw if isinstance(raw, dict) else {}
        except Exception:
            layers = {}

    panels: list[dict[str, Any]] = []
    for _mon_name, mon_data in layers.items():
        if not isinstance(mon_data, dict):
            continue
        levels = mon_data.get("levels") or {}
        if not isinstance(levels, dict):
            continue
        for _lvl, entries in levels.items():
            if not isinstance(entries, list):
                continue
            for ent in entries:
                if not isinstance(ent, dict):
                    continue
                ns = str(ent.get("namespace") or "").strip()
                if not ns or ns == "bluecursor-overlay":
                    continue
                w = int(ent.get("w") or 0)
                h = int(ent.get("h") or 0)
                if w <= 1 or h <= 1:
                    continue
                x = int(ent.get("x") or 0)
                y = int(ent.get("y") or 0)
                panels.append({
                    "kind": "panel",
                    "app": ns,
                    "target": ns,
                    "label": f"Hyprland Layer: {ns}",
                    "x": round(x + w / 2),
                    "y": round(y + h / 2),
                    "w": w,
                    "h": h,
                })
    return panels


def build_full_atlas(
    screen: tuple[int, int] = (1366, 768),
    layout: str = "Turkish",
) -> dict[str, Any]:
    """Perform safe passive scan of compositor configs, desktop apps, panels, and landmarks."""
    backend = detect_compositor_backend()
    app_shortcuts, ui_landmarks = _builtin_app_shortcuts_and_landmarks()
    apps = scan_desktop_apps()

    if backend == "hyprland":
        global_shortcuts = parse_hyprland_binds()
        panels = parse_hyprland_layers()
        system_extra: dict[str, Any] = {"compositor": "hyprland"}
    else:
        global_shortcuts = parse_kde_global_shortcuts()
        panels = load_user_panels()
        system_extra = {
            "compositor": "kwin",
            "plasma": scan_plasma_config(),
        }

    return _localized({
        "version": 1,
        "updated_at": int(time.time()),
        "system": {
            "screen": list(screen),
            "layout": layout,
            "keymap": "trq",
            "xkb_layout": "tr",
            **system_extra,
        },
        "shortcuts": global_shortcuts + app_shortcuts,
        "apps": apps,
        "panels": panels,
        "ui_landmarks": ui_landmarks,
    })


def save_atlas(atlas: dict[str, Any], path: Path | None = None) -> Path:
    dest = path or get_atlas_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(atlas, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(dest)
    return dest


def load_or_build_atlas(path: Path | None = None) -> dict[str, Any]:
    src = path or get_atlas_path()
    if src.is_file():
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "shortcuts" in data and "apps" in data:
                return _localized(data)
        except Exception:
            pass
    atlas = build_full_atlas()
    save_atlas(atlas, src)
    return atlas


def merge_window_landmarks(
    atlas: dict[str, Any],
    app_cls: str,
    win_rect: tuple[int, int, int, int],
    items: list[dict[str, Any]],
    source: str = "scan",
) -> int:
    """Store discovered OCR/AT-SPI targets as normalized (0..1) window coordinates."""
    wx, wy, ww, wh = win_rect
    if ww <= 0 or wh <= 0:
        return 0
    existing = atlas.setdefault("ui_landmarks", [])
    seen = {(e.get("app", "").lower(), e.get("target", "").lower()) for e in existing}
    added = 0
    for item in items:
        label = str(item.get("name") or item.get("text") or "").strip()
        if not label or len(label) < 2 or len(label) > 60:
            continue
        x = float(item.get("x", 0.0))
        y = float(item.get("y", 0.0))
        nx = max(0.0, min(1.0, round((x - wx) / float(ww), 3) if x > wx else round(x / float(ww), 3)))
        ny = max(0.0, min(1.0, round((y - wy) / float(wh), 3) if y > wy else round(y / float(wh), 3)))
        slug = f"{source}_{label.lower().replace(' ', '_')[:28]}"
        key = (app_cls.lower(), slug)
        if key in seen:
            continue
        seen.add(key)
        existing.append({
            "kind": "ui",
            "app": app_cls,
            "target": slug,
            "label": label,
            "norm_x": nx,
            "norm_y": ny,
            "source": source,
        })
        added += 1
    return added


def query_atlas(
    atlas: dict[str, Any],
    query: str = "",
    category: str | None = None,
    app: str | None = None,
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Search memorized shortcuts, apps, panels, and UI landmarks."""
    q_tokens = [t for t in (query or "").strip().lower().split() if t]
    app_f = (app or "").strip().lower()
    cat_f = (category or "").strip().lower()

    buckets: list[tuple[str, list[dict[str, Any]]]] = [
        ("shortcuts", atlas.get("shortcuts", [])),
        ("panels", atlas.get("panels", [])),
        ("ui", atlas.get("ui_landmarks", [])),
        ("apps", atlas.get("apps", [])),
    ]

    scored: list[tuple[float, dict[str, Any]]] = []
    for bucket_name, entries in buckets:
        if cat_f and cat_f not in bucket_name and not any(cat_f == str(e.get("kind", "")).lower() for e in entries[:1]):
            continue
        for entry in entries:
            e_app = str(entry.get("app") or entry.get("desktop_id") or entry.get("name") or "").lower()
            if app_f and app_f not in e_app and app_f not in str(entry).lower():
                continue
            hay = " ".join(
                str(entry.get(k, ""))
                for k in ("app", "action", "shortcut", "description", "desktop_id", "name", "generic_name", "target", "label")
            ).lower()
            if q_tokens:
                hits = sum(1 for tok in q_tokens if tok in hay)
                if hits == 0:
                    continue
                score = hits / len(q_tokens)
                if " ".join(q_tokens) in hay:
                    score += 0.5
            else:
                score = 1.0
            if bucket_name == "shortcuts" and entry.get("scope") == "global":
                score += 0.1
            scored.append((score, entry))

    scored.sort(key=lambda pair: -pair[0])
    return [item for _, item in scored[: max(1, limit)]]
