# BlueCursor

KDE Plasma 6 Wayland üzerinde AI (Antigravity) için özel **2. mavi imleç** ve **aktif ekran kenarı mavi çerçeve** tabanlı masaüstü kontrol sistemi.

## Özellikler

- **Özel 2. Mavi İmleç (`AI` Rozetli):** Sadece AI işlemlerinde görünür; hedefe akıcı `ease-in-out` animasyon ve cam mavisi izle kayar. Kullanıcının kendi fiziksel imleci bağımsız kalır (tıklama/kaydırma işlemlerinden sonra kullanıcının gerçek imleci otomatik olarak eski yerine döner).
- **Ekran Etrafında Mavi Çerçeve:** AI bilgisayar kontrolünü başlattığında (`bluecursor start`) ekranın 4 kenarını saran parlak, nefes alan mavi ışık çerçevesi belirir; işlem bittiğinde (`bluecursor stop`) yumuşak şekilde kaybolur ve tamamen gizlenir (`%0` CPU).
- **Tıklama Geçirgen (Click-Through) Wayland Overlay:** `GtkLayerShell` `OVERLAY` katmanı sayesinde tüm pencerelerin ve panellerin üzerinde görünür, hiçbir tıklamayı veya klavye odağını engellemez.
- **Gerçek Wayland Giriş Enjeksiyonu:** KWin `org.kde.KWin.EIS.RemoteDesktop` (`libei`) + canlı `xkbcommon` klavye haritası ile Türkçe Q (`ğ, ü, ş, ı, İ, ö, ç`) dahil tüm karakterleri, kısayolları, tıklama, sürükleme ve kaydırmayı destekler.

## Kurulum & Derleme

```bash
make
```

## Kullanım

```bash
bluecursor start                    # Mavi çerçeve ve 2. imleci aç
bluecursor screenshot /tmp/scr.png  # Ekran görüntüsü al
bluecursor move 680 380             # 2. mavi imleci (680, 380) noktasına kaydır
bluecursor click 680 380            # Kaydır, mavi halka animasyonu ile tıkla
bluecursor right-click 680 380      # Sağ tık
bluecursor double-click 680 380     # Çift tık
bluecursor drag 200 200 500 400     # Sürükle-bırak
bluecursor scroll 680 380 --down 3  # Aşağı kaydır
bluecursor type "Merhaba dünya!"    # Türkçe destekli yazı yaz
bluecursor key "ctrl+l"             # Klavye kısayolu gönder
bluecursor stop                     # İş bitince mavi çerçeveyi ve 2. imleci kapat
```

## MCP Sunucusu

`bluecursor-mcp` stdio üzerinden MCP (`initialize`, `tools/list`, `tools/call`) protokolü sunar.
