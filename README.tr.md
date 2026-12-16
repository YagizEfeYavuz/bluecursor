# BlueCursor

[English](README.md)

Linux Wayland'da yapay zekâ ajanları için bilgisayar kontrolü. Ajan (Claude, Codex, Antigravity...) ekranını görür ve **neon bir çerçeve** içinde **ikinci, görünür bir imleçle** çalışır; bu sırada klavyen ve faren sende kalır. İstediğin an **Esc** ile durdurursun.

## Özellikler

- **Esc durdurur.** Klavyen ve faren sende kalır; Esc ajanın yaptığı işi keser ve 30 saniye boyunca reddeder.
- **İsteğe bağlı girdi kilidi.** `BLUECURSOR_LOCK=1` ile ajan çalışırken klavye, fare ve touchpad tutulur. Esc bırakır; 30 saniye boşta kalmak, 5 dakikalık üst sınır veya kilit sürecinin kapanması da bırakır.
- **İsteğe bağlı uygulama izni.** `BLUECURSOR_ASK=1` ile ajan bir uygulamaya ilk kez dokunacağında ekranda sana sorulur.
- **İsabetli hedefler.** Erişilebilirlik öğeleri, OCR metni veya ekran görüntüsü koordinatı; ayrıca yakınlaştırma ve toplu adımlar.
- **İşlem sonucunu söyler.** Tıklama ya da yazma, ekran durulana kadar bekler ve neyin değiştiğini yalnız o bölgenin görüntüsüyle bildirir; toplu adımlar ne beklediğini yazabilir, olmazsa durur.
- **Her şey görünür.** Ajana göre renklenen ayrı imleç ve çerçeve. Ajan `bluecursor_stop` çağırana, Esc'e basılana ya da iki dakika komut gelmeyene kadar ekranda kalır.
- **MCP sunucusu ve komut satırı.**
- **Türkçe ve İngilizce** mesajlar, sistem diline göre (`BLUECURSOR_LANG=tr|en`).

Hyprland üzerinde geliştirildi ve denendi (tek ekran, ölçekleme yok). KDE Plasma 6 kodda destekleniyor ama girdi kilidi eklendikten sonra yeniden denenmedi.

## Kurulum

Bağımlılıklar ve adımlar [İngilizce README](README.md#install) içinde. Kısaca:

```bash
npm install -g bluecursor
bluecursor-setup            # iki girdi yardımcısını derler
claude mcp add -s user bluecursor -- "$(command -v bluecursor-mcp)" --profile claude
mkdir -p ~/.claude/skills && cp -r "$(npm root -g)/bluecursor/skills/bluecursor" ~/.claude/skills/
```

Güncelledikten sonra arka plan daemon'ını ve ajan oturumunu yeniden başlat: `bluecursor daemon restart`.

Windows ve macOS henüz desteklenmiyor.

Esc'in duyulması için kullanıcının `input` grubunda olması gerekir (`sudo usermod -aG input "$USER"`). Bu grup, çalıştırdığın **her** programa tuş vuruşlarını okuma izni verir. Grup yoksa Esc ajanı durduramaz.

1.1.0'dan beri ajan sormadan her uygulamada tıklayıp yazabilir ve girdin kilitlenmez. Geri açmak için:

```bash
BLUECURSOR_LOCK=1 BLUECURSOR_ASK=1 bluecursor daemon restart
```

## Sesli komut

Bir tuşu basılı tut, ekranda "Dinliyorum" yazınca ne yapılacağını söyle, bırak (ya da tuşa bir kez basıp konuş, bitince tekrar bas). Sesi `agy` yazıya çevirir, metin ekranın üstünde iki saniye görünür (Esc iptal eder), sonra arka planda bir [Claude Code](https://claude.com/claude-code) ya da Antigravity CLI oturumuna "BlueCursor'u başlat" denip komut verilir. Şimdilik yalnız Hyprland.

Gerekenler: oturum açılmış `agy` ve `pw-record`; işi Claude yapacaksa ayrıca `claude`. Model indirilmez. **Ses kaydın, işi hangi ajan yaparsa yapsın, yazıya çevrilmek için `agy` üzerinden Google'a gider**; bilgisayardaki dosya sonra silinir. Denemede yazıya çevirme yaklaşık 10 saniye sürdü.

Komut varsayılan olarak Claude'a gider. `bluecursor voice start --agent agy` (ya da `BLUECURSOR_VOICE_AGENT=agy`) Antigravity'ye yollar; iki ayrı tuşla iki ajana ulaşabilirsin.

Tuşu kendin bağlarsın; Lua ayarında örneğin:

```lua
hl.bind("SUPER + Y", hl.dsp.exec_cmd("bluecursor voice start"))
hl.bind("SUPER + Y", hl.dsp.exec_cmd("bluecursor voice stop"), { release = true })
```

`hyprland.conf` kullanıyorsan:

```
bind  = SUPER, Y, exec, bluecursor voice start
bindr = SUPER, Y, exec, bluecursor voice stop
```

Bu yolla başlayan Claude'un yalnız BlueCursor araçları vardır; kabuk ve dosya araçları yoktur. `agy` kendi korumalı alanında çalışır, oradan dışarı yalnız `bluecursor` komutuna, yalnız o çalıştırma için izin verilir. İki sınır da fare ve klavyeyle yaptıklarını kapsamaz: terminal açıp yazabilirler ve sormazlar. Son komuttan sonraki 10 dakika içindeki komut aynı konuşmayı sürdürür.

## Lisans

[MIT](LICENSE). `assets/bibata-blue/` imleç teması [Bibata](https://github.com/ful1e5/Bibata_Cursor)'nın yeniden renklendirilmiş halidir ve [GPL-3.0](assets/bibata-blue/LICENSE) kalır.
