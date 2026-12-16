"""User-facing messages: Turkish on Turkish systems, English otherwise.

Set BLUECURSOR_LANG=tr|en to override the locale.
"""

from __future__ import annotations

import os
from typing import Any

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "lock_hint": "{label} has control · Esc: take it back",
        "lock_failed": "Could not lock input",
        "lock_paused": "You have control for now",
        "lock_asking": "Answer the permission question",
        "lock_free": "You have control",
        "watch_hint": "{label} is working · Esc: stop",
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


def language() -> str:
    forced = os.environ.get("BLUECURSOR_LANG", "").strip().lower()
    locale = forced or next(
        (os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), ""
    )
    return "tr" if locale.lower().startswith("tr") else "en"


def t(key: str, **fields: Any) -> str:
    return STRINGS[language()][key].format(**fields)
