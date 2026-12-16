# Sesli komut uygulama planı

Tasarım: `../specs/2026-12-16-bluecursor-sesli-komut-design.md`. Bu oturumda doğrudan uygulanır, test önce.

## Parçalar

| Dosya | İş |
|---|---|
| `bluecursor/voice.py` (yeni) | `Recorder` (pw-record), `Transcriber` (whisper-cli), `ClaudeAgent` (süreç, olaylardan durum), `Voice` (dinle → çevir → 2 sn onay → çalıştır) |
| `bluecursor/daemon.py` | `voice_start`, `voice_stop`; ayrı, yalnız dinleyen Esc yardımcısı; Esc sesli oturumu da keser |
| `bluecursor/overlay.py` | sesli durum yazısı, ajan simgesi, `marks()` alanı |
| `bluecursor/client.py` | `bluecursor voice start\|stop` |
| `bluecursor/i18n.py`, README'ler | metinler ve kurulum |

## Kararlar

- Sesli akış daemon içinde, kendi iş parçacığında; eylem kilidini ve imleç kirasını tutmaz. Ajan bu kilitleri her komutta olduğu gibi kendisi alır.
- Esc dinlenemiyorsa ajan başlatılmaz. Üstteki yazı gösterilemiyorsa kayıt başlamaz.
- İş sürerken tuşa yeniden basmak onu durdurup dinlemeye döner; 10 dakika içindeki komut aynı oturumu sürdürür.
- Yeni tuş basışı, önceki Esc'in 30 saniyelik engelini kaldırır (yeni bir kullanıcı talimatıdır).
- Komut `claude`'a standart girdiden verilir.

## Testler (`tests/test_voice.py`)

Sahte kayıt, çeviri ve ajanla: sıra ve onay süresi; iptal ve Esc; boş ses; eksik araç; ajan komut satırı (yalnız BlueCursor, ortam temizliği, `--resume`); olaylardan durum metni; daemon komutları; simge alanının karşılaştırma dışında kalması.

## Sonra, kullanıcı hazır olunca

`whisper-cpp` kurulumu, model ölçümü ve indirme onayı, gerçek mikrofon ve tuş denemesi.
