"""Configuration constants and defaults for BlueCursor."""

from dataclasses import dataclass
import os
from pathlib import Path
from typing import MutableMapping


@dataclass(frozen=True)
class AITheme:
    """Visual identity (border glow, cursor tint, corner tag) for an AI agent."""

    name: str
    label: str
    primary_rgb: tuple[float, float, float]
    secondary_rgb: tuple[float, float, float]
    glow_rgb: tuple[float, float, float]
    pill_bg_rgb: tuple[float, float, float]
    grayscale: float = 0.0


AI_PROFILES: dict[str, AITheme] = {
    "antigravity": AITheme(
        name="antigravity",
        label="Antigravity",
        primary_rgb=(0.15, 0.72, 1.0),
        secondary_rgb=(0.40, 0.88, 1.0),
        glow_rgb=(0.08, 0.50, 1.0),
        pill_bg_rgb=(0.03, 0.10, 0.24),
    ),
    "codex": AITheme(
        name="codex",
        label="Codex",
        primary_rgb=(0.09, 0.76, 0.49),
        secondary_rgb=(0.30, 0.94, 0.66),
        glow_rgb=(0.06, 0.60, 0.38),
        pill_bg_rgb=(0.03, 0.16, 0.11),
    ),
    "claude": AITheme(
        name="claude",
        label="Claude",
        primary_rgb=(0.976, 0.451, 0.086),
        secondary_rgb=(0.992, 0.729, 0.455),
        glow_rgb=(0.918, 0.345, 0.047),
        pill_bg_rgb=(0.24, 0.08, 0.02),
    ),
}

PROFILE_ALIASES: dict[str, str] = {
    "agy": "antigravity",
    "gemini": "antigravity",
    "chatgpt": "codex",
    "openai": "codex",
    "codex-cli": "codex",
    "codex-desktop": "codex",
    "claudecode": "claude",
    "claude-cli": "claude",
    "claude-code": "claude",
    "anthropic": "claude",
}


def parse_hex_rgb(raw: str) -> tuple[float, float, float] | None:
    s = raw.strip().lstrip("#")
    if len(s) != 6:
        return None
    try:
        return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)
    except ValueError:
        return None


def resolve_ai_theme(
    profile: str | None = None,
    label: str | None = None,
    color_hex: str | None = None,
) -> AITheme:
    """Resolve an AITheme by profile name/alias with optional label & hex color overrides."""
    key = (profile or "antigravity").strip().lower()
    key = PROFILE_ALIASES.get(key, key)
    base = AI_PROFILES.get(key, AI_PROFILES["antigravity"])
    custom_rgb = parse_hex_rgb(color_hex) if color_hex else None
    if custom_rgb is None and (not label or label == base.label):
        return base
    rgb = custom_rgb or base.primary_rgb
    sec = (
        min(1.0, rgb[0] * 0.7 + 0.3),
        min(1.0, rgb[1] * 0.7 + 0.3),
        min(1.0, rgb[2] * 0.7 + 0.3),
    )
    glow = (rgb[0] * 0.8, rgb[1] * 0.8, rgb[2] * 0.8)
    bg = (rgb[0] * 0.16, rgb[1] * 0.16, rgb[2] * 0.16)
    return AITheme(
        name=base.name if custom_rgb is None else key,
        label=label.strip() if label else base.label,
        primary_rgb=rgb if custom_rgb is not None else base.primary_rgb,
        secondary_rgb=sec if custom_rgb is not None else base.secondary_rgb,
        glow_rgb=glow if custom_rgb is not None else base.glow_rgb,
        pill_bg_rgb=bg if custom_rgb is not None else base.pill_bg_rgb,
        grayscale=0.0 if custom_rgb is not None else base.grayscale,
    )

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = PROJECT_ROOT / "bin"
ASSETS_DIR = PROJECT_ROOT / "assets"
CURSOR_THEME_DIR = ASSETS_DIR / "bibata-blue"
CURSOR_SPRITE_SIZE = 28
EI_HELPER_BIN = BIN_DIR / "bluecursor-ei"
WL_HELPER_BIN = BIN_DIR / "bluecursor-wl"


def detect_compositor_backend() -> str:
    """Detect active Wayland compositor backend ('hyprland' or 'kwin')."""
    override = os.environ.get("BLUECURSOR_BACKEND", "").strip().lower()
    if override in ("hyprland", "kwin"):
        return override
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    desktop = (
        os.environ.get("XDG_CURRENT_DESKTOP", "")
        + " "
        + os.environ.get("XDG_SESSION_DESKTOP", "")
    ).lower()
    if "hyprland" in desktop:
        return "hyprland"
    if "kde" in desktop or "plasma" in desktop:
        return "kwin"
    # Fallback when MCP client strips desktop env vars: check for live Hyprland socket
    hypr_dir = resolve_runtime_dir() / "hypr"
    if hypr_dir.is_dir():
        for sock in hypr_dir.glob("*/.socket.sock"):
            if sock.is_socket():
                return "hyprland"
    return "kwin"

def resolve_runtime_dir() -> Path:
    """Resolve the session runtime directory even when XDG_RUNTIME_DIR is stripped."""
    env_dir = os.environ.get("XDG_RUNTIME_DIR")
    if env_dir:
        return Path(env_dir)
    run_user = Path(f"/run/user/{os.getuid()}")
    if run_user.is_dir():
        try:
            if run_user.stat().st_uid == os.getuid():
                return run_user
        except OSError:
            pass
    return Path(f"/tmp/bluecursor-{os.getuid()}")


def ensure_session_env(env: MutableMapping[str, str]) -> None:
    """Fill in the desktop variables that some MCP clients (Codex) do not pass on."""
    runtime = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not runtime.is_dir():
        return
    env.setdefault("XDG_RUNTIME_DIR", str(runtime))
    if not env.get("WAYLAND_DISPLAY"):
        names = sorted(p.name for p in runtime.glob("wayland-*") if p.is_socket())
        # Hyprland writes the name of its socket on the second line of its lock file.
        for lock in runtime.glob("hypr/*/hyprland.lock"):
            lines = lock.read_text(errors="ignore").split()
            if len(lines) > 1 and lines[1] in names:
                names = [lines[1]]
                break
        if names:
            env["WAYLAND_DISPLAY"] = names[0]
    bus = runtime / "bus"
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and bus.is_socket():
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"


RUNTIME_DIR = resolve_runtime_dir()
SOCKET_PATH = RUNTIME_DIR / "bluecursor.sock"
PID_PATH = RUNTIME_DIR / "bluecursor.pid"
DEFAULT_SCREENSHOT_PATH = RUNTIME_DIR / "screen.png"

DBUS_BUS_NAME = "dev.bluecursor.Daemon"
DBUS_OBJECT_PATH = "/dev/bluecursor/Daemon"
DBUS_INTERFACE = "dev.bluecursor.Daemon"
KWIN_SCRIPT_NAME = "bluecursor_cursor_tracker"

# Linux input-event-codes mouse buttons
BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112

BUTTON_MAP = {
    "left": BTN_LEFT,
    "right": BTN_RIGHT,
    "middle": BTN_MIDDLE,
}

# Animation & timing defaults (near-instant yet visibly smooth)
DEFAULT_MOVE_DURATION_MS = 45
MIN_MOVE_DURATION_MS = 12
MAX_MOVE_DURATION_MS = 75
DEFAULT_DRAG_DURATION_MS = 110
DEFAULT_CLICK_HOLD_MS = 6
DOUBLE_CLICK_GAP_MS = 18
FADE_IN_MS = 65
FADE_OUT_MS = 85
INJECT_SUPPRESS_SEC = 0.035
