"""Wayland Layer-Shell transparent overlay for BlueCursor's 2nd AI cursor and blue screen frame."""

from __future__ import annotations

import functools
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

from .config import (
    AI_PROFILES,
    AITheme,
    CURSOR_SPRITE_SIZE,
    CURSOR_THEME_DIR,
    FADE_IN_MS,
    FADE_OUT_MS,
    resolve_ai_theme,
)
from .xcursor import XcursorSprite, load_cursor_pack, tint_cursor_pack


FRAME_RADIUS = 18.0
FRAME_GLOW_PX = 22
APPEAR_SEC = 0.6
ICON_PX = 20
ICON_SPACE = 28  # icon or dot, and the gap after it
AGENT_ICONS = {"claude": "claude-desktop", "antigravity": "antigravity", "codex": "codex"}


def _rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


def _ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


@dataclass
class Ripple:
    x: float
    y: float
    created_at: float
    duration: float = 0.45
    style: str = "left"  # left | right | middle | double
    delay: float = 0.0


@dataclass
class ScrollHint:
    dx: int
    dy: int
    created_at: float
    duration: float = 0.48


@dataclass
class TrailPoint:
    x: float
    y: float
    created_at: float


@dataclass
class OverlayState:
    active: bool = False
    visible_for_screenshot: bool = True
    observing: bool = False  # draw only what holds still, so two frames can be compared
    shown_at: float = float("-inf")
    voice_hint: str = ""  # takes the pill over while a spoken command runs
    show_badge: bool = False
    status_text: str = "Antigravity"
    lock_hint: str = ""
    theme: AITheme = field(default_factory=lambda: AI_PROFILES["antigravity"])

    # Border fade animation
    alpha: float = 0.0
    fade_start_alpha: float = 0.0
    fade_target_alpha: float = 0.0
    fade_start_ts: float = 0.0
    fade_duration: float = 0.22

    # Cursor position & smooth glide state
    cursor_x: float = 683.0
    cursor_y: float = 384.0
    glide_start_x: float = 683.0
    glide_start_y: float = 384.0
    glide_target_x: float = 683.0
    glide_target_y: float = 384.0
    glide_start_ts: float = 0.0
    glide_duration: float = 0.0
    glide_done_cb: Callable[[], None] | None = None

    # Interaction effects
    press_ts: float = 0.0
    type_pulse_ts: float = 0.0
    dragging: bool = False
    drag_start_x: float = 0.0
    drag_start_y: float = 0.0
    trail: list[TrailPoint] = field(default_factory=list)
    ripples: list[Ripple] = field(default_factory=list)
    scroll_hints: list[ScrollHint] = field(default_factory=list)


class MonitorOverlayWindow(Gtk.Window):
    """Click-through Wayland OVERLAY window covering a single monitor."""

    def __init__(
        self,
        monitor: Gdk.Monitor,
        state: OverlayState,
        sprites: dict[str, XcursorSprite] | None = None,
        sprite_cache: dict[tuple[str, tuple[float, float, float]], dict[str, XcursorSprite]] | None = None,
    ) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.monitor = monitor
        self.state = state
        self._base_sprites = sprites if sprites is not None else load_cursor_pack(CURSOR_THEME_DIR, CURSOR_SPRITE_SIZE)
        self._sprite_cache = sprite_cache if sprite_cache is not None else {}
        self._geo = monitor.get_geometry()

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_monitor(self, monitor)
        GtkLayerShell.set_namespace(self, "bluecursor-overlay")
        GtkLayerShell.set_exclusive_zone(self, -1)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(self, edge, True)

        self.set_decorated(False)
        self.set_accept_focus(False)
        self.set_app_paintable(True)
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        self.connect("realize", self._apply_click_through)
        self.connect("size-allocate", self._on_size_allocate)
        self.connect("draw", self._on_draw)

    def _apply_click_through(self, *_args: object) -> None:
        empty = cairo.Region()
        self.input_shape_combine_region(empty)
        gdk_win = self.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(empty, 0, 0)

    def _on_size_allocate(self, *_args: object) -> None:
        self._geo = self.monitor.get_geometry()
        self._apply_click_through()

    def _on_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        st = self.state
        # An observed frame is never caught half faded: the fade would read as a change.
        alpha = 1.0 if st.observing and st.active else st.alpha
        if not st.visible_for_screenshot or alpha <= 0.002:
            return False

        now = 0.0 if st.observing else time.monotonic()  # 0: no pulse, bounce or fading extras
        w = float(self.get_allocated_width() or self._geo.width)
        h = float(self.get_allocated_height() or self._geo.height)

        self._draw_blue_frame(cr, w, h, alpha, now)
        if st.show_badge and st.status_text and not st.observing:
            self._draw_corner_badge(cr, w, st, alpha)
        if st.voice_hint or st.lock_hint:
            self._draw_lock_hint(cr, w, st, alpha)

        # Translate global coordinates to this monitor's local coordinate space
        mx = float(self._geo.x)
        my = float(self._geo.y)
        cr.save()
        cr.translate(-mx, -my)
        if not st.observing:
            self._draw_drag_tether(cr, st, alpha, now)
            self._draw_trail(cr, st, alpha, now)
            self._draw_ripples(cr, st, alpha, now)
        self._draw_cursor_if_on_monitor(cr, st, alpha, now)
        cr.restore()
        return False

    def _sprites_for(self, theme: AITheme) -> dict[str, XcursorSprite]:
        if theme.name == "antigravity" and theme.primary_rgb == AI_PROFILES["antigravity"].primary_rgb:
            return self._base_sprites
        key = (theme.name, theme.primary_rgb)
        cached = self._sprite_cache.get(key)
        if cached is None:
            cached = tint_cursor_pack(self._base_sprites, theme.primary_rgb, grayscale=theme.grayscale)
            self._sprite_cache[key] = cached
        return cached

    def _draw_blue_frame(self, cr: cairo.Context, w: float, h: float, alpha: float, now: float) -> None:
        """One rounded neon line, a narrow inward glow and a light travelling round it."""
        th = self.state.theme
        pulse = 0.86 + 0.14 * math.sin(now * 2.1)
        cr.save()

        # Glow: faint 1px-apart strokes fading inward, so there are no seams or beads.
        cr.set_line_width(1.6)
        for i in range(FRAME_GLOW_PX):
            cr.set_source_rgba(*th.primary_rgb, 0.42 * (1 - i / FRAME_GLOW_PX) ** 2.2 * alpha * pulse)
            _rounded_rect(cr, i + 0.5, i + 0.5, w - 2 * i - 1, h - 2 * i - 1, max(4.0, FRAME_RADIUS - i * 0.3))
            cr.stroke()

        # Line: the gradient axis turns, which carries the highlight around the screen.
        angle = now * 0.9
        reach = math.hypot(w, h) / 2.0
        dx, dy = math.cos(angle) * reach, math.sin(angle) * reach
        sweep = cairo.LinearGradient(w / 2 - dx, h / 2 - dy, w / 2 + dx, h / 2 + dy)
        highlight = tuple(c + (1.0 - c) * 0.75 for c in th.secondary_rgb)
        for stop, rgb in ((0.0, th.glow_rgb), (0.3, th.primary_rgb), (0.45, highlight),
                          (0.6, th.primary_rgb), (1.0, th.glow_rgb)):
            sweep.add_color_stop_rgba(stop, *rgb, alpha)
        cr.set_source(sweep)
        cr.set_line_width(3.0)
        _rounded_rect(cr, 2.5, 2.5, w - 5, h - 5, FRAME_RADIUS)
        cr.stroke()
        cr.restore()

    def _draw_drag_tether(
        self, cr: cairo.Context, st: OverlayState, alpha: float, now: float
    ) -> None:
        if not st.dragging:
            return
        pr, pg, pb = st.theme.primary_rgb
        sr, sg, sb = st.theme.secondary_rgb
        cr.save()
        cr.set_dash([6.0, 5.0], -(now * 36.0) % 11.0)
        cr.set_line_width(2.2)
        cr.set_source_rgba(pr, pg, pb, 0.88 * alpha)
        cr.move_to(st.drag_start_x, st.drag_start_y)
        cr.line_to(st.cursor_x, st.cursor_y)
        cr.stroke()

        cr.set_dash([])
        cr.arc(st.drag_start_x, st.drag_start_y, 5.0, 0, 2 * math.pi)
        cr.set_source_rgba(sr, sg, sb, 0.92 * alpha)
        cr.fill()
        cr.restore()

    def _draw_trail(
        self, cr: cairo.Context, st: OverlayState, alpha: float, now: float
    ) -> None:
        pts = [p for p in st.trail if (now - p.created_at) <= 0.22]
        if len(pts) < 2:
            return
        pr, pg, pb = st.theme.primary_rgb
        cr.save()
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        for i in range(1, len(pts)):
            p0 = pts[i - 1]
            p1 = pts[i]
            age = now - p1.created_at
            life = max(0.0, 1.0 - age / 0.22)
            frac = i / float(len(pts))
            cr.set_line_width(1.0 + 3.5 * frac * life)
            cr.set_source_rgba(pr, pg, pb, 0.44 * alpha * life * frac)
            cr.move_to(p0.x, p0.y)
            cr.line_to(p1.x, p1.y)
            cr.stroke()
        cr.restore()

    def _draw_ripples(
        self, cr: cairo.Context, st: OverlayState, alpha: float, now: float
    ) -> None:
        pr, pg, pb = st.theme.primary_rgb
        sr, sg, sb = st.theme.secondary_rgb
        for rip in st.ripples:
            elapsed = now - rip.created_at - rip.delay
            if elapsed < 0.0 or elapsed > rip.duration:
                continue
            t = elapsed / rip.duration
            ease = _ease_out_cubic(t)
            r = 4.0 + 28.0 * ease
            a = (1.0 - t) * 0.92 * alpha

            cr.save()
            if rip.style == "right":
                cr.set_dash([5.0, 4.0], 0.0)
                cr.set_source_rgba(sr, sg, sb, a)
            elif rip.style == "middle":
                cr.set_source_rgba(sr, sg, sb, a)
            else:
                cr.set_source_rgba(pr, pg, pb, a)

            cr.set_line_width(2.4 * (1.0 - 0.5 * t))
            cr.arc(rip.x, rip.y, r, 0, 2 * math.pi)
            cr.stroke()

            # Inner soft glow fill
            cr.set_dash([])
            cr.arc(rip.x, rip.y, r * 0.55, 0, 2 * math.pi)
            cr.set_source_rgba(pr, pg, pb, a * 0.18)
            cr.fill()
            cr.restore()

    def _draw_cursor_if_on_monitor(
        self, cr: cairo.Context, st: OverlayState, alpha: float, now: float
    ) -> None:
        # Allow a 48px margin so cursor body stays visible near monitor borders
        gx, gy, gw, gh = self._geo.x, self._geo.y, self._geo.width, self._geo.height
        if not (gx - 48 <= st.cursor_x <= gx + gw + 48 and gy - 48 <= st.cursor_y <= gy + gh + 48):
            return

        cx = st.cursor_x
        cy = st.cursor_y
        th = st.theme
        pr, pg, pb = th.primary_rgb
        sr, sg, sb = th.secondary_rgb
        gr, gg, gb = th.glow_rgb
        bgr, bgg, bgb = th.pill_bg_rgb

        # Press scale bounce
        press_age = now - st.press_ts
        scale = 1.0
        if 0.0 <= press_age < 0.16:
            p = press_age / 0.16
            scale = 1.0 - 0.16 * math.sin(p * math.pi)

        cr.save()
        cr.translate(cx, cy)
        cr.scale(scale, scale)

        # Hotspot aura at (0, 0)
        aura = cairo.RadialGradient(0, 0, 1.0, 0, 0, 13.0)
        aura.add_color_stop_rgba(0.0, sr, sg, sb, 0.52 * alpha)
        aura.add_color_stop_rgba(0.55, pr, pg, pb, 0.22 * alpha)
        aura.add_color_stop_rgba(1.0, gr, gg, gb, 0.0)
        cr.set_source(aura)
        cr.arc(0, 0, 13.0, 0, 2 * math.pi)
        if not st.observing:  # a soft glow would have to be left out of the comparison too
            cr.fill()
        cr.new_path()

        sprites = self._sprites_for(th)
        sprite_key = "grabbing" if st.dragging and "grabbing" in sprites else "left_ptr"
        sprite = sprites.get(sprite_key)
        if sprite is not None:
            cr.save()
            cr.set_source_surface(sprite.surface, -float(sprite.xhot), -float(sprite.yhot))
            cr.paint_with_alpha(alpha)
            cr.restore()
        else:
            def trace_arrow() -> None:
                cr.move_to(0.0, 0.0)
                cr.line_to(0.0, 22.0)
                cr.line_to(5.4, 17.0)
                cr.line_to(9.8, 25.4)
                cr.line_to(12.8, 24.0)
                cr.line_to(8.4, 15.6)
                cr.line_to(15.6, 15.4)
                cr.close_path()

            grad = cairo.LinearGradient(0.0, 0.0, 14.0, 24.0)
            grad.add_color_stop_rgba(0.0, sr, sg, sb, 0.98 * alpha)
            grad.add_color_stop_rgba(1.0, gr, gg, gb, 0.98 * alpha)
            trace_arrow()
            cr.set_source(grad)
            cr.fill_preserve()
            cr.set_line_width(1.6)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.98 * alpha)
            cr.stroke()

        # Floating AI name tag right beneath the cursor corner
        type_age = now - st.type_pulse_ts
        type_boost = 0.0
        if 0.0 <= type_age < 0.45:
            type_boost = 1.0 - type_age / 0.45

        label = f"{th.label} ⌨" if type_boost > 0.05 else th.label
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(8.8)
        ext = cr.text_extents(label)
        bw = ext.width + 14.0
        bh = 15.0
        br = 5.5
        bx = 7.0 - bw / 2.0
        by = 25.5

        cr.new_sub_path()
        cr.arc(bx + bw - br, by + br, br, -math.pi / 2, 0)
        cr.arc(bx + bw - br, by + bh - br, br, 0, math.pi / 2)
        cr.arc(bx + br, by + bh - br, br, math.pi / 2, math.pi)
        cr.arc(bx + br, by + br, br, math.pi, 3 * math.pi / 2)
        cr.close_path()

        cr.set_source_rgba(bgr, bgg, bgb, 0.92 * alpha)
        cr.fill_preserve()
        cr.set_line_width(1.15 + 0.8 * type_boost)
        cr.set_source_rgba(
            min(1.0, pr + 0.35 * type_boost),
            min(1.0, pg + 0.35 * type_boost),
            min(1.0, pb + 0.35 * type_boost),
            0.96 * alpha,
        )
        cr.stroke()

        cr.set_source_rgba(0.92, 0.96, 1.0, 0.98 * alpha)
        cr.move_to(bx + 7.0 - ext.x_bearing, by + bh / 2.0 - (ext.y_bearing + ext.height / 2.0))
        cr.show_text(label)

        # Directional scroll chevrons if scrolling
        for sh in st.scroll_hints:
            sage = now - sh.created_at
            if 0.0 <= sage <= sh.duration:
                sa = (1.0 - sage / sh.duration) * alpha
                shift = 6.0 * (sage / sh.duration)
                cr.set_line_width(2.0)
                cr.set_line_cap(cairo.LINE_CAP_ROUND)
                cr.set_source_rgba(sr, sg, sb, sa)
                if sh.dy < 0:  # scroll up
                    yy = -8.0 - shift
                    cr.move_to(-5.0, yy + 4.0)
                    cr.line_to(0.0, yy)
                    cr.line_to(5.0, yy + 4.0)
                    cr.stroke()
                elif sh.dy > 0:  # scroll down
                    yy = 31.0 + shift
                    cr.move_to(14.0, yy - 4.0)
                    cr.line_to(19.0, yy)
                    cr.line_to(24.0, yy - 4.0)
                    cr.stroke()
                if sh.dx < 0:
                    xx = -10.0 - shift
                    cr.move_to(xx + 4.0, 4.0)
                    cr.line_to(xx, 9.0)
                    cr.line_to(xx + 4.0, 14.0)
                    cr.stroke()
                elif sh.dx > 0:
                    xx = 28.0 + shift
                    cr.move_to(xx - 4.0, 4.0)
                    cr.line_to(xx, 9.0)
                    cr.line_to(xx - 4.0, 14.0)
                    cr.stroke()

        cr.restore()

    def _draw_corner_badge(
        self, cr: cairo.Context, w: float, st: OverlayState, alpha: float
    ) -> None:
        """Draw compact top-right AI status pill when --badge is enabled."""
        th = st.theme
        pr, pg, pb = th.primary_rgb
        bgr, bgg, bgb = th.pill_bg_rgb
        text = st.status_text.strip()
        if not text:
            return

        cr.save()
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(10.5)
        ext = cr.text_extents(text)
        pad_x = 12.0
        bw = min(w - 28.0, ext.width + pad_x * 2.0)
        bh = 24.0
        br = 12.0
        bx = max(14.0, w - bw - 14.0)
        by = 12.0

        cr.new_sub_path()
        cr.arc(bx + bw - br, by + br, br, -math.pi / 2, 0)
        cr.arc(bx + bw - br, by + bh - br, br, 0, math.pi / 2)
        cr.arc(bx + br, by + bh - br, br, math.pi / 2, math.pi)
        cr.arc(bx + br, by + br, br, math.pi, 3 * math.pi / 2)
        cr.close_path()

        cr.set_source_rgba(bgr, bgg, bgb, 0.90 * alpha)
        cr.fill_preserve()
        cr.set_line_width(1.4)
        cr.set_source_rgba(pr, pg, pb, 0.92 * alpha)
        cr.stroke()

        cr.set_source_rgba(0.94, 0.98, 1.0, 0.98 * alpha)
        cr.move_to(bx + pad_x - ext.x_bearing, by + bh / 2.0 - (ext.y_bearing + ext.height / 2.0))
        cr.show_text(text)
        cr.restore()


    def _draw_lock_hint(self, cr: cairo.Context, w: float, st: OverlayState, alpha: float) -> None:
        """Top-centre pill: the agent's icon, what it is doing and how to stop it."""
        th = st.theme
        text = st.voice_hint or st.lock_hint
        icon = agent_icon(th.name)
        cr.save()
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(13.0)
        ext = cr.text_extents(text)
        bw, bh = ext.width + 32.0 + ICON_SPACE, 28.0
        bx, by = (w - bw) / 2.0, 10.0
        r = bh / 2.0
        cr.new_sub_path()
        cr.arc(bx + bw - r, by + r, r, -math.pi / 2, math.pi / 2)
        cr.arc(bx + r, by + r, r, math.pi / 2, 3 * math.pi / 2)
        cr.close_path()
        cr.set_source_rgba(*th.pill_bg_rgb, 0.92 * alpha)
        cr.fill_preserve()
        cr.set_line_width(1.4)
        cr.set_source_rgba(*th.primary_rgb, 0.95 * alpha)
        cr.stroke()
        cr.set_source_rgba(0.97, 0.98, 1.0, alpha)
        cr.move_to(bx + 16.0 + ICON_SPACE - ext.x_bearing, by + bh / 2.0 - (ext.y_bearing + ext.height / 2.0))
        cr.show_text(text)
        if icon is not None:
            Gdk.cairo_set_source_pixbuf(cr, icon, bx + 10.0, by + (bh - ICON_PX) / 2.0)
            cr.paint_with_alpha(alpha)
        else:
            cr.set_source_rgba(*th.primary_rgb, alpha)
            cr.arc(bx + 10.0 + ICON_PX / 2.0, by + bh / 2.0, 6.0, 0, 2 * math.pi)
            cr.fill()
        cr.restore()


@functools.lru_cache(maxsize=8)
def agent_icon(profile: str) -> Any:
    """The agent's own icon if its app is installed: read from the system, not shipped."""
    name = AGENT_ICONS.get(profile)
    theme = Gtk.IconTheme.get_default()
    if name is None or theme is None:
        return None
    try:
        return theme.load_icon(name, ICON_PX, Gtk.IconLookupFlags.FORCE_SIZE)
    except GLib.Error:
        return None


class OverlayManager:
    """Controls all monitor overlay windows and 60fps animation updates."""

    def __init__(self, show_badge: bool = False) -> None:
        self.state = OverlayState(show_badge=show_badge)
        self._sprites = load_cursor_pack(CURSOR_THEME_DIR, CURSOR_SPRITE_SIZE)
        self._sprite_cache: dict[tuple[str, tuple[float, float, float]], dict[str, XcursorSprite]] = {}
        self.windows: list[MonitorOverlayWindow] = []
        self._timer_id: int | None = None
        self._last_idle_draw = 0.0
        self._display_signals_bound = False
        self._init_monitors()

    def _init_monitors(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            raise RuntimeError("No GDK display available")
        if not self._display_signals_bound:
            display.connect("monitor-added", self._on_monitors_changed)
            display.connect("monitor-removed", self._on_monitors_changed)
            self._display_signals_bound = True
        self._rebuild_monitors(display)

    def _on_monitors_changed(self, display: Gdk.Display, *_args: object) -> None:
        self._rebuild_monitors(display)
        if self.state.active or self.state.alpha > 0.002:
            self._show_windows()
            self._queue_draw_all()

    def _rebuild_monitors(self, display: Gdk.Display) -> None:
        for old_win in self.windows:
            try:
                old_win.destroy()
            except Exception:
                pass
        self.windows.clear()
        n = display.get_n_monitors()
        for i in range(n):
            mon = display.get_monitor(i)
            if mon is not None:
                self.windows.append(MonitorOverlayWindow(mon, self.state, self._sprites, self._sprite_cache))
        if self.windows and not self.state.active:
            geo = self.windows[0].monitor.get_geometry()
            self.state.cursor_x = geo.x + geo.width / 2.0
            self.state.cursor_y = geo.y + geo.height / 2.0

    def set_profile(
        self,
        profile: str | None = None,
        label: str | None = None,
        color_hex: str | None = None,
    ) -> AITheme:
        theme = resolve_ai_theme(profile=profile, label=label, color_hex=color_hex)
        self.state.theme = theme
        self._queue_draw_all()
        return theme

    def _ensure_timer(self) -> None:
        if self._timer_id is None:
            self._timer_id = GLib.timeout_add(16, self._tick)

    def _show_windows(self) -> None:
        for w in self.windows:
            w.show_all()

    def _hide_windows(self) -> None:
        for w in self.windows:
            w.hide()

    def activate(self, status_text: str | None = None) -> None:
        now = time.monotonic()
        if not self.state.active and self.state.alpha <= 0.002:
            self.state.shown_at = now
        self.state.active = True
        if status_text:
            self.state.status_text = status_text
        self.state.fade_start_alpha = self.state.alpha
        self.state.fade_target_alpha = 1.0
        self.state.fade_start_ts = now
        self.state.fade_duration = FADE_IN_MS / 1000.0
        self._show_windows()
        self._ensure_timer()
        self._queue_draw_all()

    def deactivate(self) -> None:
        now = time.monotonic()
        self.state.active = False
        self.state.dragging = False
        self.state.lock_hint = ""
        self.state.fade_start_alpha = self.state.alpha
        self.state.fade_target_alpha = 0.0
        self.state.fade_start_ts = now
        self.state.fade_duration = FADE_OUT_MS / 1000.0
        self._ensure_timer()
        self._queue_draw_all()

    def set_status(self, text: str) -> None:
        self.state.status_text = text
        self._queue_draw_all()

    def set_lock_hint(self, text: str) -> None:
        self.state.lock_hint = text
        self._queue_draw_all()

    def set_voice_hint(self, text: str) -> None:
        self.state.voice_hint = text
        self._queue_draw_all()

    def has_icon(self) -> bool:
        return agent_icon(self.state.theme.name) is not None

    def set_badge_visible(self, visible: bool) -> None:
        self.state.show_badge = bool(visible)
        self._queue_draw_all()

    def appearing(self) -> bool:
        """Still coming on screen: the compositor fades new layers in by its own clock."""
        return time.monotonic() - self.state.shown_at < APPEAR_SEC

    def set_observing(self, observing: bool) -> None:
        self.state.observing = observing
        self._queue_draw_all()

    def marks(self) -> list[tuple[tuple[Any, ...], tuple[int, int, int, int]]]:
        """(key, box) of what an observed frame shows of ours, in desktop pixels.

        A box whose key differs between two frames is ours, not the action's.
        """
        st = self.state
        if not st.active:
            return []
        x, y = round(st.cursor_x), round(st.cursor_y)
        sprite = self._sprites["left_ptr"]
        tag = len(st.theme.label) * 7 + 18
        out = [
            (("cursor", x, y), (x - int(sprite.xhot) - 1, y - int(sprite.yhot) - 1,
                                sprite.surface.get_width() + 2, sprite.surface.get_height() + 2)),
            (("tag", x, y), (x + 7 - tag // 2, y + 24, tag, 19)),
        ]
        band = FRAME_GLOW_PX + 2
        hint = st.voice_hint or st.lock_hint
        wide = len(hint) * 9 + 40 + ICON_SPACE
        for window in self.windows:
            geo = window._geo
            # The border is not there yet in the frame before a session's first action.
            for side, box in (
                ("top", (geo.x, geo.y, geo.width, band)),
                ("bottom", (geo.x, geo.y + geo.height - band, geo.width, band)),
                ("left", (geo.x, geo.y, band, geo.height)),
                ("right", (geo.x + geo.width - band, geo.y, band, geo.height)),
            ):
                out.append(((side, geo.x, geo.y), box))
            if hint:
                box = (geo.x + (geo.width - wide) // 2, geo.y + 8, wide, 32)
                out.append((("hint", hint, geo.x, geo.y), box))
        return out

    def set_screenshot_hidden(self, hidden: bool) -> None:
        self.state.visible_for_screenshot = not hidden
        if not hidden and (self.state.active or self.state.alpha > 0.002):
            for w in self.windows:
                if not w.get_visible():
                    w.show_all()
        self._queue_draw_all()

    def glide_to(
        self,
        x: float,
        y: float,
        duration_ms: int,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        now = time.monotonic()
        if not self.state.active:
            self.activate()
        if duration_ms <= 0:
            self.state.cursor_x = x
            self.state.cursor_y = y
            self.state.glide_duration = 0.0
            cb = on_done
            self.state.glide_done_cb = None
            self._queue_draw_all()
            if cb:
                cb()
            return

        self.state.glide_start_x = self.state.cursor_x
        self.state.glide_start_y = self.state.cursor_y
        self.state.glide_target_x = x
        self.state.glide_target_y = y
        self.state.glide_start_ts = now
        self.state.glide_duration = duration_ms / 1000.0
        self.state.glide_done_cb = on_done
        self._ensure_timer()

    def trigger_click(self, x: float, y: float, style: str = "left", double: bool = False) -> None:
        now = time.monotonic()
        self.state.press_ts = now
        self.state.ripples.append(Ripple(x=x, y=y, created_at=now, style=style))
        if double:
            self.state.ripples.append(Ripple(x=x, y=y, created_at=now, style=style, delay=0.10))
        self._ensure_timer()
        self._queue_draw_all()

    def set_dragging(self, active: bool, start_x: float = 0.0, start_y: float = 0.0) -> None:
        self.state.dragging = active
        if active:
            self.state.drag_start_x = start_x
            self.state.drag_start_y = start_y
        self._ensure_timer()
        self._queue_draw_all()

    def trigger_scroll(self, dx: int, dy: int) -> None:
        self.state.scroll_hints.append(ScrollHint(dx=dx, dy=dy, created_at=time.monotonic()))
        self._ensure_timer()
        self._queue_draw_all()

    def trigger_type_pulse(self) -> None:
        self.state.type_pulse_ts = time.monotonic()
        self._ensure_timer()
        self._queue_draw_all()

    def _queue_draw_all(self) -> None:
        for w in self.windows:
            if w.get_visible():
                w.queue_draw()

    def _tick(self) -> bool:
        now = time.monotonic()
        st = self.state
        needs_high_fps = False

        # 1. Border fade animation
        if st.alpha != st.fade_target_alpha:
            if st.fade_duration <= 0:
                st.alpha = st.fade_target_alpha
            else:
                t = (now - st.fade_start_ts) / st.fade_duration
                if t >= 1.0:
                    st.alpha = st.fade_target_alpha
                else:
                    eased = _ease_out_cubic(t)
                    st.alpha = st.fade_start_alpha + (st.fade_target_alpha - st.fade_start_alpha) * eased
                    needs_high_fps = True

        # 2. Cursor glide interpolation
        if st.glide_duration > 0.0:
            t = (now - st.glide_start_ts) / st.glide_duration
            if t >= 1.0:
                st.cursor_x = st.glide_target_x
                st.cursor_y = st.glide_target_y
                st.glide_duration = 0.0
                st.trail.append(TrailPoint(st.cursor_x, st.cursor_y, now))
                cb = st.glide_done_cb
                st.glide_done_cb = None
                if cb:
                    GLib.idle_add(lambda f=cb: (f(), False)[1])
            else:
                eased = _ease_in_out_cubic(t)
                st.cursor_x = st.glide_start_x + (st.glide_target_x - st.glide_start_x) * eased
                st.cursor_y = st.glide_start_y + (st.glide_target_y - st.glide_start_y) * eased
                st.trail.append(TrailPoint(st.cursor_x, st.cursor_y, now))
                needs_high_fps = True

        # 3. Prune expired trail, ripples, scroll hints
        st.trail = [p for p in st.trail if (now - p.created_at) <= 0.22][-18:]
        st.ripples = [r for r in st.ripples if (now - r.created_at - r.delay) <= r.duration]
        st.scroll_hints = [s for s in st.scroll_hints if (now - s.created_at) <= s.duration]

        if st.trail or st.ripples or st.scroll_hints or st.dragging or (now - st.press_ts) < 0.20 or (now - st.type_pulse_ts) < 0.36:
            needs_high_fps = True

        # 4. Stop timer and hide completely when faded out
        if not st.active and st.alpha <= 0.002 and not st.ripples:
            st.alpha = 0.0
            self._hide_windows()
            self._timer_id = None
            return False

        # Redraw smoothly at ~60fps whenever active or animating
        if needs_high_fps or st.active or st.alpha > 0.002:
            self._last_idle_draw = now
            self._queue_draw_all()
        return True
