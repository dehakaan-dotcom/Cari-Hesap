"""Uydurma örnek faturalarla okuma denemeleri. ornek-faturalar içindeki kişi ve firmalar gerçek değildir."""
import io
import unittest
import zipfile
from pathlib import Path

from fatura_oku import dosya_oku, sayi_adaylari

ORNEK = Path(__file__).parent / "ornek-faturalar"
BEN = "1111111112"


def oku(ad):
    sonuc = dosya_oku(ad, (ORNEK / ad).read_bytes())
    assert len(sonuc) == 1, sonuc
    return sonuc[0]


def mallar(f):
    return [(s["ad"], s["miktar"], s["birim"], s["takip"]) for s in f["satirlar"]]


class FaturaTesti(unittest.TestCase):
    maxDiff = None

    def satir_toplami_tutar(self, f, kesinti=0):
        toplam = sum(round(s["miktar"] * s["fiyat"] + 1e-9, 2) for s in f["satirlar"])
        self.assertAlmostEqual(toplam + f["kdv"] - kesinti, f["odenecek"], places=2)

    def test_farkli_kdv_oranlari_iskonto_ve_birimler(self):
        f = oku("gelen-karisik.pdf")
        self.assertEqual((f["no"], f["tarih"], f["kesen"]["vkn"], f["alan"]["vkn"]), ("ISK2026000001250", "2026-11-03", "2222222223", BEN))
        self.assertEqual(f["kesen"]["ad"], "IŞIK TOPTAN GIDA VE YAPI MALZEMELERİ ANONİM ŞİRKETİ")
        self.assertEqual(mallar(f), [
            ("Çimento 50 kg gri torba", 200, "torba", True),
            ("Ayçiçek yağı 5 litre teneke kutu, koli içi dört adet, raf ömrü uzun", 12, "adet", True),
            ("Kaşar peyniri", 2.75, "kg", True), ("Nakliye hizmeti", 1, "adet", False)])
        self.assertEqual([s["kdv"] for s in f["satirlar"]], [20, 1, 10, 20])
        self.assertEqual((f["kdv"], f["odenecek"], f["uyari"]), (6399.03, 42157.43, []))
        self.satir_toplami_tutar(f)

    def test_altin_gramla_gumus_yuzuk_adetle_sayilir(self):
        f = oku("giden-altin.pdf")
        self.assertEqual((f["kesen"]["vkn"], f["alan"]), (BEN, {"vkn": "10000000146", "ad": "AYŞE ÖRNEK"}))
        self.assertEqual(mallar(f), [("22 Ayar Bilezik", 20, "gram", True), ("Gram altın 24 ayar", 5.25, "gram", True), ("Gümüş yüzük", 3, "adet", True)])
        self.assertEqual((f["kdv"], f["odenecek"], f["uyari"]), (2586.67, 156940, []))
        self.satir_toplami_tutar(f)

    def test_tevkifat_odenecek_tutardan_duser(self):
        f = oku("gelen-tevkifat.pdf")
        self.assertEqual((f["kdv"], f["odenecek"], f["uyari"]), (2000, 10600, []))
        self.assertEqual((f["tevkifat"], oku("gelen-karisik.pdf")["tevkifat"]), (1400, 0))
        self.satir_toplami_tutar(f, kesinti=1400)

    def test_e_arsiv_duzenleri(self):
        f = oku("gelen-farkli-duzen.pdf")
        self.assertEqual((f["no"], f["kesen"]["ad"], f["odenecek"], f["uyari"]), ("MVT2026000000815", "MAVİ TEKSTİL TİC. LTD. ŞTİ.", 38500, []))
        self.assertEqual([(s["miktar"], s["birim"]) for s in f["satirlar"]], [(25, "adet"), (120, "çift"), (37.5, "metre")])
        self.satir_toplami_tutar(f)
        f = oku("giden-e-arsiv-internet.pdf")
        self.assertEqual((f["kesen"]["vkn"], f["alan"], f["odenecek"], f["uyari"]), (BEN, {"vkn": "11111111111", "ad": "MEHMET DENEME"}, 949, []))
        self.assertEqual(mallar(f)[1], ("Kargo bedeli", 1, "adet", False))

    def test_cizgisiz_tablo_ve_binlik_miktar(self):
        f = oku("gelen-kenarliksiz.pdf")
        self.assertEqual(mallar(f), [("Kablosuz kulaklık gürültü engelleyici model siyah renk uzun pil ömürlü", 3, "adet", True),
                                     ("Hızlı şarj cihazı", 10, "adet", True), ("USB kablo 2 metre örgülü dayanıklı tip kırmızı renk seçenekli", 1000, "metre", True)])
        self.assertEqual(f["uyari"], [])

    def test_cok_sayfali_fatura_tek_faturadir(self):
        f = oku("gelen-cok-sayfa.pdf")
        self.assertEqual((len(f["satirlar"]), f["odenecek"], f["uyari"]), (60, 44103, []))
        self.satir_toplami_tutar(f)

    def test_emin_olunmayan_fatura_uyari_verir(self):
        self.assertIn("USD", oku("gelen-dolar.pdf")["uyari"][0])
        self.assertIn("tarama", oku("tarama.pdf")["hata"])
        self.assertIn("hata", dosya_oku("bozuk.pdf", b"%PDF-1.4 bozuk")[0])
        self.assertIn("hata", dosya_oku("resim.png", b"\x89PNG")[0])

    def test_xml_ve_zip(self):
        f = oku("gelen.xml")
        self.assertEqual((f["no"], f["kesen"]["vkn"], f["alan"]["ad"], f["odenecek"], f["uyari"]), ("ISK2026000001600", "2222222223", "AYŞE ÖRNEK", 504, []))
        self.assertEqual(mallar(f), [("Bakır tel", 2.5, "kg", True)])
        kutu = io.BytesIO()
        with zipfile.ZipFile(kutu, "w") as z:
            for ad in ("gelen-karisik.pdf", "gelen.xml"):
                z.write(ORNEK / ad, "klasor/" + ad)
        self.assertEqual([f["no"] for f in dosya_oku("f.zip", kutu.getvalue())], ["ISK2026000001600", "ISK2026000001250"])

    def test_sayi_yazimlari(self):
        for yazi, beklenen in (("1.234,56", 1234.56), ("1,234.56", 1234.56), ("1.250", 1250), ("0,125", .125), ("0.125", .125), ("12,5", 12.5), ("1.234.567", 1234567)):
            self.assertEqual(sayi_adaylari(yazi)[0], beklenen, yazi)


if __name__ == "__main__":
    unittest.main()
