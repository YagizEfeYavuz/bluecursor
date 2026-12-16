# BlueCursor canlı görüş: uygulama planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** İşlem cevabı ekranda ne değiştiğini söylesin; ajan doğrulamak için ayrı ekran görüntüsü istemesin.

**Architecture:** `bluecursor/watch.py` saf kare karşılaştırma ve durulma kodudur. Daemon işlemden önce ve sonra katmanı gizleyip birer kare alır, arada görünür karelerle durulmayı bekler. MCP sunucusu `observed` sözlüğünü ve değişen bölgenin görüntüsünü döndürür.

**Tech Stack:** Python 3, Pillow, `unittest`.

**Spec:** [2026-12-16-bluecursor-canli-gorus-design.md](../specs/2026-12-16-bluecursor-canli-gorus-design.md)

## Global Constraints

- Dal: `feat/live-view`. Commit, kullanıcı isteyene kadar atılmaz.
- Mevcut araç adları ve CLI davranışı korunur; gözlem yalnız `observe` istendiğinde çalışır (MCP varsayılanı `auto`, daemon varsayılanı `off`).
- Her x/y son alınan ekran görüntüsünün pikselidir.
- `grab.py`, `input_lock.py` değişmez. Esc her bekleme turunda yoklanır.
- Test komutu: `python3 -B -m unittest discover -s tests` (başlangıç: 121 test, OK). Testler gerçek girdi göndermez.

## Review Focus

1. Uygulama tepki vermeden önce "değişmedi" denmesi: en az 0,5 sn beklenir. (Task 1)
2. Sürekli hareket eden ekran: 3 sn sonra `settled: false`, komut takılmaz. (Task 1)
3. Bekleme sırasında Esc: cevap `interrupted: true`, kalan batch adımı gitmez. (Task 2, 4)
4. Yakalama hata verirse yapılmış işlem başarısız sayılmaz. (Task 2)
5. Yazım hatalı `expect`: işlem gönderilmeden adım başarısız olur. (Task 4)

---

### Task 1: `watch.py`

**Files:** Create `bluecursor/watch.py`, Test `tests/test_watch.py`

**Interfaces (Produces):**
- `compare(before: Image, after: Image) -> dict | None`: `{"bbox": [x, y, w, h], "percent": float}`; fark `MIN_CHANGED_PX = 48` pikselden azsa `None`. Kanal eşiği `PIXEL_THRESHOLD = 24`. Boyut farklıysa tüm kare.
- `wait_until_still(capture, *, clock, sleep, interrupted, react_s=0.5, quiet_s=0.15, timeout_s=3.0, interval_s=0.08) -> bool | None`: duruldu `True`, süre doldu `False`, kesildi `None`. Kenarlardaki `EDGE_BAND_PX = 24` şerit yok sayılır (çerçeve nabız atar).

- [x] Testler: `test_identical_frames`, `test_a_caret_sized_blink_is_ignored`, `test_bbox_and_percent`, `test_size_change`, `test_waits_for_a_late_reaction`, `test_still_screen_returns_after_react_time`, `test_never_still_times_out`, `test_pulsing_edge_is_ignored`, `test_interrupted`
- [x] Kırmızı → uygula → yeşil

### Task 2: daemon ve MCP `observed`

**Files:** Modify `bluecursor/daemon.py`, `bluecursor/mcp_server.py`; Test `tests/test_observe.py`

**Interfaces (Produces):**
- İstek alanı `observe: "auto" | "text" | "off"`; `click*`, `drag`, `scroll`, `type`, `key`, `batch` için.
- Cevap `observed: {"changed", "settled", "waited_ms", "bbox"?, "percent"?, "window"?}`; `bbox` çağıranın koordinatında. Hata olursa `observed: {"error": str}`, `ok` değişmez.
- `batch` için tek, toplam gözlem (ilk adımdan sona), üst düzeyde; ara adımlar gözlem yapmaz.
- `BlueCursorDaemon._grab_clean() -> Image`: katman açıksa gizle, 45 ms, yakala, geri göster.

- [x] Testler: `test_reports_the_changed_box_in_screenshot_pixels`, `test_off_by_default_takes_no_frames`, `test_overlay_is_hidden_only_while_capturing`, `test_capture_failure_keeps_the_action_ok`, `test_esc_while_waiting`, `test_batch_observes_once`, `test_refused_action_is_not_observed`, `test_mcp_asks_for_auto`
- [x] Kırmızı → uygula → yeşil

### Task 3: değişen bölgenin görüntüsü

**Files:** Modify `bluecursor/watch.py`, `bluecursor/daemon.py`, `bluecursor/mcp_server.py`; Test `tests/test_observe.py`, `tests/test_watch.py`

**Interfaces (Produces):**
- `view_box(bbox, screen: tuple[int, int]) -> tuple[int, int, int, int]`: en az 240×160, ekran içinde.
- `observe == "auto"` ve `changed` ise `observed.view` PNG yolu; cetvel etiketleri çağıranın koordinatıdır. Anahtar `view` (batch'in `image` toplaması bozulmasın).

- [x] Testler: `test_view_box_is_padded_and_clamped`, `test_view_is_labelled_in_caller_space`, `test_text_mode_writes_no_view`, `test_mcp_attaches_the_view`
- [x] Kırmızı → uygula → yeşil

### Task 4: `batch` için `expect`

**Files:** Modify `bluecursor/daemon.py`; Test `tests/test_expect.py`

**Interfaces (Produces):** adımda `expect: {"change": true} | {"window": str} | {"text": str, "region"?: "x,y,w,h"}`, isteğe bağlı `timeout_ms` (varsayılan 3000, tavan 10000). `cmd` olmadan yalnız `expect` de geçerli. `text`, `region` yoksa değişen bölgede aranır. Tutmazsa adım `ok: false`, `error: "expectation not met: ..."`.

- [x] Testler: `test_change_met_and_missed`, `test_window`, `test_text_only_in_the_changed_part`, `test_text_in_a_region_in_screenshot_pixels`, `test_unknown_key_fails_before_input`, `test_esc_stops_the_wait`, `test_timeout_is_capped`
- [x] Kırmızı → uygula → yeşil

### Task 5: skill, araç açıklamaları, README

**Files:** Modify `skills/bluecursor/SKILL.md`, `bluecursor/mcp_server.py`, `README.md`, `README.tr.md`

- [x] Skill döngüsü `observed` üzerine kurulur; `bluecursor_context` MCP varsayılanı `ocr: false`.
- [x] Tüm testler yeşil.

## Elle deneme (kullanıcı "hazırım" deyince)

Daemon yeniden başlatılır; boş yere tıklama `changed: false`, gerçek düğme `changed: true`; kate örneğinde model turu ve süre ölçülür; yanıp sönme gözle kontrol edilir.
