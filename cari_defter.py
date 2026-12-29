"""Cari defter: kişi, para ve stok takip programı.

Kayıtlar bu bilgisayarda bir SQLite dosyasında durur. Program yalnızca bu
bilgisayara açık küçük bir sunucu başlatır ve ekranını kendi penceresinde açar.
Pencere kapanınca program da kapanır. Faturaları fatura_oku.py okur.
"""
import argparse
import ctypes
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from contextlib import closing
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fatura_oku import dosya_oku

TABLOLAR = ("cariler", "stoklar", "islemler", "ayarlar")
MAL_ISLEMLERI = ("alis", "satis", "kullanim")
PARA_ISLEMLERI = ("verdim", "aldim")
YEDEK_SAYISI = 30
EN_BUYUK_ISTEK = 64 * 1024 * 1024
KAPANMA_SURESI = 15  # son pencere kapandıktan sonra beklenen saniye


class GecersizKayit(ValueError):
    """Kaydedilmek istenen veri bozuk ya da diğer kayıtlarla uyuşmuyor."""


def veri_klasoru():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CariDefter"
    return Path.home() / ".cari-defter"


def yedek_klasoru():
    belgeler = Path.home() / "Documents"
    return (belgeler if belgeler.is_dir() else veri_klasoru()) / "Cari Defter Yedek"


def kaynak(ad):
    """Dosyayı hem Python'dan hem de tek parça .exe içinden bulur."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / ad


# ---------- Denetim ----------

def _sayi(deger):
    return type(deger) in (int, float) and math.isfinite(deger)


def _gerekli(kosul, mesaj):
    if not kosul:
        raise GecersizKayit(mesaj)


def denetle(tablo, kayit):
    _gerekli(tablo in TABLOLAR, "Bilinmeyen tablo.")
    _gerekli(isinstance(kayit, dict), "Kayıt okunamadı.")
    _gerekli(re.fullmatch(r"[A-Za-z0-9]{6,60}", str(kayit.get("id", ""))), "Kayıt numarası geçersiz.")
    if tablo == "ayarlar":
        firmalar = kayit.get("firmalar", [])
        _gerekli(
            isinstance(firmalar, list) and all(isinstance(f, dict) and re.fullmatch(r"\d{10,11}", str(f.get("vkn"))) for f in firmalar),
            "Vergi numarası 10, TC kimlik numarası 11 rakam olmalı.",
        )
        return
    if tablo != "islemler":
        for alan in ("ad", "kod"):
            _gerekli(isinstance(kayit.get(alan), str), "Ad ya da kod eksik.")
        _gerekli(kayit["ad"].strip(), "Ad boş olamaz.")
        _gerekli(_sayi(kayit.get("acilis", 0)), "Başlangıç değeri sayı olmalı.")
        return
    tur = kayit.get("tur")
    _gerekli(tur in MAL_ISLEMLERI + PARA_ISLEMLERI, "İşlem türü geçersiz.")
    try:
        gecerli = date.fromisoformat(kayit["tarih"]).isoformat() == kayit["tarih"]
    except (KeyError, TypeError, ValueError):
        gecerli = False
    _gerekli(gecerli, "Tarih geçersiz.")
    if tur in PARA_ISLEMLERI:
        _gerekli(_sayi(kayit.get("tutar")) and kayit["tutar"] > 0, "Tutar sıfırdan büyük olmalı.")
        return
    satirlar = kayit.get("satirlar")
    _gerekli(isinstance(satirlar, list) and satirlar, "En az bir mal yazılmalı.")
    for satir in satirlar:
        _gerekli(isinstance(satir, dict), "Mal satırı okunamadı.")
        _gerekli(_sayi(satir.get("miktar")) and satir["miktar"] > 0, "Miktar sıfırdan büyük olmalı.")
        _gerekli(_sayi(satir.get("fiyat")) and satir["fiyat"] >= 0, "Fiyat geçersiz.")
    fatura = kayit.get("fatura") or {}
    _gerekli(isinstance(fatura, dict) and all(isinstance(d, str) for d in fatura.values()), "Fatura bilgisi okunamadı.")
    for alan in ("kdv", "odenen", "kdvTutar", "odenecek", "tevkifat"):
        _gerekli(_sayi(kayit.get(alan, 0)) and kayit.get(alan, 0) >= 0, "KDV ya da para tutarı geçersiz.")
    _gerekli(kayit.get("tevkifat", 0) <= kayit.get("kdvTutar", 0), "KDV tevkifatı, KDV tutarından büyük olamaz.")
    _gerekli(_sayi(kayit.get("stopaj", 0)) and 0 <= kayit.get("stopaj", 0) <= 100, "Stopaj oranı 0 ile 100 arasında olmalı.")


def ayni_fatura(a, b):
    """Numara tek başına yetmez: iki ayrı satıcı aynı numarayı kullanabilir. Kesen de aynı olmalı."""
    f, g = a.get("fatura") or {}, b.get("fatura") or {}
    if f.get("ettn") and f["ettn"] == g.get("ettn"):
        return True
    if not f.get("no") or f["no"].upper() != g.get("no", "").upper():
        return False
    if f.get("kesen") and g.get("kesen"):
        return f["kesen"] == g["kesen"]
    return a["tur"] == b["tur"] and (a["tur"] == "satis" or a.get("cariId") == b.get("cariId"))


# ---------- Veritabanı ----------

class Defter:
    def __init__(self, dosya):
        self.dosya = Path(dosya)
        self.dosya.parent.mkdir(parents=True, exist_ok=True)
        self.kilit = threading.RLock()
        self.db = sqlite3.connect(self.dosya, check_same_thread=False)
        self.db.execute("PRAGMA synchronous=FULL")
        # Ayarlar ayrı durur ki programın eski sürümü de bu dosyayı açabilsin
        for ad in ("kayit", "ayar"):
            self.db.execute(
                f"CREATE TABLE IF NOT EXISTS {ad} ("
                "tablo TEXT NOT NULL, id TEXT NOT NULL, veri TEXT NOT NULL, PRIMARY KEY (tablo, id))"
            )
        self.db.commit()

    def hepsi(self):
        sonuc = {tablo: [] for tablo in TABLOLAR}
        with self.kilit:
            for ad in ("kayit", "ayar"):
                for tablo, veri in self.db.execute(f"SELECT tablo, veri FROM {ad} ORDER BY rowid"):
                    sonuc[tablo].append(json.loads(veri))
        return sonuc

    def yaz(self, koy=(), sil=()):
        """Bütün değişiklikleri birlikte yazar; biri bile geçersizse hiçbirini yazmaz."""
        for tablo, kayit in koy:
            denetle(tablo, kayit)
        yer = lambda tablo: "ayar" if tablo == "ayarlar" else "kayit"
        with self.kilit, self.db:
            for tablo, kimlik in sil:
                _gerekli(tablo in TABLOLAR, "Bilinmeyen tablo.")
                self.db.execute(f"DELETE FROM {yer(tablo)} WHERE tablo=? AND id=?", (tablo, kimlik))
            for tablo, kayit in koy:
                self.db.execute(
                    f"INSERT INTO {yer(tablo)} VALUES (?,?,?) "
                    "ON CONFLICT (tablo, id) DO UPDATE SET veri=excluded.veri",
                    (tablo, kayit["id"], json.dumps(kayit, ensure_ascii=False)),
                )
            self._baglari_denetle()

    def _baglari_denetle(self):
        """İşlemlerin gösterdiği kişi ve mallar defterde bulunmalı, bir fatura iki kez yazılmamalı."""
        faturalar = {}
        kimlikler = {tablo: set() for tablo in TABLOLAR}
        for tablo, kimlik in self.db.execute("SELECT tablo, id FROM kayit"):
            kimlikler[tablo].add(kimlik)
        for (veri,) in self.db.execute("SELECT veri FROM kayit WHERE tablo='islemler'"):
            islem = json.loads(veri)
            _gerekli(
                islem["tur"] == "kullanim" or islem.get("cariId") in kimlikler["cariler"],
                "İşlemleri olan kişi silinemez.",
            )
            _gerekli(
                all(s.get("stokId") in kimlikler["stoklar"] for s in islem.get("satirlar", [])),
                "İşlemleri olan mal silinemez.",
            )
            fatura = islem.get("fatura") or {}
            for anahtar in {fatura.get("no", "").upper(), fatura.get("ettn", "")} - {""}:
                ayni = faturalar.setdefault(anahtar, [])
                _gerekli(not any(ayni_fatura(islem, x) for x in ayni), f"{fatura.get('no')} numaralı fatura zaten kayıtlı.")
                ayni.append(islem)

    def sayilar(self):
        """Şirket listesinde gösterilen kişi ve işlem sayısı."""
        with self.kilit:
            sayi = dict(self.db.execute("SELECT tablo, COUNT(*) FROM kayit GROUP BY tablo"))
        return {tablo: sayi.get(tablo, 0) for tablo in ("cariler", "stoklar", "islemler")}

    def ayar(self):
        with self.kilit:
            satir = self.db.execute("SELECT veri FROM ayar WHERE tablo='ayarlar'").fetchone()
        return json.loads(satir[0]) if satir else {}

    def yedekle(self, klasor, sirket=None):
        """Günde bir yedek dosyası yazar, son 30 yedeği tutar."""
        veri = self.hepsi()
        if not any(veri.values()):
            return None
        klasor = Path(klasor)
        klasor.mkdir(parents=True, exist_ok=True)
        hedef = klasor / f"cari-defter-yedek-{date.today().isoformat()}.json"
        gecici = hedef.with_suffix(".yaziliyor")
        gecici.write_text(json.dumps({"surum": 1, "sirket": sirket, **veri}, ensure_ascii=False), encoding="utf-8")
        gecici.replace(hedef)
        for eski in sorted(klasor.glob("cari-defter-yedek-????-??-??.json"))[:-YEDEK_SAYISI]:
            eski.unlink()
        return hedef

    def close(self):
        with self.kilit:
            self.db.close()


# ---------- Hesaplar ve şirketler ----------

ILK = "ilk"


def _ad(deger):
    _gerekli(isinstance(deger, str) and deger.strip(), "Bir ad yaz.")
    return re.sub(r"\s+", " ", deger).strip()[:120]


class Hesaplar:
    """Bilgisayardaki hesaplar ve her hesabın şirketleri. Her şirketin kayıtları ayrı dosyadadır.

    İlk şirket, programın eski sürümlerinin de kullandığı cari-defter.db dosyasıdır.
    """

    def __init__(self, klasor, yedek):
        self.klasor, self.yedek = Path(klasor), Path(yedek)
        self.klasor.mkdir(parents=True, exist_ok=True)
        self.dosya = self.klasor / "hesaplar.json"
        self.kilit = threading.RLock()
        self.acik = {}
        try:
            self.liste = json.loads(self.dosya.read_text(encoding="utf-8"))
            self._sirket(self.liste["acik"])
            for s in self.liste["sirketler"]:
                _gerekli(isinstance(s["ad"], str) and self._hesap(s["hesap"]) and Path(s["yer"]).name == s["yer"], "")
        except (OSError, ValueError, KeyError, TypeError):
            if self.dosya.exists():
                self.dosya.replace(self.dosya.with_suffix(".bozuk"))
            self._bastan_kur()

    def _bastan_kur(self):
        """İlk açılışta ya da liste bozulduğunda, duran kayıt dosyalarından listeyi yeniden kurar."""
        self.liste = {"hesaplar": [{"id": "hesap1", "ad": "Hesabım"}], "acik": ILK,
                      "sirketler": [{"id": ILK, "hesap": "hesap1", "ad": "", "yer": ""}]}
        for dosya in sorted((self.klasor / "sirketler").glob("*.db")):
            self.liste["sirketler"].append({"id": secrets.token_hex(6), "hesap": "hesap1", "ad": dosya.stem, "yer": dosya.stem})
        ayar = self.defter(ILK).ayar()
        firma = (ayar.get("firmalar") or [{}])[0].get("ad")
        self.liste["sirketler"][0]["ad"] = (ayar.get("belge") or {}).get("unvan") or firma or "İlk şirketim"
        self._kaydet()

    def _kaydet(self):
        gecici = self.dosya.with_suffix(".yaziliyor")
        gecici.write_text(json.dumps(self.liste, ensure_ascii=False, indent=1), encoding="utf-8")
        gecici.replace(self.dosya)

    def _bul(self, tur, kimlik):
        bulunan = next((x for x in self.liste[tur] if x["id"] == kimlik), None)
        _gerekli(bulunan, "Hesap ya da şirket bulunamadı.")
        return bulunan

    def _hesap(self, kimlik):
        return self._bul("hesaplar", kimlik)

    def _sirket(self, kimlik):
        return self._bul("sirketler", kimlik)

    def defter(self, kimlik):
        with self.kilit:
            sirket = self._sirket(kimlik)
            if kimlik not in self.acik:
                self.acik[kimlik] = Defter(self.klasor / "sirketler" / f"{sirket['yer']}.db" if sirket["yer"] else self.klasor / "cari-defter.db")
            return self.acik[kimlik]

    def yedek_yeri(self, kimlik):
        yer = self._sirket(kimlik)["yer"]
        return self.yedek / yer if yer else self.yedek

    def ozet(self):
        """Hesabım sayfasının gösterdiği liste."""
        with self.kilit:
            sirketler = []
            for s in self.liste["sirketler"]:
                try:
                    d = self.defter(s["id"])
                    sirketler.append({**s, **d.sayilar(), "firmalar": d.ayar().get("firmalar", [])})
                except sqlite3.DatabaseError:  # bozuk bir şirket dosyası diğerlerine geçişi engellemesin
                    sirketler.append({**s, "bozuk": True, "firmalar": []})
            return {"hesaplar": self.liste["hesaplar"], "sirketler": sirketler, "acik": self.liste["acik"]}

    def _sirket_ekle(self, hesap, ad):
        self._hesap(hesap)
        ad = _ad(ad)
        _gerekli(not any(s["hesap"] == hesap and s["ad"].casefold() == ad.casefold() for s in self.liste["sirketler"]), "Bu adla bir şirketin zaten var.")
        kimlik = secrets.token_hex(6)
        yer = f"{re.sub(r'[^0-9A-Za-zÇĞİÖŞÜçğıöşü ]+', ' ', ad).strip()[:40].strip() or 'Sirket'} {kimlik[:4]}"
        yeni = {"id": kimlik, "hesap": hesap, "ad": ad, "yer": yer}
        self.liste["sirketler"].append(yeni)
        self.defter(kimlik)
        return kimlik

    def degistir(self, istek):
        """Hesabım sayfasındaki tek bir değişikliği yapar, geçilecek şirketi verir."""
        with self.kilit:
            onceki = json.dumps(self.liste)
            try:
                sonuc = self._degistir(istek.get("is"), istek)
                self._kaydet()
                return sonuc
            except BaseException:
                self.liste = json.loads(onceki)
                raise

    def _degistir(self, yapilacak, istek):
        if yapilacak == "sirketEkle":
            self.liste["acik"] = self._sirket_ekle(istek.get("hesap"), istek.get("ad"))
        elif yapilacak == "hesapEkle":
            ad = _ad(istek.get("ad"))
            _gerekli(not any(h["ad"].casefold() == ad.casefold() for h in self.liste["hesaplar"]), "Bu adla bir hesap zaten var.")
            hesap = secrets.token_hex(6)
            self.liste["hesaplar"].append({"id": hesap, "ad": ad})
            self.liste["acik"] = self._sirket_ekle(hesap, istek.get("sirket"))
        elif yapilacak == "gec":
            self.liste["acik"] = self._sirket(istek.get("id"))["id"]
        elif yapilacak in ("hesapAd", "sirketAd"):
            kayit = (self._hesap if yapilacak == "hesapAd" else self._sirket)(istek.get("id"))
            kayit["ad"] = _ad(istek.get("ad"))
        elif yapilacak == "sirketSil":
            self._bos_sirketi_sil(istek.get("id"))
        else:
            raise GecersizKayit("Bilinmeyen işlem.")
        return self.liste["acik"]

    def _bos_sirketi_sil(self, kimlik):
        """Yalnızca içi boş şirket silinir, kayıtlı bir defter buradan yok edilemez."""
        sirket = self._sirket(kimlik)
        _gerekli(sirket["yer"], "İlk şirket silinemez.")
        _gerekli(kimlik != self.liste["acik"], "Açık olan şirket silinemez. Önce başka şirkete geç.")
        defter = self.defter(kimlik)
        _gerekli(not any(defter.sayilar().values()), "Bu şirketin kayıtları var, silinemez.")
        self.liste["sirketler"].remove(sirket)
        if not any(s["hesap"] == sirket["hesap"] for s in self.liste["sirketler"]):
            self.liste["hesaplar"].remove(self._hesap(sirket["hesap"]))
        self.acik.pop(kimlik).close()
        defter.dosya.unlink(missing_ok=True)

    def yedekle(self):
        for s in list(self.liste["sirketler"]):
            try:
                self.defter(s["id"]).yedekle(self.yedek_yeri(s["id"]), {"id": s["id"], "ad": s["ad"]})
            except (OSError, sqlite3.DatabaseError):
                pass  # yedek klasörüne yazılamaması programı durdurmamalı

    def close(self):
        with self.kilit:
            for defter in self.acik.values():
                defter.close()
            self.acik.clear()


# ---------- Sunucu ----------

class Sunucu(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, hesaplar, port=0):
        super().__init__(("127.0.0.1", port), Istek)
        self.hesaplar = hesaplar
        self.anahtar = secrets.token_urlsafe(24)
        self.surum = 0  # her yazmada artar, açık pencereler bununla yenilenir
        self.pencere = 0
        self.son_ayrilma = None
        self.durum = threading.Condition()

    @property
    def adres(self):
        return f"http://127.0.0.1:{self.server_port}/?k={self.anahtar}"

    def degisti(self):
        with self.durum:
            self.surum += 1
            self.durum.notify_all()

    def bosta(self):
        with self.durum:
            return self.pencere == 0 and self.son_ayrilma and time.monotonic() - self.son_ayrilma > KAPANMA_SURESI


class Istek(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # .exe içinde konsol yoktur

    def _yanit(self, kod, govde=b"", tip="application/json; charset=utf-8"):
        if not isinstance(govde, bytes):
            govde = json.dumps(govde, ensure_ascii=False).encode()
        self.send_response(kod)
        self.send_header("Content-Type", tip)
        self.send_header("Content-Length", str(len(govde)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(govde)

    def _izinli(self, sorgu):
        """Aynı bilgisayarda açık başka web sayfaları kayıtlara ulaşamasın."""
        verilen = self.headers.get("X-Anahtar") or sorgu.get("k", [""])[0]
        dogru_adres = self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
        return dogru_adres and secrets.compare_digest(verilen.encode(), self.server.anahtar.encode())

    def _sirket(self):
        """Her pencere kendi şirketini söyler; biri şirket değiştirince diğeri yanlış deftere yazmaz."""
        return self.headers.get("X-Sirket") or self.server.hesaplar.liste["acik"]

    def do_GET(self):
        url = urlsplit(self.path)
        if not self._izinli(parse_qs(url.query)):
            return self._yanit(403, {"hata": "Programı kendi simgesinden aç."})
        if url.path == "/":
            return self._yanit(200, kaynak("arayuz.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/hepsi":
            h = self.server.hesaplar
            try:
                return self._yanit(200, {**h.defter(self._sirket()).hepsi(), "yedekYeri": str(h.yedek_yeri(self._sirket()))})
            except GecersizKayit as hata:
                return self._yanit(404, {"hata": str(hata)})
            except sqlite3.Error:
                return self._yanit(500, {"hata": "Bu şirketin kayıt dosyası açılamadı."})
        if url.path == "/api/hesap":
            return self._yanit(200, self.server.hesaplar.ozet())
        if url.path == "/api/canli":
            return self._canli()
        return self._yanit(404, {"hata": "Bulunamadı."})

    def do_POST(self):
        url = urlsplit(self.path)
        if not self._izinli({}):
            return self._yanit(403, {"hata": "Programı kendi simgesinden aç."})
        if url.path == "/api/fatura":
            return self._fatura(parse_qs(url.query).get("ad", ["fatura"])[0])
        if url.path not in ("/api/yaz", "/api/hesap"):
            return self._yanit(404, {"hata": "Bulunamadı."})
        try:
            boy = int(self.headers.get("Content-Length", 0))
            _gerekli(0 < boy <= EN_BUYUK_ISTEK, "Gönderilen veri çok büyük.")
            istek = json.loads(self.rfile.read(boy))
            if url.path == "/api/hesap":
                acik = self.server.hesaplar.degistir(istek)
                self.server.degisti()
                return self._yanit(200, {"acik": acik})
            koy = [(tablo, kayit) for tablo, kayit in istek.get("koy", [])]
            sil = [(str(tablo), str(kimlik)) for tablo, kimlik in istek.get("sil", [])]
            self.server.hesaplar.defter(self._sirket()).yaz(koy, sil)
        except GecersizKayit as hata:
            return self._yanit(400, {"hata": str(hata)})
        except (ValueError, TypeError, AttributeError):
            return self._yanit(400, {"hata": "Gönderilen veri okunamadı."})
        except (sqlite3.Error, OSError):
            return self._yanit(500, {"hata": "Kayıt dosyasına yazılamadı. Diskte yer olduğunu kontrol et."})
        self.server.degisti()
        return self._yanit(200, {"tamam": True})

    def _fatura(self, ad):
        """Gönderilen dosyadaki faturaları okuyup verir, hiçbir şey kaydetmez."""
        try:
            boy = int(self.headers.get("Content-Length", 0))
        except ValueError:
            boy = 0
        if not 0 < boy <= EN_BUYUK_ISTEK:
            self.close_connection = True
            return self._yanit(400, {"hata": "Dosya boş ya da çok büyük."})
        return self._yanit(200, dosya_oku(ad, self.rfile.read(boy)))

    def _canli(self):
        """Pencere açık kaldıkça süren bağlantı. Kopunca pencerenin kapandığı anlaşılır."""
        s = self.server
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with s.durum:
            s.pencere += 1
            gorulen = s.surum
        try:
            while True:
                self.wfile.write(b": acik\n\n")
                with s.durum:
                    s.durum.wait_for(lambda: s.surum != gorulen, timeout=2)
                    yeni, gorulen = s.surum != gorulen, s.surum
                if yeni:
                    self.wfile.write(b"data: degisti\n\n")
        except OSError:
            pass
        finally:
            with s.durum:
                s.pencere -= 1
                s.son_ayrilma = time.monotonic()


# ---------- Pencere ve açılış ----------

def tarayici_bul():
    """Adres çubuğu olmayan pencere açabilen tarayıcı. Edge, Windows 10 ve 11 ile gelir."""
    kokler = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for yol in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for kok in filter(None, kokler):
            if (aday := Path(kok) / yol).is_file():
                return str(aday)
    return shutil.which("msedge") or shutil.which("google-chrome")


def pencere_ac(adres):
    if tarayici := tarayici_bul():
        try:
            subprocess.Popen([tarayici, f"--app={adres}", "--start-maximized"])
            return
        except OSError:
            pass
    webbrowser.open(adres)


def acik_program(kilit_dosyasi):
    """Program zaten açıksa adresini verir."""
    try:
        adres = kilit_dosyasi.read_text(encoding="utf-8")
        if not re.fullmatch(r"http://127\.0\.0\.1:\d+/\?k=[\w-]+", adres):
            return None
        acici = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with acici.open(adres, timeout=2) as yanit:
            return adres if yanit.status == 200 else None
    except (OSError, ValueError):
        return None


def uyar(mesaj):
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, mesaj, "Cari defter", 0x10)
    else:
        print(mesaj, file=sys.stderr)


def calistir(klasor, yedek, pencere=True):
    klasor.mkdir(parents=True, exist_ok=True)
    kilit_dosyasi = klasor / "acik.txt"
    if adres := acik_program(kilit_dosyasi):
        if pencere:
            pencere_ac(adres)
        return
    with closing(Hesaplar(klasor, yedek)) as hesaplar:
        hesaplar.defter(hesaplar.liste["acik"])  # açılamıyorsa kullanıcı hemen öğrensin
        hesaplar.yedekle()
        sunucu = Sunucu(hesaplar)
        kilit_dosyasi.write_text(sunucu.adres, encoding="utf-8")
        threading.Thread(target=sunucu.serve_forever, daemon=True).start()
        try:
            if pencere:
                pencere_ac(sunucu.adres)
            basladi = time.monotonic()
            while not sunucu.bosta():
                if sunucu.son_ayrilma is None and not sunucu.pencere and time.monotonic() - basladi > 120:
                    break  # pencere hiç açılmadı
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            sunucu.shutdown()
            sunucu.server_close()
            kilit_dosyasi.unlink(missing_ok=True)
            hesaplar.yedekle()


def main():
    secenek = argparse.ArgumentParser(description="Cari defter")
    secenek.add_argument("--klasor", type=Path, default=veri_klasoru(), help="kayıtların durduğu klasör")
    secenek.add_argument("--yedek", type=Path, default=yedek_klasoru(), help="günlük yedeklerin klasörü")
    secenek.add_argument("--penceresiz", action="store_true", help="pencere açmadan başlat (deneme için)")
    a = secenek.parse_args()
    try:
        calistir(a.klasor, a.yedek, pencere=not a.penceresiz)
    except sqlite3.DatabaseError:
        uyar(f"Kayıt dosyası açılamadı:\n{a.klasor}\n\nYedekler burada:\n{a.yedek}")
        sys.exit(1)
    except OSError as hata:
        uyar(f"Program başlatılamadı:\n{hata}")
        sys.exit(1)


if __name__ == "__main__":
    main()
