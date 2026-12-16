# BlueCursor canlı görüş: her adımda ekran görüntüsü yerine değişimi izlemek (tasarım ve yol planı)

Durum: onaylandı ve uygulandı (`../plans/2026-12-16-bluecursor-canli-gorus.md`). Gerçek girdiyle deneme ve Faz 0 ölçümü bekliyor.

## Sonradan değişen kararlar (16 Aralık, kullanıcı kararı)

- Klavye ve fare artık varsayılan olarak kilitlenmez (`BLUECURSOR_LOCK=1` ile açılır); yardımcı süreç yalnız Esc'i dinler. Uzun yazıda odak başka pencereye geçerse yazma durur.
- Uygulama başına izin sorusu varsayılan olarak kapalıdır (`BLUECURSOR_ASK=1` ile açılır).
- Ajanın kendi penceresi, odakta değilse, karşılaştırmadan çıkarılır (süreç soyundan tanınır).

Canlı deneme (kilitsiz, Hyprland): işlem cevabı yaklaşık 1 sn; 3 adımda 6 yerine 3 araç çağrısı, görüntü tokeni tahmini 4196 yerine 194 (yalnız küçük değişimli adımlar). Aracın kendi süresi ise 0,3 sn'den 3,2 sn'ye çıktı; kazanç model turundan beklenir, ölçülmedi. Ekranın üstünde kendi kendine oynayan bir bileşen döşemeli düzende boş tıklamayı `changed: true` gösterdi.

## Amaç

Ajan bir işlem yaptığında ne olduğunu ayrıca ekran görüntüsü istemeden öğrensin. Hedef daha az model turu, daha az görüntü, daha kısa bekleme.

## Skydive araştırması (14 Aralık 2026 duyurusu)

OpenAI'ın duyurusuna göre:

- Eski döngü "görüntü iste, gönder, yeniden iste" idi. Skydive tüm masaüstünün canlı video akışını modele gönderir; model işlem sürerken de ekranı görür.
- Ses ve görüntü aynı modele akar; kullanıcı konuşarak araya girebilir, Esc'e iki kez basarak çıkar.
- Göndermek ya da kalıcı silmek gibi işlemlerden önce onay için birkaç saniye bekler.
- OpenAI'ın ölçümü: OSWorld 2.1'de görev başına yaklaşık 2 dakika (önceki yöntem 11 dakika), benzer doğruluk. Bağımsız ölçüm yok.
- Yalnızca macOS, Pro ve Business Premium.

Okunan dört sayfada kare hızı, çözünürlük, kare farkı alma, işlem gruplama ve API açıklanmıyor. Sistem kartı eki ile Yardım Merkezi yazısı okunmadı.

Kaynaklar: [OpenAI duyurusu](https://openai.com/index/meet-skydive/), [VentureBeat](https://venturebeat.com/orchestration/openai-unveils-skydive-a-persistent-audio-visual-agent-that-controls-your-entire-computer-by-voice-in-near-realtime), [DataCamp](https://www.datacamp.com/blog/openai-skydive), [MacStories](https://www.macstories.net/stories/openais-skydive-redefines-computer-use-again/).

## Birebir kopyalanamayan kısım

BlueCursor bir MCP sunucusu. Model (Claude, Codex) sırayla araç çağırır ve sonucu bir kez alır; sunucu modele video akıtamaz. Alınabilecek fikir şu: **görme, işlemin sonucuyla birlikte gelsin.** Ekranı yerelde BlueCursor izler, modele yalnızca değişeni söyler.

## Bugünkü durum (Hyprland, 1366×768, bu makinede ölçüldü)

| İş | Süre |
|---|---|
| Tam ekran yakalama | 55 ms |
| İki karenin farkı | 9 ms |
| PNG'ye çevirme | 57 ms |
| 600×200 alanda OCR | 0,7 sn |
| Tam ekranda OCR | 3,5 sn |

- Skill her işe `bluecursor_context` ile başlatıyor, sonra her adımda `screenshot` ya da `context` ile doğrulatıyor. `context` varsayılan olarak OCR çalıştırır.
- Tam bir görüntü modele kabaca 1400 token (tahmin).
- Kare farkı ucuz, OCR pahalı. İşlem yolunda OCR olmamalı.

## Hedefler

1. Her işlem cevabı ekranda ne olduğunu söyler; doğrulama için ayrı çağrı gerekmez.
2. Sabit beklemeler yerine ekran durulana kadar beklenir.
3. Birden çok adım, her adımın beklentisi denetlenerek tek çağrıda yapılır.
4. Koordinat kuralı bozulmaz: her x/y son alınan ekran görüntüsünün pikselidir.

## Hedef olmayanlar

Sesle kontrol, ekrana çizim, modele sürekli video, macOS/Windows, çoklu monitör, gönderme/silme için ekranda onay penceresi (skill'deki "önce sor" kuralı kalır).

## Anti-hedefler

- Ajanın "oldu" sanıp olmayan bir adımın üstüne devam etmesi.
- Esc'in bekleme sırasında gecikmesi.
- Her tıklamada görüntü eklenip token maliyetinin artması.

## Yaklaşımlar

| Yol | Artı | Eksi |
|---|---|---|
| A. Yalnızca skill metni: `batch` kullan, az görüntü al | Çok küçük iş | Görme biçimi değişmez, ajan körleşir |
| **B. İşlem cevabı gözlem taşır + durulma bekleme + beklentili batch (önerilen)** | Asıl kazanç burada; her MCP ajanında çalışır | Yeni modül ve daemon değişikliği |
| C. Arka planda sürekli izleyen döngü | Skydive'a en yakın; çağrılar arasındaki geçici bildirimleri de yakalar | B'nin fark koduna muhtaç, sürekli CPU |

Öneri: B, ardından gerek görülürse C. A'nın metin değişiklikleri B'nin sonunda zaten yapılır.

## B'nin davranışı

Tıklama, yazma, tuş, kaydırma ve sürükleme cevabına eklenir:

```json
"observed": {"changed": true, "bbox": [412, 220, 540, 310], "percent": 16.0,
             "settled": true, "waited_ms": 340}
```

- `bbox` son ekran görüntüsünün pikselidir; doğrudan `bluecursor_zoom`'a verilebilir.
- İlk sürüm yalnızca bu metni döndürür. Görüntü sonra eklenir: değişim anlamlıysa yalnızca o bölge gelir; cetvel etiketleri yine son görüntünün koordinatlarını gösterir. Koordinat düzlemi değişmez (`zoom` gibi).
- Değişim son görüntünün dışında da olsa koordinatlar geçerlidir; ayrıca yeni görüntü gerekmez.
- `observe`: `auto` (varsayılan), `text` (görüntü yok), `off`.

Bekleme tek işlem çağrısının içinde kalır ve Esc'i her turda yoklar; `interrupted: true` her zaman `observed`'dan önce gelir.

`batch` içinde ara adımlar gözlem yapmaz; yalnızca son ve başarısız adım `observed` döndürür, böylece batch bugünkünden ağırlaşmaz. Adımlar `expect` alır: `{"change": true}`, `{"window": "kate"}` ya da `{"text": "Kaydet"}`. Beklenti `timeout_ms` içinde (en çok 10 sn) gerçekleşmezse batch durur ve son durumu döndürür. Metin beklentisinde OCR yalnızca değişen bölgede çalışır.

`context` için `ocr` varsayılanı `false` olur (benim kararım; itiraz edebilirsin).

## Fazlar

| Faz | İş | Bitti sayılma ölçütü |
|---|---|---|
| 0 | Temel ölçüm: kate örneğinde model turu, süre, görüntü sayısı. KDE oturumu açılabilirse yakalama süresi | Sayılar bu belgeye yazıldı |
| 1 | `bluecursor/watch.py`: fark ve durulma (saf kod) ve testleri | Sahte karelerle ve sahte saatle testler geçiyor; Esc beklemeyi kesiyor |
| 2a | Daemon ve MCP: metin olarak `observed`, `observe` | Gerçek katmanda boş yere tıklama `changed: false`, gerçek düğme `changed: true`; yanıp sönme süresi ölçüldü |
| 2b | Kırpılmış bölge görüntüsü | `test_coords`, `test_frame` genişledi; koordinat düzlemi korunuyor |
| 3 | `batch` için `expect` | Beklenti tutmayınca duruyor, Esc beklemeyi kesiyor |
| 4 | Skill döngüsü, araç açıklamaları, README | Faz 0 örneği yeniden ölçüldü ve karşılaştırıldı |
| 5 | (İsteğe bağlı, ayrı onay) C: arka plan izleyici | — |

Faz 2a, 2b ve 3 sonunda gerçek masaüstünde deneme yapılır; kilit devreye gireceği için önce haber verilir.

## Riskler

- **Kendi katmanımız fark üretir.** Çerçeve nabız atıyor; tıklama halkası tam tıklanan noktada çiziliyor, yani maskelemek gerçek tepkiyi de gizler. Bu yüzden karşılaştırılan iki kare (önce ve sonra) katman gizliyken alınır (`screenshot clean: true` gibi, 45 ms); aradaki durulma beklemesi katman görünürken, kenar şeridi yok sayılarak yapılır. Bedeli: her işlemde iki kısa yanıp sönme. Gerçek ekranda denendi (16 Aralık): gizliyken alınan kare çerçeve, halka ve imleç bölgesinde katmansız kareyle aynı; çerçeve ve halka hareket ederken durulma 1,3 sn'de algılandı.
- **Durulmayan ekran** (video, saat, yanıp sönen metin imleci): küçük farklar yok sayılır, üst süre dolunca `settled: false` döner.
- **Daha uzun batch, daha az gözetim:** gönderme, silme ve satın alma adımı batch'in ortasına konmaz.
- **Kilit süreleri** (30 sn boşta, 300 sn tavan) korunur; `grab.py` ve `input_lock.py` değişmez.
- KDE'de hız bilinmiyor; söz verilmiyor.
- **Ortam gürültüsü (ölçüldü, 16 Aralık):** Claude uygulaması ekrandayken, girdi yokken 1,5 sn arayla alınan 20 karenin 7'sinde 48 pikselden büyük fark çıktı. Bu yüzden `changed: true` yalnız "bir şey değişti" demektir; `expect` içinde `text` ya da `window` tercih edilir.
- **Eşik:** önce/sonra karşılaştırması tek harfi de görür (ince metin imleci sayılmaz); 48 piksellik eşik yalnız durulma beklemesinde kullanılır. Yanıp sönen blok imleç (terminal) yanlışlıkla değişim sayılabilir.
