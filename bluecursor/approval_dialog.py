"""The on-screen "may this AI use this app?" question."""

from __future__ import annotations

import threading
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import GLib, Gtk, GtkLayerShell

from .i18n import t


class ApprovalDialog:
    @staticmethod
    def build(agent_label: str, app: str, on_answer: Callable[[bool], None]) -> Gtk.Window:
        """Centred overlay window; mouse only, so keyboard focus stays where it was."""
        win = Gtk.Window()
        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_namespace(win, "bluecursor-approval")
        GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_border_width(22)
        box.add(Gtk.Label(label=t("dialog_question", agent=agent_label, app=app)))
        row = Gtk.Box(spacing=10)
        row.set_halign(Gtk.Align.CENTER)
        for text, allowed in ((t("allow"), True), (t("deny"), False)):
            button = Gtk.Button(label=text)
            button.connect("clicked", lambda _b, a=allowed: on_answer(a))
            row.add(button)
        box.add(row)
        win.add(box)
        return win

    def ask(self, agent_label: str, app: str, timeout_s: float = 60.0) -> bool:
        """Block the calling (non-GTK) thread until answered; no answer means no."""
        done = threading.Event()
        answer = [False]
        shown: list[Gtk.Window] = []

        def on_answer(allowed: bool) -> None:
            answer[0] = allowed
            done.set()

        def show() -> bool:
            if not done.is_set():
                shown.append(self.build(agent_label, app, on_answer))
                shown[0].show_all()
            return False

        def close() -> bool:
            for win in shown:
                win.destroy()
            return False

        GLib.idle_add(show)
        done.wait(timeout_s)
        done.set()
        GLib.idle_add(close)
        return answer[0]
