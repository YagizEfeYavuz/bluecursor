"""User-facing messages: Turkish on Turkish systems, English otherwise.

Set BLUECURSOR_LANG=tr|en to override the locale.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "lock_hint": "{label} has control · Esc: take it back",
        "lock_failed": "Could not lock input",
        "lock_paused": "You have control for now",
        "lock_asking": "Answer the permission question",
        "lock_free": "You have control",
        "watch_hint": "{label} is working · Esc: stop",
        "watch_hint_short": "Esc: stop",
        "voice_listening": "Listening… · Esc: cancel",
        "voice_listening_tap": "Listening… press the key again to finish · Esc: cancel",
        "voice_opening_mic": "Opening the microphone… · Esc: cancel",
        "voice_mic_waiting": "No sound from the microphone yet… · Esc: cancel",
        "voice_mic_silent": "No sound from the microphone: check it",
        "voice_transcribing": "Writing it down… · Esc: cancel",
        "voice_prefix": "Start BlueCursor. {text}",
        "voice_heard": "“{text}” · Esc: cancel",
        "voice_running": "{text} · Esc: stop",
        "voice_working": "Working…",
        "voice_opening": "Opening {app}…",
        "voice_typing": "Typing…",
        "voice_clicking": "Clicking…",
        "voice_looking": "Looking…",
        "voice_not_heard": "I did not catch that: speak once it says “Listening”",
        "voice_missing": "Voice commands need {what}",
        "voice_no_esc": "Esc cannot be heard, so nothing was started",
        "voice_no_sign": "could not show the sign, so nothing was recorded",
        "voice_failed": "The command could not be carried out",
        "voice_timeout": "Stopped: it took too long",
        "stale_daemon": "the running BlueCursor daemon is {running}, this is {version}: run `bluecursor daemon restart`",
        "watch_failed": "Esc cannot stop the AI (no input access)",
        "focus_moved": "focus moved to another window while typing; stopped",
        "interrupted": "the user took control back; do not continue without asking them",
        "approval_pending": "waiting for the user's approval",
        "no_focus": "could not tell which window has focus",
        "denied": "the user did not allow {app}",
        "window_changed": "the window changed while asking; look at the screen again",
        "desktop": "desktop",
        "unnamed_app": "unknown application",
        "dialog_question": "{agent} wants to use {app}",
        "allow": "Allow",
        "deny": "Deny",
        "cursor_busy": "The cursor is in use by {who}",
        "release_denied": "{who} holds the lock; it cannot be released without --force",
        "takeover": "AI CONTROL • 2ND CURSOR",
        "second_cursor": "{label} • 2ND CURSOR",
        "clicking": "AI • Clicking",
        "double_clicking": "AI • Double-clicking",
        "right_clicking": "AI • Right-click",
        "middle_clicking": "AI • Middle-click",
        "moving": "AI • Moving the cursor",
        "hovering": "AI • Hovering",
        "dragging": "AI • Dragging",
        "scrolling": "AI • Scrolling",
        "typing": "AI • Typing",
        "key": "AI • Key: {combo}",
    },
    "tr": {
        "lock_hint": "Kontrol {label}{suffix} · Esc: geri al",
        "lock_failed": "Girdi kilitlenemedi",
        "lock_paused": "Kontrol geçici olarak sende",
        "lock_asking": "İzin sorusunu yanıtla",
        "lock_free": "Kontrol sende",
        "watch_hint": "{label} çalışıyor · Esc: durdur",
        "watch_hint_short": "Esc: durdur",
        "voice_listening": "Dinliyorum… · Esc: iptal",
        "voice_listening_tap": "Dinliyorum… bitirmek için tuşa tekrar bas · Esc: iptal",
        "voice_opening_mic": "Mikrofon açılıyor… · Esc: iptal",
        "voice_mic_waiting": "Mikrofondan henüz ses gelmiyor… · Esc: iptal",
        "voice_mic_silent": "Mikrofondan ses gelmedi: mikrofonu kontrol et",
        "voice_transcribing": "Yazıya çeviriyorum… · Esc: iptal",
        "voice_prefix": "BlueCursor'u başlat. {text}",
        "voice_heard": "“{text}” · Esc: iptal",
        "voice_running": "{text} · Esc: durdur",
        "voice_working": "Çalışıyorum…",
        "voice_opening": "{app} açılıyor…",
        "voice_typing": "Yazıyorum…",
        "voice_clicking": "Tıklıyorum…",
        "voice_looking": "Bakıyorum…",
        "voice_not_heard": "Duyamadım: “Dinliyorum” yazınca konuş",
        "voice_missing": "Sesli komut için gerekli: {what}",
        "voice_no_esc": "Esc dinlenemiyor, o yüzden hiçbir şey başlatılmadı",
        "voice_no_sign": "Üstteki yazı gösterilemedi, kayıt yapılmadı",
        "voice_failed": "Komut yapılamadı",
        "voice_timeout": "Durduruldu: çok uzun sürdü",
        "stale_daemon": "çalışan BlueCursor daemon'ı {running}, bu sürüm {version}: `bluecursor daemon restart` çalıştır",
        "watch_failed": "Esc yapay zekayı durduramaz (girdi erişimi yok)",
        "focus_moved": "yazarken odak başka pencereye geçti, durduruldu",
        "interrupted": "kullanıcı kontrolü geri aldı, ona sormadan devam etme",
        "approval_pending": "kullanıcı onayı bekleniyor",
        "no_focus": "odaktaki pencere belirlenemedi",
        "denied": "kullanıcı {app} için izin vermedi",
        "window_changed": "onay beklerken pencere değişti, ekrana tekrar bak",
        "desktop": "masaüstü",
        "unnamed_app": "bilinmeyen uygulama",
        "dialog_question": "{agent}, {app} uygulamasını kullanmak istiyor",
        "allow": "İzin ver",
        "deny": "Reddet",
        "cursor_busy": "İmleç şu an {who} tarafından kullanılıyor",
        "release_denied": "Kilit {who} üzerinde; --force olmadan serbest bırakılamaz",
        "takeover": "AI KONTROL • 2. İMLEÇ",
        "second_cursor": "{label} • 2. İMLEÇ",
        "clicking": "AI • Tıklanıyor",
        "double_clicking": "AI • Çift Tıklanıyor",
        "right_clicking": "AI • Sağ Tık",
        "middle_clicking": "AI • Orta Tık",
        "moving": "AI • İmleç Hareket Ediyor",
        "hovering": "AI • Üzerine Geliniyor",
        "dragging": "AI • Sürükleniyor",
        "scrolling": "AI • Kaydırılıyor",
        "typing": "AI • Yazılıyor",
        "key": "AI • Tuş: {combo}",
    },
}


# Where systemd keeps the PC's language, for a process that was started without one.
LOCALE_FILES = (Path.home() / ".config" / "locale.conf", Path("/etc/locale.conf"))


def _system_locale() -> dict[str, str]:
    for path in LOCALE_FILES:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        pairs = (line.partition("=") for line in text.splitlines())
        values = {k.strip(): v.strip().strip("\"'") for k, _, v in pairs}
        if values.get("LANG") or values.get("LC_MESSAGES"):
            return values
    return {}


def _language_of(values: Mapping[str, str]) -> str | None:
    """"tr" or "en" as these locale variables ask for it, None when they name no language."""
    locale = next((values[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if values.get(k)), "")
    if locale.split(".")[0] in ("", "C", "POSIX"):
        return None
    # LANGUAGE is the display language; LANG may only be there for dates and numbers.
    for wanted in values.get("LANGUAGE", "").split(":"):
        if wanted[:2].lower() in STRINGS:
            return wanted[:2].lower()
    return "tr" if locale.lower().startswith("tr") else "en"


def language() -> str:
    forced = os.environ.get("BLUECURSOR_LANG", "").strip().lower()
    if forced:
        return "tr" if forced.startswith("tr") else "en"
    if os.environ.get("LC_ALL", "").split(".")[0] in ("C", "POSIX"):
        return "en"
    return _language_of(os.environ) or _language_of(_system_locale()) or "en"


def t(key: str, **fields: Any) -> str:
    return STRINGS[language()][key].format(**fields)
