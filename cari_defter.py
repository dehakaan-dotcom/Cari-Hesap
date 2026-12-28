"""Cari defter: kişi, para ve stok takip programı.

Kayıtlar bu bilgisayarda bir SQLite dosyasında durur. Program yalnızca bu
bilgisayara açık küçük bir sunucu başlatır ve ekranını kendi penceresinde açar.
Pencere kapanınca program da kapanır. Python'un kendi kütüphaneleri yeterlidir.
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

TABLOLAR = ("cariler", "stoklar", "islemler")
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
    for alan in ("kdv", "odenen"):
        _gerekli(_sayi(kayit.get(alan, 0)) and kayit.get(alan, 0) >= 0, "KDV ya da ödenen para geçersiz.")
    _gerekli(_sayi(kayit.get("stopaj", 0)) and 0 <= kayit.get("stopaj", 0) <= 100, "Stopaj oranı 0 ile 100 arasında olmalı.")


# ---------- Veritabanı ----------

class Defter:
    def __init__(self, dosya):
        self.dosya = Path(dosya)
        self.dosya.parent.mkdir(parents=True, exist_ok=True)
        self.kilit = threading.RLock()
        self.db = sqlite3.connect(self.dosya, check_same_thread=False)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS kayit ("
            "tablo TEXT NOT NULL, id TEXT NOT NULL, veri TEXT NOT NULL, PRIMARY KEY (tablo, id))"
        )
        self.db.commit()

    def hepsi(self):
        sonuc = {tablo: [] for tablo in TABLOLAR}
        with self.kilit:
            for tablo, veri in self.db.execute("SELECT tablo, veri FROM kayit ORDER BY rowid"):
                sonuc[tablo].append(json.loads(veri))
        return sonuc

    def yaz(self, koy=(), sil=()):
        """Bütün değişiklikleri birlikte yazar; biri bile geçersizse hiçbirini yazmaz."""
        for tablo, kayit in koy:
            denetle(tablo, kayit)
        with self.kilit, self.db:
            for tablo, kimlik in sil:
                _gerekli(tablo in TABLOLAR, "Bilinmeyen tablo.")
                self.db.execute("DELETE FROM kayit WHERE tablo=? AND id=?", (tablo, kimlik))
            for tablo, kayit in koy:
                self.db.execute(
                    "INSERT INTO kayit VALUES (?,?,?) "
                    "ON CONFLICT (tablo, id) DO UPDATE SET veri=excluded.veri",
                    (tablo, kayit["id"], json.dumps(kayit, ensure_ascii=False)),
                )
            self._baglari_denetle()

    def _baglari_denetle(self):
        """İşlemlerin gösterdiği kişi ve mallar defterde bulunmalı."""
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

    def yedekle(self, klasor):
        """Günde bir yedek dosyası yazar, son 30 yedeği tutar."""
        veri = self.hepsi()
        if not any(veri.values()):
            return None
        klasor = Path(klasor)
        klasor.mkdir(parents=True, exist_ok=True)
        hedef = klasor / f"cari-defter-yedek-{date.today().isoformat()}.json"
        gecici = hedef.with_suffix(".yaziliyor")
        gecici.write_text(json.dumps({"surum": 1, **veri}, ensure_ascii=False), encoding="utf-8")
        gecici.replace(hedef)
        for eski in sorted(klasor.glob("cari-defter-yedek-????-??-??.json"))[:-YEDEK_SAYISI]:
            eski.unlink()
        return hedef

    def close(self):
        with self.kilit:
            self.db.close()


# ---------- Sunucu ----------

class Sunucu(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, defter, yedek_yeri, port=0):
        super().__init__(("127.0.0.1", port), Istek)
        self.defter = defter
        self.yedek_yeri = str(yedek_yeri)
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

    def do_GET(self):
        url = urlsplit(self.path)
        if not self._izinli(parse_qs(url.query)):
            return self._yanit(403, {"hata": "Programı kendi simgesinden aç."})
        if url.path == "/":
            return self._yanit(200, kaynak("arayuz.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/hepsi":
            return self._yanit(200, {**self.server.defter.hepsi(), "yedekYeri": self.server.yedek_yeri})
        if url.path == "/api/canli":
            return self._canli()
        return self._yanit(404, {"hata": "Bulunamadı."})

    def do_POST(self):
        url = urlsplit(self.path)
        if not self._izinli({}):
            return self._yanit(403, {"hata": "Programı kendi simgesinden aç."})
        if url.path != "/api/yaz":
            return self._yanit(404, {"hata": "Bulunamadı."})
        try:
            boy = int(self.headers.get("Content-Length", 0))
            _gerekli(0 < boy <= EN_BUYUK_ISTEK, "Gönderilen veri çok büyük.")
            istek = json.loads(self.rfile.read(boy))
            koy = [(tablo, kayit) for tablo, kayit in istek.get("koy", [])]
            sil = [(str(tablo), str(kimlik)) for tablo, kimlik in istek.get("sil", [])]
            self.server.defter.yaz(koy, sil)
        except GecersizKayit as hata:
            return self._yanit(400, {"hata": str(hata)})
        except (ValueError, TypeError, AttributeError):
            return self._yanit(400, {"hata": "Gönderilen veri okunamadı."})
        except (sqlite3.Error, OSError):
            return self._yanit(500, {"hata": "Kayıt dosyasına yazılamadı. Diskte yer olduğunu kontrol et."})
        self.server.degisti()
        return self._yanit(200, {"tamam": True})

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


def yedek_dene(defter, klasor):
    try:
        defter.yedekle(klasor)
    except OSError:
        pass  # yedek klasörüne yazılamaması programı durdurmamalı


def calistir(klasor, yedek, pencere=True):
    klasor.mkdir(parents=True, exist_ok=True)
    kilit_dosyasi = klasor / "acik.txt"
    if adres := acik_program(kilit_dosyasi):
        if pencere:
            pencere_ac(adres)
        return
    with closing(Defter(klasor / "cari-defter.db")) as defter:
        yedek_dene(defter, yedek)
        sunucu = Sunucu(defter, yedek)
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
            yedek_dene(defter, yedek)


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
