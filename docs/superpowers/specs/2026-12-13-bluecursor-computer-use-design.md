# BlueCursor: computer use kalitesine yükseltme (tasarım)

Durum: onay bekliyor.

## Amaç

Yapay zeka bilgisayarı kullanırken kontrol gerçekten ona geçsin, iş bitince geri verilsin ve bluecursor, Windows/macOS'taki Claude computer use kadar güvenilir olsun.

## Hedefler

1. Oturum açıkken fiziksel klavye, fare ve touchpad kilitli.
2. Kullanıcı tek tuşla (Esc) kontrolü her an geri alabilir.
3. Hata olunca toplu işlem durur.
4. Yapay zeka koordinat hesabı yapmaz; gördüğü görüntüde tıklar.
5. Hangi uygulamaya dokunulacağına kullanıcı izin verir.
6. Kapanışta agent "İşlemi bitirdim. Kontrolü geri sana verdim." der (eklendi).

## Hedef olmayanlar

- Claude uygulamasının kendi computer use'unu Linux'ta açmak.
- Çoklu monitör.
- Sıfırdan yazmak. Mevcut araç adları ve CLI korunur.

## Anti-hedefler (olursa başarısız sayılır)

- Kullanıcının kendi bilgisayarında kilitli kalması.
- Kilidin ya da iznin var görünüp çalışmaması.

## Kısıtlar

- Hyprland 0.57.2, Python, GTK katmanı. Kullanıcı `input` grubunda, `python-evdev` kurulu.
- Yapay zekanın girdisi sanal Wayland aygıtlarından gelir; fiziksel aygıtları kilitlemek onu etkilemez.

## Yaklaşımlar

| Yol | Artı | Eksi |
|---|---|---|
| A. Mevcut bluecursor'u yükselt | Codex ve diğerleri çalışmaya devam eder, küçük adımlar | Mevcut araç tasarımı kalır |
| B. Computer use araç setini birebir kopyala | Claude'a tanıdık | İki araç seti bakılır |

**Seçilen: A** (kullanıcı seçti).

## 1. Kontrol kilidi

Daemon'dan ayrı, küçük bir `bluecursor-grab` süreci fiziksel klavye ve işaretleme aygıtlarını `EVIOCGRAB` ile tutar. Süreç ölürse çekirdek kilidi kendiliğinden bırakır.

- **Ne zaman kilitlenir:** ekrana dokunan ilk komutla (start, move, click, drag, scroll, type, key). Sadece okuyan komutlar kilitlemez.
- **Ne kilitlenmez:** güç tuşu, kapak, ses/video tuşları aygıtı, gamepad.
- **Basılı tuş:** tüm tuşlar bırakılmadan kilit alınmaz (yoksa tuş takılı kalır).
- **Görünür işaret:** ekranda "Kontrol Claude'da · Esc: geri al".

Kilit şu durumlarda bırakılır:

| Durum | Sonuç |
|---|---|
| `bluecursor_stop` | Normal kapanış |
| Esc | Kontrol hemen geri gelir, oturum kapanır, komutlar 30 sn boyunca "kullanıcı kontrolü geri aldı, ona sormadan devam etme" hatası verir |
| 30 sn komut gelmemesi | Kilit geçici bırakılır, sıradaki komut yeniden alır |
| Daemon yanıt vermiyor (5 sn) veya süreç ölür | Kilit düşer |
| Aralıksız 5 dakika kilit | Kilit düşer, oturum kapanır |

Kilit alınamazsa (izin yok, aygıt başkasında) komut çalışır ama yanıtta `input_locked: false` döner ve ekranda yazar.

**Bilinen sınır:** agent'ın uygulaması izin sorusu açarsa kilit yüzünden tıklayamazsın. 30 sn sonra kilit kendiliğinden açılır; ya da Esc'e basarsın. Kilit sürerken Ctrl+Alt+F ile konsola geçiş de çalışmaz.

## 2. Toplu işlem

- İlk başarısız adımda durur; hangi adımda durduğunu ve kalanların çalışmadığını söyler. Sonunda oturum yine kapatılır (`auto_session` ise).
- Metin bulunamaması ve pencere bulunamaması da hata sayılır.
- Toplu işlem içindeki `screenshot` adımları görüntü olarak döner.

## 3. Görüntü ve koordinat

- `click`, `move`, `drag`, `scroll` koordinatları, o çağırana **son dönen görüntünün pikselleri** olarak okunur; kırpma ve ölçek daemon'da çevrilir. Tam ve ölçeksiz görüntüde bugünkü davranışla aynıdır.
- Yeni `bluecursor_zoom`: bir bölgeyi büyütüp gösterir, koordinat düzlemini değiştirmez.
- Skill'deki elle hesap talimatı kaldırılır.

## 4. Uygulama izni

- Bir uygulamaya ilk kez tıklanacak ya da yazılacakken ekranda soru çıkar: "Claude, kate uygulamasını kullanmak istiyor" → İzin ver / Reddet. İzin oturum boyunca geçerlidir.
- Soru açıkken kilit bırakılır ve yapay zekanın tüm girdisi reddedilir; kendi iznini onaylayamaz.
- Odaktaki pencere belirlenemezse işlem yapılmaz.
- **Sınır:** bu bir güvenlik duvarı değil. Terminal erişimi olan bir agent bunun etrafından dolaşabilir. Amaç yanlışlıkla yanlış uygulamaya dokunulmasını önlemek.

## Sıra ve doğrulama

Her adım kendi testleriyle ayrı commit:

1. Kontrol kilidi. Önce 10 saniyelik zorunlu sınırla, kullanıcı ekran başındayken denenir.
2. Toplu işlem.
3. Görüntü ve koordinat.
4. Uygulama izni.

Testler sahte aygıtlarla çalışır. Gerçek kilit, Esc ve izin penceresi elle denenir.

## Benim verdiğim kararlar

Süreler (30 sn, 5 sn, 5 dk, Esc sonrası 30 sn), Esc'in tuş olması, koordinatların son görüntüye göre okunması, izin penceresinin uygulama başına ve oturumluk olması.

## Uygulayıcıya bırakılanlar

Grab süreciyle daemon arasındaki haberleşme biçimi, izin penceresinin görünümü.
