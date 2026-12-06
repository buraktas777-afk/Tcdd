#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCDD YHT koltuk takip programı (telefonda Termux ile çalışır).

- Seçtiğin istasyondan istasyona, seçtiğin tarih ve saat aralığında
  boş koltuk çıkıp çıkmadığını kontrol eder.
- Siteyi yormaz: varsayılan 90 sn'de bir (rastgele ±%25) tek istek atar,
  hata alırsa beklemeyi uzatır, site "yavaşla" derse uzun mola verir.
- Koltuk bulunca telefona yüksek öncelikli bildirim + titreşim + sesli
  uyarı verir; bildirime dokununca TCDD sitesinde sefer listesi açılır.
- Güvenlik doğrulaması (captcha) istenirse onu atlatmaya çalışmaz;
  sana haber verip bekler.

Sadece Python standart kütüphanesini kullanır (ek kurulum gerekmez).

Kullanım:
  python tcdd_takip.py            -> ilk seferde kurulum soruları, sonra takip
  python tcdd_takip.py kur        -> ayarları baştan yap
  python tcdd_takip.py test       -> bir kere sorgula, tüm seferleri listele
  python tcdd_takip.py istasyon ankara  -> istasyon adı ara
"""

import gzip
import http.cookiejar
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone

# ---------------------------------------------------------------- sabitler

TR = timezone(timedelta(hours=3))  # Türkiye 2016'dan beri sabit UTC+3

SITE = os.environ.get("TCDD_SITE", "https://ebilet.tcddtasimacilik.gov.tr")
API = os.environ.get("TCDD_API", "https://web-api-prod-ytp.tcddtasimacilik.gov.tr/tms")
CDN = os.environ.get("TCDD_CDN", "https://cdn-api-prod-ytp.tcddtasimacilik.gov.tr/datas")
UNIT_ID = "3895"
# Sitenin kendisi de her isteğe bu parametreleri ekliyor.
ORTAK_PARAMS = {"environment": "dev", "userId": "1"}

CAPTCHA_KODLARI = {3877201, 3877202, 3877203}
SEFER_YOK_KODLARI = {12511, 604}

KLASOR = os.path.dirname(os.path.abspath(__file__))
AYAR_DOSYASI = os.path.join(KLASOR, "ayarlar.json")
ONBELLEK = os.path.join(KLASOR, ".tcdd_onbellek.json")
SON_YANIT = os.path.join(KLASOR, "son_yanit.json")

UA = ("Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")

MIN_ARALIK_SN = 60        # bundan sık sorgulamaya izin verme
VARSAYILAN_ARALIK_SN = 90

SINIF_ADLARI = {
    "Y1": "EKONOMİ",
    "C": "BUSİNESS",
    "B": "YATAKLI",
    "D": "KUŞETLİ",
    "L": "LOCA",
    "N": "NUMARASIZ",
    "DSB": "TEKERLEKLİ SANDALYE",
}
# Tekerlekli sandalye koltukları herkese satılmaz; varsayılan olarak sayma.
HARIC_SINIFLAR = {"DSB", "OS"}

JWT_RE = re.compile(rb"eyJhbGciOi[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")


# ---------------------------------------------------------------- hatalar

class CaptchaGerekli(Exception):
    pass


class SiteEngeli(Exception):
    """403/429 gibi 'yavaşla' cevapları."""


class GeciciHata(Exception):
    pass


# ---------------------------------------------------------------- yardımcılar

def simdi():
    return datetime.now(TR)


def log(mesaj):
    print(f"[{simdi():%H:%M:%S}] {mesaj}", flush=True)


def sade(metin):
    """Türkçe karakterleri ve büyük/küçük harfi yok sayarak karşılaştırma için."""
    metin = (metin or "").replace("İ", "i").replace("I", "ı").lower()
    tablo = str.maketrans("çğıöşü", "cgiosu")
    metin = metin.translate(tablo)
    metin = unicodedata.normalize("NFKD", metin)
    return "".join(c for c in metin if not unicodedata.combining(c))


def zaman_coz(deger):
    """API'deki zamanı Türkiye saatine çevirir. API saatleri UTC veriyor."""
    if deger is None or deger == "":
        return None
    if isinstance(deger, (int, float)):
        sn = deger / 1000 if deger > 1e11 else deger
        return datetime.fromtimestamp(sn, TR)
    s = str(deger).strip()
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{2,4} \d{2}:\d{2}(:\d{2})?", s):
        # "06.12.26 18:30" gibi; bu biçim zaten yerel saat.
        gun, saat = s.split(" ")
        g, a, y = gun.split(".")
        y = int(y) + (2000 if len(y) == 2 else 0)
        hh, mm = saat.split(":")[:2]
        return datetime(y, int(a), int(g), int(hh), int(mm), tzinfo=TR)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TR)


def tarih_coz(s):
    s = s.strip()
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Tarih anlaşılamadı: {s} (örnek: 06.12.2026)")


def saat_coz(s):
    s = s.strip().replace(".", ":")
    if re.fullmatch(r"\d{1,2}", s):
        s += ":00"
    hh, mm = s.split(":")
    hh, mm = int(hh), int(mm)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(s)
    return f"{hh:02d}:{mm:02d}"


def bekle(saniye):
    bitis = time.time() + saniye
    while True:
        kalan = bitis - time.time()
        if kalan <= 0:
            return
        time.sleep(min(kalan, 5))


def onbellek_oku():
    try:
        with open(ONBELLEK, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def onbellek_yaz(guncelleme):
    veri = onbellek_oku()
    veri.update(guncelleme)
    try:
        with open(ONBELLEK, "w", encoding="utf-8") as f:
            json.dump(veri, f, ensure_ascii=False)
    except OSError:
        pass


def bilet_linki(kalkis_id, varis_id, gun, yolcu):
    """Bildirime dokununca açılacak link: TCDD sitesinde sefer listesi."""
    ogle = datetime(gun.year, gun.month, gun.day, 12, 0, tzinfo=TR)
    q = urllib.parse.urlencode({
        "binisIstasyonId": kalkis_id,
        "inisIstasyonId": varis_id,
        "gidisTarih": int(ogle.timestamp() * 1000),
        "seyahatTuru": 1,
        "yolcuSayisi": yolcu,
    })
    return f"{SITE}/sefer-listesi-yonlendirme?{q}"


# ---------------------------------------------------------------- TCDD istemcisi

class Tcdd:
    def __init__(self, token=None):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.elle_token = bool(token)
        self.token = token
        self.csrf = None  # (başlık adı, değer)
        self.csrf_denendi = False
        self.captcha_oturum = str(uuid.uuid4())

    # -- düşük seviye
    def _istek(self, method, url, govde=None, basliklar=None, zaman_asimi=30):
        h = {
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip",
            "Origin": SITE,
            "Referer": SITE + "/",
        }
        if basliklar:
            h.update(basliklar)
        veri = None
        if govde is not None:
            veri = json.dumps(govde, ensure_ascii=False).encode("utf-8")
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=veri, headers=h, method=method)
        try:
            with self.opener.open(req, timeout=zaman_asimi) as r:
                ham = r.read()
                if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                    ham = gzip.decompress(ham)
                return r.status, ham
        except urllib.error.HTTPError as e:
            ham = e.read() or b""
            if (e.headers.get("Content-Encoding") or "").lower() == "gzip":
                try:
                    ham = gzip.decompress(ham)
                except OSError:
                    pass
            return e.code, ham
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise GeciciHata(f"bağlantı hatası: {e}") from e

    def _api_url(self, yol):
        return f"{API}{yol}?{urllib.parse.urlencode(ORTAK_PARAMS)}"

    def _yetki(self):
        self.token_hazirla()
        return {"Authorization": self.token, "unit-id": UNIT_ID}

    # -- site anahtarı (sitenin her ziyaretçiye verdiği genel anahtar)
    def token_hazirla(self, yenile=False):
        if self.token and not yenile:
            return
        if self.elle_token and not yenile:
            return
        ob = onbellek_oku()
        if not yenile and ob.get("token") and time.time() - ob.get("token_zaman", 0) < 3 * 86400:
            self.token = ob["token"]
            return
        log("Site anahtarı alınıyor (sitenin kendi sayfasından)...")
        st, html = self._istek("GET", SITE + "/", basliklar={"Accept": "text/html"})
        if st != 200:
            raise GeciciHata(f"ana sayfa açılamadı (HTTP {st})")
        kaynaklar = re.findall(rb'src="(/js/[^"]+\.js)"', html)
        kaynaklar.sort(key=lambda s: 0 if b"index~" in s else 1)
        for k in kaynaklar:
            time.sleep(random.uniform(0.2, 0.6))
            st, js = self._istek("GET", SITE + k.decode(), basliklar={"Accept": "*/*"})
            if st != 200:
                continue
            m = JWT_RE.search(js)
            if m:
                self.token = m.group(0).decode()
                onbellek_yaz({"token": self.token, "token_zaman": time.time()})
                return
        raise GeciciHata("site anahtarı bulunamadı (site güncellenmiş olabilir)")

    def csrf_al(self):
        self.csrf_denendi = True
        try:
            st, ham = self._istek("GET", self._api_url("/csrf"), basliklar=self._yetki())
        except GeciciHata:
            return
        if st == 200:
            try:
                d = json.loads(ham)
                if d.get("headerName") and d.get("token"):
                    self.csrf = (d["headerName"], d["token"])
            except ValueError:
                pass

    # -- istasyonlar
    def istasyonlar(self):
        ob = onbellek_oku()
        if ob.get("istasyonlar") and time.time() - ob.get("istasyon_zaman", 0) < 7 * 86400:
            return ob["istasyonlar"]
        st, ham = self._istek("GET", CDN + "/station-pairs-INTERNET.json", basliklar=self._yetki())
        if st == 401:
            self.token_hazirla(yenile=True)
            st, ham = self._istek("GET", CDN + "/station-pairs-INTERNET.json", basliklar=self._yetki())
        if st != 200:
            raise GeciciHata(f"istasyon listesi alınamadı (HTTP {st})")
        veri = json.loads(ham)
        if isinstance(veri, dict):
            for anahtar in ("stations", "data", "content", "items"):
                if isinstance(veri.get(anahtar), list):
                    veri = veri[anahtar]
                    break
        liste = []
        for s in veri if isinstance(veri, list) else []:
            if not isinstance(s, dict) or s.get("id") is None or not s.get("name"):
                continue
            ciftler = s.get("pairs")
            if isinstance(ciftler, list):
                ciftler = [c.get("id") if isinstance(c, dict) else c for c in ciftler]
            else:
                ciftler = None
            liste.append({"id": s["id"], "name": s["name"], "pairs": ciftler})
        if not liste:
            raise GeciciHata("istasyon listesi boş/okunamadı")
        onbellek_yaz({"istasyonlar": liste, "istasyon_zaman": time.time()})
        return liste

    # -- sefer sorgusu
    def sefer_ara(self, kalkis, varis, gun, yolcu):
        """kalkis/varis: {"id":..,"name":..}, gun: date. Ham JSON döner."""
        gece = datetime(gun.year, gun.month, gun.day, 0, 0, tzinfo=TR).astimezone(timezone.utc)
        govde = {
            "searchRoutes": [{
                "departureStationId": kalkis["id"],
                "departureStationName": kalkis["name"],
                "arrivalStationId": varis["id"],
                "arrivalStationName": varis["name"],
                "departureDate": gece.strftime("%d-%m-%Y %H:%M:%S"),
            }],
            "passengerTypeCounts": [{"id": 0, "count": yolcu}],
            "searchReservation": False,
            "searchType": "DOMESTIC",
            "blTrainTypes": ["TURISTIK_TREN"],
        }
        token_yenilendi = csrf_yenilendi = False
        while True:
            h = self._yetki()
            if not self.csrf_denendi:
                self.csrf_al()
            h["captcha-session"] = self.captcha_oturum
            if self.csrf:
                h[self.csrf[0]] = self.csrf[1]
            st, ham = self._istek("POST", self._api_url("/train/train-availability"), govde, h)
            try:
                veri = json.loads(ham) if ham else {}
            except ValueError:
                veri = {}
            kod = veri.get("code") if isinstance(veri, dict) else None

            if kod in CAPTCHA_KODLARI:
                raise CaptchaGerekli()
            if st == 200:
                return veri
            if kod in SEFER_YOK_KODLARI:
                return {"trainLegs": []}
            if st == 401 and not token_yenilendi:
                token_yenilendi = True
                self.token_hazirla(yenile=True)
                continue
            if st == 403 and not csrf_yenilendi:
                csrf_yenilendi = True
                self.csrf = None
                self.csrf_denendi = False
                self.jar.clear()
                continue
            if st in (403, 429):
                raise SiteEngeli(f"HTTP {st}")
            mesaj = veri.get("message") if isinstance(veri, dict) else None
            raise GeciciHata(f"HTTP {st} {mesaj or ''}".strip())


# ---------------------------------------------------------------- yanıtı çözme

def _ist_id(segment_kapsayici, alan):
    seg = segment_kapsayici.get("segment") or {}
    ist = seg.get(alan) or {}
    return ist.get("id") or segment_kapsayici.get(alan + "Id")


def _ist_ad(segment_kapsayici, alan):
    seg = segment_kapsayici.get("segment") or {}
    ist = seg.get(alan) or {}
    return ist.get("name") or ""


def seferleri_coz(veri, kalkis_id, varis_id):
    """Her sefer için: tren adı, tip, kalkış/varış saati ve sınıf bazında boş koltuk."""
    sonuc = []
    bacaklar = (veri or {}).get("trainLegs") or []
    if not bacaklar:
        return sonuc
    for musaitlik in bacaklar[0].get("trainAvailabilities") or []:
        trenler = musaitlik.get("trains") or []
        if not trenler:
            continue
        ilk, son = trenler[0], trenler[-1]
        ilk_seg = ilk.get("segments") or []
        son_seg = son.get("segments") or []
        kalkis_seg = next((s for s in ilk_seg if _ist_id(s, "departureStation") == kalkis_id),
                          ilk_seg[0] if ilk_seg else {})
        varis_seg = next((s for s in son_seg if _ist_id(s, "arrivalStation") == varis_id),
                         son_seg[-1] if son_seg else {})

        siniflar = None
        for tren in trenler:
            bu_tren = {}
            for ucret in tren.get("availableFareInfo") or []:
                for cc in ucret.get("cabinClasses") or []:
                    sinif = cc.get("cabinClass") or {}
                    kod = sinif.get("code") or sinif.get("name") or "?"
                    adet = cc.get("availabilityCount") or 0
                    adet = max(0, int(adet)) if isinstance(adet, (int, float)) else 0
                    bu_tren[kod] = max(bu_tren.get(kod, 0), adet)
            # aktarmalı seferde her trende yer olmalı: en düşük sayıyı al
            if siniflar is None:
                siniflar = bu_tren
            else:
                siniflar = {k: min(v, bu_tren.get(k, 0)) for k, v in siniflar.items()}

        sonuc.append({
            "tren": " + ".join(str(t.get("number") or t.get("name") or "?") for t in trenler),
            "tipler": sorted({str(t.get("type") or "?") for t in trenler}),
            "aktarmali": len(trenler) > 1,
            "kalkis": zaman_coz(kalkis_seg.get("departureTime")),
            "varis": zaman_coz(varis_seg.get("arrivalTime")),
            "kalkis_ad": _ist_ad(kalkis_seg, "departureStation"),
            "varis_ad": _ist_ad(varis_seg, "arrivalStation"),
            "siniflar": siniflar or {},
        })
    sonuc.sort(key=lambda s: s["kalkis"] or datetime.max.replace(tzinfo=TR))
    return sonuc


def uygun_mu(sefer, ayar):
    """Uyan sınıfları {kod: adet} olarak döner (boşsa uygun değil)."""
    if ayar.get("sadece_yht", True) and sefer["tipler"] != ["YHT"]:
        return {}
    if sefer["aktarmali"] and not ayar.get("aktarmali", False):
        return {}
    k = sefer["kalkis"]
    if k is None:
        return {}
    if k < simdi() + timedelta(minutes=5):
        return {}
    bas = ayar.get("saat_bas") or "00:00"
    bit = ayar.get("saat_bit") or "23:59"
    if not (bas <= f"{k:%H:%M}" <= bit):
        return {}
    istenen = set(ayar.get("siniflar") or [])
    yolcu = int(ayar.get("yolcu", 1))
    uyan = {}
    for kod, adet in sefer["siniflar"].items():
        if istenen and kod not in istenen:
            continue
        if not istenen and kod in HARIC_SINIFLAR:
            continue
        if adet >= yolcu:
            uyan[kod] = adet
    return uyan


def sinif_adi(kod):
    return SINIF_ADLARI.get(kod, kod)


# ---------------------------------------------------------------- bildirim

def _calistir(args, zaman_asimi=20):
    try:
        subprocess.run(args, timeout=zaman_asimi, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def _alarm_cal(tekrar=3):
    for _ in range(tekrar):
        if shutil.which("termux-vibrate"):
            _calistir(["termux-vibrate", "-f", "-d", "1200"])
        if shutil.which("termux-tts-speak"):
            _calistir(["termux-tts-speak", "-l", "tr", "TCDD bileti bulundu"], 30)
        else:
            time.sleep(1.5)


def bildir(baslik, mesaj, ayar, url=None, acil=True):
    print("\a", end="")
    log(f"BİLDİRİM: {baslik} | {mesaj}")
    if shutil.which("termux-notification"):
        args = ["termux-notification", "--id", "tcdd-acil" if acil else "tcdd-bilgi",
                "--title", baslik, "--content", mesaj]
        if acil:
            args += ["--priority", "max", "--sound", "--vibrate", "800,400,800,400,800",
                     "--led-color", "ff0000"]
        if url:
            ac = f"termux-open-url '{url}'"
            args += ["--action", ac, "--button1", "Siteyi aç", "--button1-action", ac]
        _calistir(args)
    konu = (ayar.get("ntfy_konu") or "").strip()
    if konu:
        govde = {"topic": konu, "title": baslik, "message": mesaj,
                 "priority": 5 if acil else 3,
                 "tags": ["rotating_light", "train"] if acil else ["train"]}
        if url:
            govde["click"] = url
        sunucu = (ayar.get("ntfy_sunucu") or "https://ntfy.sh").rstrip("/")
        try:
            req = urllib.request.Request(sunucu, data=json.dumps(govde).encode("utf-8"),
                                         headers={"Content-Type": "application/json"},
                                         method="POST")
            urllib.request.urlopen(req, timeout=15).read()
        except (urllib.error.URLError, OSError) as e:
            log(f"ntfy bildirimi gönderilemedi: {e}")
    if acil and ayar.get("sesli_alarm", True):
        threading.Thread(target=_alarm_cal, daemon=True).start()


# ---------------------------------------------------------------- ayarlar / kurulum

def ayar_oku():
    try:
        with open(AYAR_DOSYASI, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def ayar_yaz(ayar):
    with open(AYAR_DOSYASI, "w", encoding="utf-8") as f:
        json.dump(ayar, f, ensure_ascii=False, indent=2)


def sor(soru, varsayilan=None):
    ek = f" [{varsayilan}]" if varsayilan not in (None, "") else ""
    try:
        cevap = input(f"{soru}{ek}: ").strip()
    except EOFError:
        cevap = ""
    return cevap if cevap else ("" if varsayilan is None else str(varsayilan))


def istasyon_ara(liste, metin, izinli_idler=None):
    s = sade(metin)
    bulunan = [i for i in liste if s in sade(i["name"])]
    if izinli_idler:
        filtreli = [i for i in bulunan if i["id"] in izinli_idler]
        if filtreli:
            bulunan = filtreli
    # tam eşleşmeler ve kısa adlar önce
    bulunan.sort(key=lambda i: (sade(i["name"]) != s, not sade(i["name"]).startswith(s), len(i["name"])))
    goruldu, tekil = set(), []
    for i in bulunan:
        if i["id"] not in goruldu:
            goruldu.add(i["id"])
            tekil.append(i)
    return tekil


def istasyon_sec(liste, soru, izinli_idler=None):
    while True:
        metin = sor(soru)
        if not metin:
            continue
        adaylar = istasyon_ara(liste, metin, izinli_idler)
        if not adaylar:
            print("  Bulunamadı, başka şekilde yaz (örn: 'ankara', 'pendik', 'söğütlüçeşme').")
            continue
        adaylar = adaylar[:12]
        for n, a in enumerate(adaylar, 1):
            print(f"  {n}) {a['name']}")
        secim = sor("  Numara", 1)
        if secim.isdigit() and 1 <= int(secim) <= len(adaylar):
            a = adaylar[int(secim) - 1]
            return {"id": a["id"], "name": a["name"]}
        print("  Geçersiz seçim.")


def kurulum(istemci):
    print("\n=== TCDD YHT Koltuk Takip — Kurulum ===\n")
    liste = istemci.istasyonlar()
    kalkis = istasyon_sec(liste, "Nereden? (istasyon adının bir kısmı)")
    kaynak = next((i for i in liste if i["id"] == kalkis["id"]), {})
    varis = istasyon_sec(liste, "Nereye?", kaynak.get("pairs"))

    while True:
        metin = sor("Tarih(ler) GG.AA.YYYY, birden fazlaysa virgülle ayır", f"{simdi():%d.%m.%Y}")
        try:
            tarihler = sorted({tarih_coz(t) for t in metin.split(",") if t.strip()})
            if any(t < simdi().date() for t in tarihler):
                print("  Geçmiş tarih olamaz.")
                continue
            break
        except ValueError as e:
            print(f"  {e}")

    while True:
        metin = sor("Kalkış saat aralığı (örn 17:00-22:00, boş = tüm gün)", "")
        if not metin:
            saat_bas, saat_bit = "00:00", "23:59"
            break
        try:
            a, b = metin.replace(" ", "").split("-")
            saat_bas, saat_bit = saat_coz(a), saat_coz(b)
            if saat_bas > saat_bit:
                print("  Başlangıç bitişten sonra olamaz.")
                continue
            break
        except ValueError:
            print("  Örnek: 17:00-22:00")

    yolcu = sor("Yolcu sayısı", 1)
    yolcu = int(yolcu) if yolcu.isdigit() and int(yolcu) > 0 else 1
    sadece_yht = sor("Sadece YHT (hızlı tren) olsun mu? (E/h)", "E").lower() not in ("h", "hayir", "hayır", "n", "no")
    s = sor("Sınıf: 1) Hepsi  2) Ekonomi  3) Business", 1)
    siniflar = {"2": ["Y1"], "3": ["C"]}.get(s, [])
    aralik = sor(f"Kaç saniyede bir kontrol? (en az {MIN_ARALIK_SN})", VARSAYILAN_ARALIK_SN)
    aralik = max(MIN_ARALIK_SN, int(aralik)) if aralik.isdigit() else VARSAYILAN_ARALIK_SN
    print("\n(İsteğe bağlı) ntfy uygulamasıyla da bildirim almak istersen bir konu adı yaz.")
    print("Başkası tahmin edemesin diye karışık olsun, örn: bilet-x7k2q9. Boş geç = sadece Termux bildirimi.")
    ntfy = sor("ntfy konu adı", "")

    ayar = {
        "kalkis": kalkis,
        "varis": varis,
        "tarihler": [f"{t:%d.%m.%Y}" for t in tarihler],
        "saat_bas": saat_bas,
        "saat_bit": saat_bit,
        "yolcu": yolcu,
        "sadece_yht": sadece_yht,
        "siniflar": siniflar,
        "aktarmali": False,
        "aralik_sn": aralik,
        "ntfy_konu": ntfy,
        "sesli_alarm": True,
    }
    ayar_yaz(ayar)
    print(f"\nAyarlar kaydedildi: {AYAR_DOSYASI}\n")
    return ayar


# ---------------------------------------------------------------- ana akış

def ozet(ayar):
    sinif = ", ".join(sinif_adi(k) for k in ayar.get("siniflar") or []) or "hepsi"
    return (f"{ayar['kalkis']['name']} → {ayar['varis']['name']} | "
            f"{', '.join(ayar['tarihler'])} | {ayar.get('saat_bas', '00:00')}-{ayar.get('saat_bit', '23:59')} | "
            f"{ayar.get('yolcu', 1)} yolcu | {'sadece YHT' if ayar.get('sadece_yht', True) else 'tüm trenler'} | "
            f"sınıf: {sinif}")


def sefer_satiri(s, uyan=None):
    saat = f"{s['kalkis']:%d.%m %H:%M}" if s["kalkis"] else "??:??"
    varis = f"{s['varis']:%H:%M}" if s["varis"] else "??:??"
    sinif = "  ".join(f"{sinif_adi(k)}:{v}" for k, v in sorted(s["siniflar"].items())) or "bilgi yok"
    isaret = "  <== UYGUN" if uyan else ""
    return f"{saat}→{varis}  {s['tren']:<12} {'/'.join(s['tipler']):<8} {sinif}{isaret}"


def test_modu(ayar):
    istemci = Tcdd(token=ayar.get("token"))
    print(ozet(ayar))
    for t in ayar["tarihler"]:
        gun = tarih_coz(t)
        veri = istemci.sefer_ara(ayar["kalkis"], ayar["varis"], gun, int(ayar.get("yolcu", 1)))
        with open(SON_YANIT, "w", encoding="utf-8") as f:
            json.dump(veri, f, ensure_ascii=False, indent=1)
        seferler = seferleri_coz(veri, ayar["kalkis"]["id"], ayar["varis"]["id"])
        print(f"\n--- {t}: {len(seferler)} sefer ---")
        for s in seferler:
            print(sefer_satiri(s, uygun_mu(s, ayar)))
        if not seferler:
            print("Sefer bulunamadı (ham yanıt son_yanit.json dosyasında).")
    print("\nTest bitti. Saatler sitedekiyle aynıysa program doğru çalışıyor.")
    bildir("TCDD takip testi", "Bildirim çalışıyor 👍", ayar, acil=False)


def takip(ayar):
    istemci = Tcdd(token=ayar.get("token"))
    aralik = max(MIN_ARALIK_SN, int(ayar.get("aralik_sn", VARSAYILAN_ARALIK_SN)))
    yolcu = int(ayar.get("yolcu", 1))
    kilit = bool(shutil.which("termux-wake-lock"))
    if kilit:
        _calistir(["termux-wake-lock"])  # ekran kapanınca da çalışsın
    log("Takip başladı: " + ozet(ayar))
    log(f"Kontrol sıklığı: ~{aralik} sn. Durdurmak için Ctrl+C (Termux'ta CTRL tuşu + c).")
    bildir("TCDD takip başladı", ozet(ayar), ayar, acil=False)

    gorulen = set()
    hata_sayisi = 0
    son_captcha_bildirimi = 0
    tur = 0
    try:
        while True:
            bugun = simdi().date()
            gunler = [g for g in (tarih_coz(t) for t in ayar["tarihler"]) if g >= bugun]
            if not gunler:
                log("Tüm tarihler geçti, takip bitti.")
                bildir("TCDD takip bitti", "Seçtiğin tarihler geçti.", ayar, acil=False)
                return
            tur += 1
            bulunan = []
            try:
                for n, gun in enumerate(gunler):
                    if n:
                        time.sleep(random.uniform(4, 9))  # tarihler arası kısa ara
                    veri = istemci.sefer_ara(ayar["kalkis"], ayar["varis"], gun, yolcu)
                    seferler = seferleri_coz(veri, ayar["kalkis"]["id"], ayar["varis"]["id"])
                    for s in seferler:
                        uyan = uygun_mu(s, ayar)
                        if uyan:
                            bulunan.append((gun, s, uyan))
                hata_sayisi = 0
            except CaptchaGerekli:
                log("TCDD güvenlik doğrulaması (captcha) istedi. Atlatmaya çalışmıyorum; 30 dk bekliyorum.")
                if time.time() - son_captcha_bildirimi > 3 * 3600:
                    son_captcha_bildirimi = time.time()
                    bildir("TCDD doğrulama istiyor",
                           "Site güvenlik doğrulaması istedi; program 30 dk bekleyip tekrar deneyecek. "
                           "Bu arada siteden kendin bakabilirsin.", ayar,
                           url=bilet_linki(ayar["kalkis"]["id"], ayar["varis"]["id"], gunler[0], yolcu),
                           acil=False)
                istemci = Tcdd(token=ayar.get("token"))
                bekle(1800 + random.uniform(0, 300))
                continue
            except SiteEngeli as e:
                sure = random.uniform(900, 1800)
                log(f"Site yavaşlamamızı istedi ({e}). {int(sure / 60)} dk mola.")
                istemci = Tcdd(token=ayar.get("token"))
                bekle(sure)
                continue
            except (GeciciHata, ValueError, KeyError, TypeError) as e:
                hata_sayisi += 1
                sure = min(aralik * (2 ** hata_sayisi), 900) * random.uniform(0.9, 1.2)
                log(f"Hata: {e}. {int(sure)} sn sonra tekrar denenecek.")
                if hata_sayisi == 5:
                    bildir("TCDD takip sorun yaşıyor",
                           f"Üst üste 5 hata: {e}. Program denemeye devam ediyor.", ayar, acil=False)
                bekle(sure)
                continue

            simdiki = set()
            yeni = []
            for gun, s, uyan in bulunan:
                for kod, adet in uyan.items():
                    anahtar = (str(gun), s["tren"], f"{s['kalkis']:%H:%M}", kod)
                    simdiki.add(anahtar)
                    if anahtar not in gorulen:
                        yeni.append((gun, s, kod, adet))
            gorulen = simdiki

            if yeni:
                satirlar = [f"{s['kalkis']:%d.%m %H:%M} {s['tren']} {sinif_adi(kod)}: {adet} boş"
                            for gun, s, kod, adet in yeni]
                gun0 = yeni[0][0]
                bildir("🚄 TCDD BOŞ KOLTUK VAR!", "\n".join(satirlar[:6]), ayar,
                       url=bilet_linki(ayar["kalkis"]["id"], ayar["varis"]["id"], gun0, yolcu))
            durum = f"{len(simdiki)} uygun yer" if simdiki else "uygun yer yok"
            log(f"Kontrol #{tur}: {durum}.")
            bekle(aralik * random.uniform(0.8, 1.25))
    except KeyboardInterrupt:
        log("Durduruldu.")
    finally:
        if kilit:
            _calistir(["termux-wake-unlock"])


def main():
    arg = sys.argv[1:]
    komut = arg[0].lower() if arg else ""
    try:
        if komut in ("istasyon", "istasyonlar"):
            metin = " ".join(arg[1:])
            for i in istasyon_ara(Tcdd().istasyonlar(), metin):
                print(f"{i['id']:>6}  {i['name']}")
            return
        ayar = ayar_oku()
        if komut == "kur" or not ayar:
            ayar = kurulum(Tcdd(token=(ayar or {}).get("token")))
        if komut == "test":
            test_modu(ayar)
            return
        if komut == "kur":
            if sor("Takibi şimdi başlatayım mı? (E/h)", "E").lower() in ("h", "hayir", "hayır", "n"):
                return
        takip(ayar)
    except CaptchaGerekli:
        print("\nTCDD şu an güvenlik doğrulaması (captcha) istiyor; program bunu atlatmaz. "
              "Biraz sonra tekrar dene.")
        sys.exit(2)
    except (GeciciHata, SiteEngeli) as e:
        print(f"\nHata: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
