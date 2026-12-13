# BlueCursor computer use kalitesi: uygulama planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Oturum boyunca fiziksel girdiyi kilitlemek (Esc ile geri alınır), toplu işlemi hatada durdurmak, tek koordinat düzlemi ve uygulama izni eklemek.

**Architecture:** Kilidi daemon'dan ayrı bir süreç (`bluecursor.grab`) evdev `EVIOCGRAB` ile tutar; daemon ona kalp atışı yollar. Koordinat çevirisi ve izin kuralları saf modüllerde durur, daemon sadece çağırır.

**Tech Stack:** Python 3, python-evdev, GTK 3 + GtkLayerShell, Hyprland IPC, `unittest`.

**Spec:** [docs/superpowers/specs/2026-12-13-bluecursor-computer-use-design.md](../specs/2026-12-13-bluecursor-computer-use-design.md)

## Global Constraints

- Dal: `feat/computer-use-quality`. Mevcut araç adları ve CLI davranışı korunur.
- Süreler: boşta 30 sn, kalp atışı 5 sn, aralıksız kilit 300 sn, Esc sonrası ret 30 sn.
- Esc hata metni aynen: `kullanıcı kontrolü geri aldı, ona sormadan devam etme`.
- Testler hiçbir gerçek aygıtı tutmaz, ekrana girdi göndermez.
- Test komutu: `python3 -B -m unittest discover -s tests` (başlangıç: 23 test, OK).
- Her commit sonuna: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- Gerçek kilit denemesi yalnızca kullanıcı "hazırım" dedikten sonra.

## Review Focus

1. Kilit istenirken tuş basılı (ör. kullanıcı Enter'a yeni bastı): tuş takılı kalmamalı. (Görev 1)
2. Uzun yazma ya da sürükleme sırasında Esc: kalan girdi gitmemeli, fare tuşu bırakılmalı. (Görev 3)
3. Kilit süreci açılamıyor: komut yine çalışmalı, `input_locked: false` dönmeli. (Görev 2, 3)
4. Kilit sürerken fare çıkarılıyor: kilit süreci çökmemeli. (Görev 1)
5. Açık oturum içinde `batch`: oturumu ve kilidi kapatmamalı. (Görev 4)

---

### Task 1: Kilit süreci

**Files:** Create `bluecursor/grab.py`, Test `tests/test_grab.py`

**Interfaces (Produces):**
- `is_lockable(caps: dict[int, list]) -> bool`: `EV_KEY` içinde `KEY_A` ve `KEY_ENTER` olan (klavye), `EV_REL`/`REL_X` olan (fare) ya da `EV_ABS` + `BTN_TOOL_FINGER` olan (touchpad) aygıtlar.
- `run_session(devices: list, cmd_fd: int, out: TextIO, *, max_s: float = 300.0, heartbeat_s: float = 5.0, key_wait_s: float = 3.0, clock=time.monotonic) -> str`: dönen neden `command | esc | heartbeat | max | eof | keys_held | error`.
- stdin satırları `ping`, `release`. stdout satırları `{"event": "locked", "devices": N}` ve `{"event": "released", "reason": R}`.
- `python3 -m bluecursor.grab [--max-s S]`

- [ ] **Step 1: Failing testleri yaz.** `FakeDevice(fd=os.pipe(), caps, held=[])` `capabilities/active_keys/grab/ungrab/read` sağlar.

```python
def test_selects_keyboard_mouse_touchpad_only(self):
    self.assertTrue(is_lockable(KEYBOARD)); self.assertTrue(is_lockable(MOUSE)); self.assertTrue(is_lockable(TOUCHPAD))
    for caps in (POWER_BUTTON, GAMEPAD, LID, CONSUMER_CONTROL):
        self.assertFalse(is_lockable(caps))

def test_esc_releases_all(self):
    kb.push(EV_KEY, KEY_ESC, 1)
    self.assertEqual(run_session([kb, mouse], cmd_r, out), "esc")
    self.assertFalse(kb.grabbed or mouse.grabbed)

def test_held_key_is_never_grabbed(self):
    kb.held = [KEY_ENTER]
    self.assertEqual(run_session([kb], cmd_r, out, key_wait_s=0.05), "keys_held")
    self.assertEqual(kb.grab_calls, 0)

def test_unplugged_device_does_not_crash(self):
    mouse.read_raises = OSError(19, "No such device")
    mouse.push_wakeup(); os.write(cmd_w, b"release\n")
    self.assertEqual(run_session([kb, mouse], cmd_r, out), "command")

def test_timeouts_and_eof(self):
    self.assertEqual(run_session([kb], cmd_r, out, heartbeat_s=0.05), "heartbeat")
    self.assertEqual(run_session([kb], cmd_r, out, max_s=0.05, heartbeat_s=9), "max")
    os.close(cmd_w); self.assertEqual(run_session([kb], cmd_r, out), "eof")
```

- [ ] **Step 2:** Testleri çalıştır. Beklenen: `ModuleNotFoundError: bluecursor.grab`.
- [ ] **Step 3: `grab.py` yaz.** `select` ile aygıt fd'leri + `cmd_fd` dinlenir; her çıkışta `finally` ile `ungrab`. `main()` `signal.alarm(int(max_s) + 5)` kurar (handler yok): döngü takılsa bile süreç ölür ve çekirdek kilidi bırakır.
- [ ] **Step 4:** Testler geçer.
- [ ] **Step 5:** Commit `Add input grab helper`.

### Task 2: Daemon tarafında kilit yöneticisi

**Files:** Create `bluecursor/input_lock.py`, Test `tests/test_input_lock.py`

**Interfaces:**
- Consumes: Görev 1 protokolü.
- Produces: `InputLock(spawn: Callable[[], Popen], on_released: Callable[[str], None], idle_s: float = 30.0, clock=time.monotonic)` ile `acquire(timeout_s=4.0) -> bool`, `release() -> None`, `tick() -> None`, `busy() -> ContextManager`, `held: bool`. `default_spawn()` `BLUECURSOR_LOCK_MAX_S` ortam değişkenini `--max-s` olarak geçirir.

- [ ] **Step 1: Failing testleri yaz** (sahte süreç: `stdin` yazılanları toplar, `stdout` kuyruktan okur).

```python
def test_tick_pings_and_idle_releases(self):
    self.assertTrue(lock.acquire()); lock.tick(); self.assertIn("ping\n", proc.written)
    now[0] += 31; lock.tick(); self.assertIn("release\n", proc.written); self.assertFalse(lock.held)

def test_busy_command_is_not_idle(self):
    lock.acquire()
    with lock.busy():
        now[0] += 31; lock.tick(); self.assertTrue(lock.held)

def test_esc_event_reaches_callback(self):
    lock.acquire(); proc.emit({"event": "released", "reason": "esc"})
    wait_until(lambda: seen == ["esc"]); self.assertFalse(lock.held)

def test_spawn_failure_returns_false(self):
    self.assertFalse(InputLock(spawn=raise_oserror, on_released=seen.append).acquire())
```

- [ ] **Step 2:** Başarısız olduğunu gör.
- [ ] **Step 3: Sınıfı yaz.** Süreç çıktısını ayrı bir thread okur. `on_released` yalnızca `esc`, `max`, `heartbeat` için çağrılır.
- [ ] **Step 4:** Testler geçer.
- [ ] **Step 5:** Commit `Add input lock controller`.

### Task 3: Kilidi daemon'a bağla, Esc ve ekran işareti

**Files:** Modify `bluecursor/daemon.py`, `bluecursor/overlay.py`; Create `tests/helpers.py`, `tests/test_daemon_lock.py`

**Interfaces:**
- Consumes: `InputLock` (Görev 2).
- Produces:
  - `LOCKING_CMDS = {start, move, hover, click, double_click, right_click, middle_click, drag, scroll, type, key, keydown, keyup, click_text, click_ui}`; yanıtları `input_locked: bool` taşır.
  - `INTERRUPT_BLOCK_SEC = 30.0`, `INTERRUPT_ERROR`, `BlueCursorDaemon._on_lock_released(reason: str)`. Esc sonrası 30 sn boyunca `stop` ve salt okunur komutlar dışındaki her komut reddedilir.
  - `OverlayManager.set_lock_hint(text: str)` + `OverlayState.lock_hint`: rozet kapalı olsa da üst ortada çizilir. Metin `Kontrol Claude'da · Esc: geri al` (ek: claude `'da`, codex `'te`, antigravity `'de`, diğer `'da`). Kilit alınamadıysa `Girdi kilitlenemedi`.
  - `tests/helpers.make_daemon() -> (daemon, fake_lock)`: overlay, köprü ve sürücü sahte, `_run_on_gtk` doğrudan çağırır.

- [ ] **Step 1: Failing testleri yaz.**

```python
def test_first_touch_locks_reads_do_not(self):
    d.handle_command({"cmd": "status"}); self.assertFalse(lock.held)
    self.assertTrue(d.handle_command({"cmd": "click", "x": 1, "y": 1})["input_locked"])
    d.handle_command({"cmd": "stop"}); self.assertFalse(lock.held)

def test_lock_failure_still_runs_command(self):
    lock.fail = True
    res = d.handle_command({"cmd": "key", "combo": "Return"})
    self.assertTrue(res["ok"]); self.assertFalse(res["input_locked"])

def test_esc_blocks_for_30s(self):
    d._on_lock_released("esc")
    for cmd in ("start", "click", "batch", "focus", "launch"):
        self.assertEqual(d.handle_command({"cmd": cmd})["error"], INTERRUPT_ERROR)
    self.assertTrue(d.handle_command({"cmd": "stop"})["ok"])
    now[0] += 31; self.assertTrue(d.handle_command({"cmd": "start"})["ok"])

def test_esc_stops_typing_and_drag(self):
    d.driver.type_text.side_effect = lambda *a, **k: d._on_lock_released("esc") or {"ok": True}
    d.handle_command({"cmd": "type", "text": "a" * 200})
    self.assertEqual(d.driver.type_text.call_count, 1)
    # aynı senaryo drag için: son çağrı d.driver.button("left", False)
```

- [ ] **Step 2:** Başarısız olduğunu gör.
- [ ] **Step 3: Bağla.** Kilit `_dispatch_unlocked` içinde alınır (batch adımları da geçsin), komut boyunca `busy()`. `stop`, `shutdown` bırakır. `run()` içinde `GLib.timeout_add(500, …)` `tick()` çağırır. `max` oturumu `stop` gibi kapatır. Yazma 32 karakterlik parçalarla gider; her parçadan ve sürükleme adımından önce kesinti bakılır.
- [ ] **Step 4:** Tüm testler geçer.
- [ ] **Step 5:** Commit `Lock physical input during sessions`.
- [ ] **Step 6: Elle deneme.** Kullanıcıya sor, "hazırım" deyince daemon'ı `BLUECURSOR_LOCK_MAX_S=10` ile yeniden başlat ve `bluecursor start` çalıştır. Kontrol: klavye/fare/touchpad ölü; Esc hemen açıyor; ikinci denemede 10 sn sonunda açılıyor; takılı tuş yok. Sonra daemon'ı değişkensiz yeniden başlat.

### Task 4: Toplu işlem

**Files:** Modify `bluecursor/daemon.py`, `bluecursor/mcp_server.py`; Test `tests/test_batch.py`

**Interfaces (Produces):** hata yanıtı `{"ok": False, "failed_step": int, "skipped": int, "error": str, "results": [...]}`. Görüntü üreten adımların sonucu `path` taşır ve MCP her biri için resim ekler.

- [ ] **Step 1: Failing testleri yaz.**

```python
def test_stops_at_first_failure(self):
    res = d.handle_command({"cmd": "batch", "steps": [{"cmd": "focus", "query": "yok"}, {"cmd": "type", "text": "x"}]})
    self.assertEqual((res["ok"], res["failed_step"], res["skipped"]), (False, 0, 1))
    d.driver.type_text.assert_not_called()

def test_inner_batch_keeps_open_session(self):
    d.handle_command({"cmd": "start"})
    d.handle_command({"cmd": "batch", "auto_session": True, "steps": [{"cmd": "key", "combo": "Return"}]})
    self.assertTrue(lock.held)

def test_mcp_returns_images_for_screenshot_steps(self):
    out = mcp_server._call_tool(fake_client, "bluecursor_batch", {"steps": [{"cmd": "screenshot"}, {"cmd": "screenshot"}]})
    self.assertEqual([c["type"] for c in out["content"]], ["text", "image", "image"])
```

Ayrıca: eksik metinli `click_text`, `wait_window` zaman aşımı, `launch` penceresi gelmemesi ve istisna atan adım da durdurur (`subTest`).

- [ ] **Step 2:** Başarısız olduğunu gör.
- [ ] **Step 3: Yaz.** Başarısızlık: `ok` yanlış, `found` yanlış, `window` anahtarı `None`, ya da istisna. `auto_session` yalnızca oturumu kendisi açtıysa kapatır. Yolsuz `screenshot` adımına `RUNTIME_DIR / f"batch-{i}.png"` verilir.
- [ ] **Step 4:** Testler geçer.
- [ ] **Step 5:** Commit `Stop batches at the first failure`.

### Task 5: Tek koordinat düzlemi ve zoom

**Files:** Create `bluecursor/coords.py`, `tests/test_coords.py`; Modify `daemon.py`, `mcp_server.py`, `~/.claude/skills/bluecursor/SKILL.md`

**Interfaces (Produces):**
- `ShotSpace(origin_x: float, origin_y: float, scale: float)` ile `to_desktop(x, y)`, `to_image(x, y)`; `localize(obj: Any, space: ShotSpace) -> Any` (`x,y`, `cx,cy`, `w,h`, `bbox` alanlarını iç içe çevirir).
- MCP her isteğe `space: "screenshot"` ve `client_id: os.getpid()` ekler; daemon `client_id` başına son görüntünün `ShotSpace`'ini tutar. CLI bunları yollamaz.
- Yeni araç `bluecursor_zoom {region: "x,y,w,h"}`; büyütme `max(1.0, min(4.0, 1280 / w))`.

- [ ] **Step 1: Failing testleri yaz.**

```python
def test_roundtrip(self):
    s = ShotSpace(100, 50, 0.5)
    self.assertEqual(s.to_desktop(10, 20), (120, 90)); self.assertEqual(s.to_image(120, 90), (10, 20))

def test_click_uses_last_screenshot(self):
    mcp({"cmd": "screenshot", "region": "100,50,200,100"}); mcp({"cmd": "click", "x": 10, "y": 20})
    self.assertEqual(d.driver.click.call_args.args[:2], (110, 70))

def test_outputs_share_the_same_space(self):
    # kırpılmış görüntüden sonra windows/find_text/context koordinatları görüntü pikseli döner,
    # aynı sayılarla click doğru masaüstü noktasına gider

def test_cli_window_relative_and_zoom_unaffected(self):
    # space yoksa masaüstü; `window` verilen click çevrilmez; zoom ShotSpace'i değiştirmez
```

- [ ] **Step 2:** Başarısız olduğunu gör.
- [ ] **Step 3: Yaz.** Düzlemi `screenshot` ve görüntülü `context` günceller. `click/move/drag/scroll` koordinatları ve `region` girdileri `to_desktop` ile, `windows/find_text/ui_tree/context` çıktıları `localize` ile çevrilir. Araç açıklamalarına yaz; skill'deki `region`/`scale` satırlarını sil, batch satırlarını Görev 4'e göre güncelle.
- [ ] **Step 4:** Testler geçer.
- [ ] **Step 5:** Commit `Use screenshot pixels as the coordinate space`.

### Task 6: Uygulama izni

**Files:** Create `bluecursor/permissions.py`, `bluecursor/approval_dialog.py`, `tests/test_permissions.py`; Modify `daemon.py`, `hyprland_bridge.py`, `client.py`, `mcp_server.py`

**Interfaces (Produces):**
- `app_at(windows: list[dict], x: float, y: float) -> str | None`, `active_app(windows) -> str | None`.
- `AppPermissions.check(app: str) -> bool | None`, `.record(app, allowed: bool)`, `.reset()`.
- `ApprovalDialog.ask(agent_label: str, app: str, timeout_s: float = 60.0) -> bool`: metin `{agent_label}, {app} uygulamasını kullanmak istiyor`, düğmeler `İzin ver` / `Reddet`; süre dolarsa ret.
- Hyprland `list_windows()` girdilerine `floating: bool`, `focus_rank: int` eklenir.

- [ ] **Step 1: Failing testleri yaz.**

```python
def test_app_at_prefers_floating_then_focus_rank(self):
    self.assertEqual(app_at([tiled_kate, floating_calc], 50, 50), "calc")
    self.assertIsNone(app_at([tiled_kate], 5000, 5000))

def test_asks_once_per_session_and_remembers_denial(self):
    dialog.answer = False
    for _ in range(2):
        self.assertEqual(d.handle_command({"cmd": "type", "text": "x"})["denied"], "kate")
    self.assertEqual(dialog.calls, 1)
    d.handle_command({"cmd": "stop"}); d.handle_command({"cmd": "type", "text": "x"}); self.assertEqual(dialog.calls, 2)

def test_dialog_releases_lock_and_refuses_ai_input(self):
    # ask() içindeyken: lock.held False; başka thread'den click -> ok False, beklemeden döner

def test_typing_without_focused_window_is_refused(self):
    d.kwin.list_windows.return_value = []
    self.assertFalse(d.handle_command({"cmd": "type", "text": "x"})["ok"])
```

- [ ] **Step 2:** Başarısız olduğunu gör.
- [ ] **Step 3: Yaz.** Tıklama/sürükleme/kaydırma hedef noktadaki pencereye (sürüklemede iki uca), yazma/tuş odaktaki pencereye bakar. Noktada pencere yoksa (panel, masaüstü) `masaüstü` adlı tek bir izin sorulur. Onay beklenirken gelen girdi komutları `_action_lock` alınmadan reddedilir. İstemci ve MCP zaman aşımı girdi komutlarında 90 sn, batch'te 180 sn; onaydan sonra lease yenilenir. `stop` ve Esc izinleri sıfırlar.
- [ ] **Step 4:** Tüm testler geçer.
- [ ] **Step 5:** Commit `Ask before using an app`.
- [ ] **Step 6: Elle deneme.** Daemon'ı yeniden başlat; bir uygulamada İzin ver ve Reddet yollarını kullanıcıyla dene.

## Specten sapan ya da specte olmayan kararlar

- Koordinat kuralı yalnızca MCP'de; CLI eskisi gibi masaüstü koordinatı kullanır.
- `find_text`, `windows`, `ui_tree`, `context` çıktıları da görüntü koordinatına çevrilir (yoksa iki düzlem karışır).
- Panel/masaüstü tıklaması `masaüstü` izniyle yapılır.
- Açık oturumdaki `batch` artık oturumu kapatmaz.
