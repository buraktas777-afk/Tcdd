# TCDD YHT Koltuk Takip (telefonda çalışır)

Seçtiğin istasyondan istasyona, seçtiğin tarih ve saat aralığında **boş koltuk çıkınca**
telefonuna **alarm + bildirim** gönderir. Bildirime dokununca TCDD sitesinde o günün
sefer listesi açılır, sen de hemen satın alırsın.

- Telefonunda çalışır, **kendi internetini / IP'ni** kullanır.
- Siteyi yormaz: ~90 saniyede bir tek istek (rastgele ±%25), hata olursa yavaşlar.
- Varsayılan: **sadece YHT**, tekerlekli sandalye koltukları sayılmaz.

---

## Kurulum (Android, ~5 dakika)

**1. İki uygulamayı kur** (ikisi de F-Droid'den, aynı yerden olmalı):
- Termux: https://f-droid.org/packages/com.termux/
- Termux:API: https://f-droid.org/packages/com.termux.api/

**2. Telefon ayarları:**
- Ayarlar → Uygulamalar → **Termux:API** → Bildirimler: **açık**
- Ayarlar → Uygulamalar → **Termux** → Pil: **Kısıtlama yok / Optimize etme**
  (yoksa ekran kapanınca telefon programı durdurabilir)

**3. Termux'u aç ve şunu yapıştır:**
```
pkg update -y && pkg install -y python termux-api unzip && termux-setup-storage
```
(Dosya izni sorarsa **İzin ver** de.)

**4. Programı indir:** Telefonun tarayıcısında GitHub hesabına girişliyken bu linki aç,
ZIP dosyası "İndirilenler"e iner:

https://github.com/buraktas777-afk/Tcdd/archive/refs/heads/ccr-d360d626-2v27yu.zip

Sonra Termux'a:
```
cd ~ && unzip -o ~/storage/downloads/Tcdd-ccr-d360d626-2v27yu.zip && cd Tcdd-ccr-d360d626-2v27yu
```

**5. Çalıştır:**
```
python tcdd_takip.py
```
Sorular gelir: nereden, nereye, tarih, saat aralığı, yolcu sayısı, sınıf. Bitince takip başlar.

> İlk sefer önce `python tcdd_takip.py test` çalıştır: o günün tüm seferlerini ve boş
> koltuk sayılarını listeler, telefona deneme bildirimi atar. **Saatler sitedekiyle aynıysa
> her şey yolunda.**

---

## Kullanım

| Ne yapmak istiyorsun | Komut |
|---|---|
| Takibi başlat | `python tcdd_takip.py` |
| Ayarları değiştir | `python tcdd_takip.py kur` |
| Bir kere bak, tüm seferleri listele | `python tcdd_takip.py test` |
| İstasyon adını ara | `python tcdd_takip.py istasyon pendik` |
| Durdur | Termux'ta **CTRL** tuşu + **c** |

- Takip çalışırken Termux'u **kapatma**; ana ekrana dönebilir, ekranı kilitleyebilirsin.
  Program ekran kapalıyken de çalışsın diye "wake lock" alır.
- Termux'u sonra tekrar açtığında klasöre girmek için: `cd ~/Tcdd-ccr-d360d626-2v27yu`
- Aynı anda **birden fazla kopya çalıştırma** (istek sayısı katlanır).

## Bildirim / alarm

Koltuk bulununca:
1. Yüksek öncelikli bildirim (ses + titreşim + kırmızı ışık)
2. 3 kez titreşim ve sesli "TCDD bileti bulundu" uyarısı
3. Bildirime ya da "Siteyi aç" düğmesine dokun: TCDD sitesinde o günün sefer listesi açılır

Aynı koltuk için tekrar tekrar çalmaz. Yer dolup **yeniden boşalırsa** yine çalar.

**İsteğe bağlı ntfy:** Bildirimi başka bir telefona da (iPhone dahil) göndermek istersen
o telefona **ntfy** uygulamasını kur, kurulumda bir konu adı yaz (örn. `bilet-x7k2q9`,
tahmin edilmesi zor olsun) ve uygulamada aynı konuya abone ol.

## Ban yememek için neler yapıyor

- Varsayılan 90 sn'de bir sorgu, rastgele süre farkı ile; **60 sn'den sık olamaz.**
- Bir sorgu o günün tüm trenlerini getirir, saat/sınıf filtresi telefonda yapılır (fazladan istek yok).
- Hata alırsa bekleme süresi katlanarak uzar (en fazla 15 dk).
- Site "yavaşla" derse (HTTP 403/429): 15-30 dakika mola.
- Site güvenlik doğrulaması (captcha) isterse **atlatmaya çalışmaz**: sana haber verir, 30 dk bekler.

## Neden koltuğu kendisi seçip ayırtmıyor?

Bunu bilerek yapmadım:
- TCDD sitesinde koltuk seçme adımı da güvenlik doğrulamasına (captcha) bağlı. Program captcha atlatmaz.
- Program koltuğu seçse bile koltuk **programın oturumunda** kilitli kalır. Senin tarayıcında
  ya da uygulamanda o koltuğu satın alamazsın. Tek koltuk boşsa seni bile engeller.

Bu yüzden program alarm verir ve tek dokunuşla sefer listesini açar. Koltuğu sen seçip satın alırsın.

## Yedek: TCDD'nin kendi "koltuk alarmı"

TCDD sitesinde dolu bir seferin yanında **zil simgesi** var. Üye girişi yapıp alarm kurarsan,
yer açılınca **e-posta** atıyorlar. Bu programla birlikte kullanabilirsin: tamamen resmi, ban riski sıfır.

## Sorun giderme

- **"güvenlik doğrulaması istiyor"**: Bir süre bekle, program kendisi tekrar dener.
- **"site anahtarı bulunamadı" / "istasyon listesi alınamadı"**: Site güncellenmiş olabilir.
  Hata mesajını bana gönder.
- **Test'te saatler sitedekinden farklı**: Bana yaz. `son_yanit.json` dosyası işe yarar.
- **Bildirim gelmiyor**: Termux:API kurulu mu, bildirim izni açık mı? Dene:
  `termux-notification -t deneme -c merhaba`
- **iPhone kullanıyorsan**: Termux yok. Haber ver, ona göre uyarlayayım.
