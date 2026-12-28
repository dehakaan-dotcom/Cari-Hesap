import http.client
import json
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path

from cari_defter import Defter, GecersizKayit, Sunucu

KISI = {"id": "kisi01", "ad": "Yılmaz", "kod": "C001", "acilis": 0}
MAL = {"id": "mal001", "ad": "Çimento", "kod": "CIM-01", "acilis": 5}
ALIS = {"id": "islem1", "tur": "alis", "tarih": "2026-03-03", "cariId": "kisi01", "kdv": 20, "odenen": 0,
        "satirlar": [{"stokId": "mal001", "miktar": 10, "fiyat": 100.5}]}
HEPSI = [("cariler", KISI), ("stoklar", MAL), ("islemler", ALIS)]


class DefterTesti(unittest.TestCase):
    def setUp(self):
        gecici = tempfile.TemporaryDirectory()
        self.addCleanup(gecici.cleanup)
        self.klasor = Path(gecici.name)
        self.defter = Defter(self.klasor / "d.db")
        self.addCleanup(self.defter.close)

    def test_kapanip_acilinca_kayitlar_durur(self):
        self.defter.yaz(HEPSI)
        self.defter.close()
        self.defter = Defter(self.klasor / "d.db")
        self.addCleanup(self.defter.close)
        self.assertEqual(self.defter.hepsi(), {"cariler": [KISI], "stoklar": [MAL], "islemler": [ALIS], "ayarlar": []})

    def test_gecersiz_islem_hicbir_seyi_yazmaz(self):
        for bozuk in ({"tarih": "2026-02-30"}, {"tur": "x"}, {"stopaj": 101}, {"stopaj": "5"}, {"satirlar": []}, {"cariId": "yok000"},
                      {"satirlar": [{"stokId": "yok000", "miktar": 1, "fiyat": 1}]},
                      {"satirlar": [{"stokId": "mal001", "miktar": float("nan"), "fiyat": 1}]}):
            with self.subTest(bozuk), self.assertRaises(GecersizKayit):
                self.defter.yaz(HEPSI[:2] + [("islemler", {**ALIS, **bozuk})])
            self.assertEqual(self.defter.hepsi(), {"cariler": [], "stoklar": [], "islemler": [], "ayarlar": []})

    def test_ayni_fatura_ikinci_kez_yazilmaz(self):
        fatura = {"no": "ABC2026000000001", "kesen": "2222222223", "ettn": ""}
        self.defter.yaz(HEPSI[:2] + [("cariler", {**KISI, "id": "kisi02"}), ("islemler", {**ALIS, "fatura": fatura})])
        for ayni in (fatura, {**fatura, "no": "abc2026000000001"}, {**fatura, "ettn": "yeni"}, {"no": fatura["no"]}):
            with self.subTest(ayni), self.assertRaises(GecersizKayit):
                self.defter.yaz([("islemler", {**ALIS, "id": "islem2", "fatura": ayni})])
        # Başka satıcı aynı numarayı kullanabilir
        self.defter.yaz([("islemler", {**ALIS, "id": "islem2", "cariId": "kisi02", "fatura": {**fatura, "kesen": "3333333334"}})])
        self.defter.yaz([("islemler", {**ALIS, "fatura": fatura, "not": "düzeltildi"})])
        self.assertEqual(len(self.defter.hepsi()["islemler"]), 2)

    def test_islemi_olan_kisi_ve_mal_silinemez(self):
        self.defter.yaz(HEPSI)
        for hedef in (("cariler", "kisi01"), ("stoklar", "mal001")):
            with self.assertRaises(GecersizKayit):
                self.defter.yaz(sil=[hedef])
        self.defter.yaz(sil=[("islemler", "islem1"), ("cariler", "kisi01")])
        self.assertEqual(self.defter.hepsi()["cariler"], [])

    def test_yedek_yazilir_ve_eskiler_temizlenir(self):
        yer = self.klasor / "yedek"
        self.assertIsNone(self.defter.yedekle(yer))
        self.defter.yaz(HEPSI)
        yer.mkdir()
        for gun in range(1, 32):
            (yer / f"cari-defter-yedek-2020-01-{gun:02}.json").write_text("{}")
        hedef = self.defter.yedekle(yer)
        self.assertEqual(json.loads(hedef.read_text(encoding="utf-8"))["islemler"], [ALIS])
        self.assertEqual(len(list(yer.iterdir())), 30)
        self.assertIn(date.today().isoformat(), hedef.name)


class SunucuTesti(unittest.TestCase):
    def setUp(self):
        gecici = tempfile.TemporaryDirectory()
        self.addCleanup(gecici.cleanup)
        self.defter = Defter(Path(gecici.name) / "d.db")
        self.addCleanup(self.defter.close)
        self.sunucu = Sunucu(self.defter, "yedek")
        self.addCleanup(self.sunucu.server_close)
        self.addCleanup(self.sunucu.shutdown)
        threading.Thread(target=self.sunucu.serve_forever, daemon=True).start()

    def iste(self, yontem, yol, govde=None, **baslik):
        b = http.client.HTTPConnection("127.0.0.1", self.sunucu.server_port, timeout=5)
        self.addCleanup(b.close)
        b.request(yontem, yol, govde, baslik)
        y = b.getresponse()
        return y.status, y.read()

    def test_anahtarsiz_ya_da_yabanci_adresle_girilemez(self):
        k = self.sunucu.anahtar
        self.assertEqual(self.iste("GET", "/api/hepsi")[0], 403)
        self.assertEqual(self.iste("GET", f"/api/hepsi?k={k}", Host="kotu.example")[0], 403)
        self.assertEqual(self.iste("POST", f"/api/yaz?k={k}", "{}")[0], 403)
        self.assertEqual(self.iste("GET", f"/?k={k}")[0], 200)

    def test_yazilan_okunur_bozuk_istek_reddedilir(self):
        b = {"X-Anahtar": self.sunucu.anahtar}
        self.assertEqual(self.iste("POST", "/api/yaz", json.dumps({"koy": HEPSI}), **b)[0], 200)
        self.assertEqual(json.loads(self.iste("GET", "/api/hepsi", **b)[1])["cariler"], [KISI])
        for bozuk in ("[]", "x", '{"koy":[1]}', '{"koy":[["cariler",{}]]}'):
            self.assertEqual(self.iste("POST", "/api/yaz", bozuk, **b)[0], 400, bozuk)

    def test_fatura_okunur_ama_kaydedilmez(self):
        pdf = (Path(__file__).parent / "ornek-faturalar" / "gelen-karisik.pdf").read_bytes()
        self.assertEqual(self.iste("POST", "/api/fatura?ad=f.pdf", pdf)[0], 403)
        durum, govde = self.iste("POST", "/api/fatura?ad=f.pdf", pdf, **{"X-Anahtar": self.sunucu.anahtar})
        self.assertEqual((durum, json.loads(govde)[0]["no"]), (200, "ISK2026000001250"))
        self.assertFalse(any(self.defter.hepsi().values()))


if __name__ == "__main__":
    unittest.main()
