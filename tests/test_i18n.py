"""Turkish on Turkish systems, English everywhere else."""

import os
import sys
import unittest
from pathlib import Path
from string import Formatter
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon

from bluecursor import i18n


def env(**values):
    clean = {k: v for k, v in os.environ.items() if k not in ("BLUECURSOR_LANG", "LC_ALL", "LC_MESSAGES", "LANG")}
    return mock.patch.dict(os.environ, {**clean, **values}, clear=True)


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
