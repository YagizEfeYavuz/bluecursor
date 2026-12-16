"""Turkish on Turkish systems, English everywhere else."""

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from string import Formatter
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon

from bluecursor import atlas, i18n


LOCALE_VARS = ("BLUECURSOR_LANG", "LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE")


@contextlib.contextmanager
def env(system="", **values):
    """A process environment and a system locale.conf, neither taken from this PC."""
    clean = {k: v for k, v in os.environ.items() if k not in LOCALE_VARS}
    with tempfile.TemporaryDirectory() as td:
        conf = Path(td) / "locale.conf"
        conf.write_text(system, encoding="utf-8")
        with mock.patch.dict(os.environ, {**clean, **values}, clear=True), \
                mock.patch.object(i18n, "LOCALE_FILES", (Path(td) / "missing", conf)):
            yield


class TestLanguage(unittest.TestCase):
    def test_follows_the_locale_and_can_be_forced(self):
        for values, expected in (
            ({"LANG": "tr_TR.UTF-8"}, "tr"),
            ({"LANG": "de_DE.UTF-8"}, "en"),
            ({"LANG": "tr_TR.UTF-8", "LC_ALL": "en_US.UTF-8"}, "en"),
            ({"LANG": "en_US.UTF-8", "BLUECURSOR_LANG": "tr"}, "tr"),
            ({}, "en"),
        ):
            with env(**values):
                self.assertEqual(i18n.language(), expected, values)

    def test_a_process_without_a_locale_follows_the_system(self):
        system = 'LANG="tr_TR.UTF-8"\n'
        for values, expected in (
            ({}, "tr"),
            ({"LANG": "C.UTF-8"}, "tr"),
            ({"LANG": "POSIX"}, "tr"),
            ({"LANG": "en_US.UTF-8"}, "en"),
            ({"LC_ALL": "C"}, "en"),  # a script asking for plain output
            ({"BLUECURSOR_LANG": "en"}, "en"),
        ):
            with env(system, **values):
                self.assertEqual(i18n.language(), expected, values)

    def test_display_language_wins_over_the_format_locale(self):
        for values, expected in (
            ({"LANG": "tr_TR.UTF-8", "LANGUAGE": "en_US:tr"}, "en"),
            ({"LANG": "en_US.UTF-8", "LANGUAGE": "tr_TR"}, "tr"),
            ({"LANG": "tr_TR.UTF-8", "LANGUAGE": "de_DE:en"}, "en"),
            ({"LANG": "tr_TR.UTF-8", "LANGUAGE": "de_DE"}, "tr"),
        ):
            with env(**values):
                self.assertEqual(i18n.language(), expected, values)
        with env("LANG=tr_TR.UTF-8\nLANGUAGE=en\n"):
            self.assertEqual(i18n.language(), "en")

    def test_saved_hints_follow_the_language(self):
        with tempfile.TemporaryDirectory() as td, mock.patch("bluecursor.atlas.parse_hyprland_binds", return_value=[]), \
                mock.patch("bluecursor.atlas.parse_kde_global_shortcuts", return_value=[]), \
                mock.patch("bluecursor.atlas.parse_hyprland_layers", return_value=[]), \
                mock.patch("bluecursor.atlas.scan_plasma_config", return_value={}), \
                mock.patch("bluecursor.atlas.scan_desktop_apps", return_value=[]):
            dest = Path(td) / "pc_atlas.json"
            for code, word in (("tr", "Yeni sekme aç"), ("en", "Open a new tab"), ("tr", "Yeni sekme aç")):
                with env(BLUECURSOR_LANG=code):
                    loaded = atlas.load_or_build_atlas(dest)  # saved by the first round
                    texts = [e.get("description") or e.get("label") for e in loaded["shortcuts"] + loaded["ui_landmarks"]]
                    self.assertIn(word, texts, code)
                    if code == "en":
                        turkish = [x for x in texts if any(c in x for c in "çğıöşüÇĞİÖŞÜ")]
                        self.assertEqual(turkish, [])

    def test_text_read_off_the_screen_is_not_translated(self):
        saved = {"shortcuts": [], "apps": [], "ui_landmarks": [
            {"kind": "ui", "app": "firefox", "target": "ocr_geri", "label": "Geri", "source": "ocr"},
        ]}
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "pc_atlas.json"
            atlas.save_atlas(saved, dest)
            with env(BLUECURSOR_LANG="en"):
                self.assertEqual(atlas.load_or_build_atlas(dest)["ui_landmarks"][0]["label"], "Geri")

    def test_both_languages_have_the_same_messages_and_fields(self):
        self.assertEqual(set(i18n.STRINGS["en"]), set(i18n.STRINGS["tr"]))

        def fields(s):
            return {f for _, f, _, _ in Formatter().parse(s) if f} - {"suffix"}

        for key, english in i18n.STRINGS["en"].items():
            self.assertEqual(fields(english), fields(i18n.STRINGS["tr"][key]), key)

    def test_english_user_sees_english(self):
        with env(BLUECURSOR_LANG="en"):
            d, _ = make_daemon()
            d.handle_command({"cmd": "start", "profile": "claude"})
            d.overlay.set_lock_hint.assert_called_with("Claude has control · Esc: take it back")
            d._dialog.answer = False
            res = d.handle_command({"cmd": "type", "text": "x", "profile": "claude"})
            self.assertEqual(res["error"], "the user did not allow kate")
            d._on_lock_released("esc")
            res = d.handle_command({"cmd": "start"})
            self.assertEqual(res["error"], "the user took control back; do not continue without asking them")


if __name__ == "__main__":
    unittest.main()
