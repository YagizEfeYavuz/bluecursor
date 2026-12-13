# BlueCursor

[English](README.md)

Linux Wayland'da yapay zekâ ajanları için bilgisayar kontrolü. Ajan (Claude, Codex, Antigravity...) ekranını görür ve **neon bir çerçeve** içinde **ikinci, görünür bir imleçle** çalışır; bu sırada klavyen ve faren kilitlidir. Kontrolü istediğin an **Esc** ile geri alırsın.

## Özellikler

- **Çıkışı olan girdi kilidi.** Ajan çalışırken klavye, fare ve touchpad tutulur. Esc bırakır; 30 saniye boşta kalmak, 5 dakikalık üst sınır veya kilit sürecinin kapanması da bırakır.
- **Uygulama başına izin.** Ajan bir uygulamaya ilk kez dokunacağında ekranda sana sorulur.
- **İsabetli hedefler.** Erişilebilirlik öğeleri, OCR metni veya ekran görüntüsü koordinatı; ayrıca yakınlaştırma ve toplu adımlar.
- **Her şey görünür.** Ajana göre renklenen ayrı imleç ve çerçeve.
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

Windows ve macOS henüz desteklenmiyor.

Kilit için kullanıcının `input` grubunda olması gerekir (`sudo usermod -aG input "$USER"`). Bu grup, çalıştırdığın **her** programa tuş vuruşlarını okuma izni verir.

## Lisans

[MIT](LICENSE). `assets/bibata-blue/` imleç teması [Bibata](https://github.com/ful1e5/Bibata_Cursor)'nın yeniden renklendirilmiş halidir ve [GPL-3.0](assets/bibata-blue/LICENSE) kalır.
