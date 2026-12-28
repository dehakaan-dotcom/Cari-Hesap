"""Fatura okuyucu: e-Fatura ve e-Arşiv faturalarını PDF, XML ya da ZIP dosyasından okur.

Bütün iş bu bilgisayarda yapılır, dosya hiçbir yere gönderilmez. PDF'ten okunan
tutarlar birbiriyle karşılaştırılır; tutmayan her şey "uyari" listesine yazılır,
böylece program emin olmadığı faturayı kullanıcıya sormadan kaydetmez.
"""
import io
import re
import threading
import zipfile
from collections import namedtuple
from pathlib import PurePath
from xml.etree import ElementTree

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

EN_COK_SAYFA = 200
EN_COK_DOSYA = 500
EN_BUYUK_ACILMIS = 200 * 1024 * 1024
PDF_KILIDI = threading.Lock()  # pdfium aynı anda tek işi kaldırır


class OkunamayanFatura(ValueError):
    """Dosya açılamadı ya da içinde okunabilir bir fatura yok."""


# ---------- Yazı ve sayı ----------

_SADE = str.maketrans("ıİşŞğĞüÜöÖçÇâÂîÎûÛ", "iissgguuooccaaiiuu")


def sade(metin):
    """Büyük küçük harf ve Türkçe harf farkını kaldırır; uzunluk değişmez."""
    return "".join(h.lower() if len(h.lower()) == 1 else h for h in metin.translate(_SADE))


def sayi_adaylari(metin):
    """"1.250" hem 1250 hem 1,25 olabilir; olası bütün değerleri, en olasısı başta verir."""
    m = metin.strip().replace(" ", "")
    eksi, m = m.startswith("-"), m.lstrip("-")
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", m):
        return []
    ayrac = [h for h in m if h in ".,"]
    if not ayrac:
        sonuc = [float(m)]
    elif len(set(ayrac)) == 2:
        ondalik = ayrac[-1]
        sonuc = [float(m.replace("," if ondalik == "." else ".", "").replace(ondalik, "."))]
    elif len(ayrac) > 1:
        sonuc = [float(m.replace(ayrac[0], ""))]
    else:
        ondalikli, tam = float(m.replace(",", ".")), float(m.replace(ayrac[0], ""))
        uclu = re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", m)
        sonuc = [ondalikli] if not uclu else [tam, ondalikli] if ayrac[0] == "." else [ondalikli, tam]
    return [-s if eksi else s for s in sonuc]


def sayi(metin):
    adaylar = sayi_adaylari(metin)
    return adaylar[0] if adaylar else None


SAYI = r"-?\d+(?:[.,]\d+)*"
PARA = re.compile(rf"(?<![\w.,%])({SAYI})(?![\w.,]*\w)")

BIRIMLER = {
    "adet": "adet ad ade c62 niu ea pcs", "gram": "gram gr g grm", "kg": "kg kgm kilogram kilo", "ton": "ton tne",
    "litre": "litre lt l ltr", "metre": "metre mt m mtr", "m²": "m2 m² metrekare mtk", "m³": "m3 m³ metrekup mtq",
    "cm": "cm cmt santimetre", "ml": "ml mlt mililitre", "paket": "paket pk pa", "kutu": "kutu bx", "koli": "koli ct karton",
    "torba": "torba bg", "palet": "palet pf", "çift": "cift pr", "set": "set takim", "düzine": "duzine dzn", "top": "top rulo ro",
    "saat": "saat hur", "gün": "gun day", "ay": "ay mon", "yıl": "yil ann", "kWh": "kwh",
}
_BIRIM = {kod: ad for ad, kodlar in BIRIMLER.items() for kod in kodlar.split()}


def birim_bul(metin):
    m = sade(metin).strip(" .()")
    return _BIRIM.get(m) or _BIRIM.get(m.split("(")[0].strip()) or (metin.strip()[:20].lower() if m else "adet")


HIZMET = re.compile(r"\b(hizmet|iscilik|kargo|nakliye|navlun|kira|kiralama|danismanlik|abonelik|komisyon|montaj|bakim|onarim|"
                    r"servis|elektrik tuketim|dogalgaz|internet|telefon|sigorta|reklam|konaklama|muhasebe|musavirlik|aidat)", re.I)
MADEN = re.compile(r"\bayar\b|\baltin\b|\bgumus\b|\bplatin\b|\b(?:8|14|18|21|22|24)\s?k\b")
GRAM = re.compile(r"\(?\b(\d+(?:[.,]\d+)?)\s*(?:gram|gr|g)\b\.?\)?")


def _kisa(n):
    return f"{n:.3f}".rstrip("0").rstrip(".").replace(".", ",")


def mali_duzenle(satir):
    """Altın ve gümüş gramla sayılır; hizmet stokta sayılmaz."""
    ad = sade(satir["ad"])
    satir["takip"] = not HIZMET.search(ad)
    gram = GRAM.search(ad)
    if gram and MADEN.search(ad) and satir["birim"] == "adet":
        agirlik = sayi_adaylari(gram[1])[-1]
        if agirlik > 0:
            adet, tutar = satir["miktar"], satir["miktar"] * satir["fiyat"]
            satir["miktar"] = round(adet * agirlik, 3)
            satir["birim"] = "gram"
            satir["fiyat"] = birim_fiyat(tutar, satir["miktar"])
            satir["ad"] = re.sub(r"\s+", " ", satir["ad"][:gram.start()] + satir["ad"][gram.end():]).strip(" -,/") or satir["ad"]
            if adet != 1:
                satir["soru"] = f"{_kisa(adet)} adet, tanesi {_kisa(agirlik)} gram sayıldı. Doğru mu?"
    return satir


def birim_fiyat(tutar, miktar):
    """Miktarla çarpılınca kuruşu kuruşuna aynı tutarı veren birim fiyat."""
    for basamak in (2, 4, 6, 8):
        f = round(tutar / miktar, basamak)
        if round(f * miktar + 1e-9, 2) == round(tutar + 1e-9, 2):
            return f
    return tutar / miktar


# ---------- PDF: harflerden hücrelere ----------

Hucre = namedtuple("Hucre", "sol ust sag alt yazi sade satir")
Cizgi = namedtuple("Cizgi", "yer bas son")


def _harfler(sayfa):
    """Harfleri, sol üst köşe (0,0) olacak biçimde kutularıyla verir."""
    yazi = sayfa.get_textpage()
    boy = sayfa.get_height()
    try:
        for n in range(yazi.count_chars()):
            harf = chr(pdfium_c.FPDFText_GetUnicode(yazi, n) or 32)
            if harf.isspace() or not harf.isprintable():
                yield None
                continue
            sol, alt, sag, ust = yazi.get_charbox(n, loose=True)
            yield harf, sol, boy - ust, sag, boy - alt
    finally:
        yazi.close()


def _cizgiler(sayfa):
    dik, yatay = [], []
    boy = sayfa.get_height()
    for nesne in sayfa.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_PATH], max_depth=8):
        sol, alt, sag, ust = nesne.get_bounds()
        ust, alt = boy - ust, boy - alt
        en, yukseklik = sag - sol, alt - ust
        if en < 3 and yukseklik > 5:
            dik.append(Cizgi((sol + sag) / 2, ust, alt))
        elif yukseklik < 3 and en > 5:
            yatay.append(Cizgi((ust + alt) / 2, sol, sag))
        elif en > 5 and yukseklik > 5:
            dik += [Cizgi(sol, ust, alt), Cizgi(sag, ust, alt)]
            yatay += [Cizgi(ust, sol, sag), Cizgi(alt, sol, sag)]
    return dik, yatay


def _kelimeler(sayfa):
    kelime = None
    for h in _harfler(sayfa):
        if h and kelime:
            harf, sol, ust, sag, alt = h
            boy = kelime[3] - kelime[1]
            if abs((ust + alt) - (kelime[1] + kelime[3])) < boy * .6 and -boy < sol - kelime[2] < boy * .25:
                kelime[2], kelime[4] = max(kelime[2], sag), kelime[4] + harf
                continue
        if kelime:
            yield kelime
        kelime = [h[1], h[2], h[3], h[4], h[0]] if h else None
    if kelime:
        yield kelime


def _hucreler(sayfa):
    """Aynı satırda yan yana duran kelimeleri, araya çizgi ya da boşluk girene kadar birleştirir."""
    dik, yatay = _cizgiler(sayfa)
    satirlar = []
    for k in sorted(_kelimeler(sayfa), key=lambda k: k[1] + k[3]):
        orta = (k[1] + k[3]) / 2
        if satirlar and abs(satirlar[-1][0] - orta) < (k[3] - k[1]) * .4:
            satirlar[-1][1].append(k)
        else:
            satirlar.append([orta, [k]])
    sonuc = []
    for no, (orta, kelimeler) in enumerate(satirlar):
        onceki = None
        for k in sorted(kelimeler):
            if onceki:
                bosluk = k[0] - onceki[2]
                ayri = any(onceki[2] - 1.5 <= c.yer <= k[0] + 1.5 and c.bas <= orta <= c.son for c in dik)
                if bosluk < (k[3] - k[1]) * .62 and not ayri:
                    onceki[2], onceki[4] = k[2], onceki[4] + " " + k[4]
                    continue
                sonuc.append(Hucre(*onceki, sade(onceki[4]), no))
            onceki = list(k)
        sonuc.append(Hucre(*onceki, sade(onceki[4]), no))
    return _kutulari_birlestir(sonuc, dik, yatay), dik, yatay


def _kutu(h, dik, yatay):
    """Yazıyı dört yandan saran en yakın tablo çizgileri."""
    x, y = (h.sol + h.sag) / 2, (h.ust + h.alt) / 2
    d = [c.yer for c in dik if c.bas - 1 <= y <= c.son + 1]
    e = [c.yer for c in yatay if c.bas - 1 <= x <= c.son + 1]
    sol, sag = max((c for c in d if c <= x), default=None), min((c for c in d if c > x), default=None)
    ust, alt = max((c for c in e if c <= y), default=None), min((c for c in e if c > y), default=None)
    if None in (sol, sag, ust, alt) or alt - ust > 130:
        return None
    return round(sol), round(ust), round(sag), round(alt)


def _kutulari_birlestir(hucreler, dik, yatay):
    """Tablo kutusunda alt satıra taşan yazıyı tek hücre yapar, satırları yeniden numaralar."""
    kutular, sonuc = {}, []
    for h in hucreler:
        k = _kutu(h, dik, yatay)
        if k:
            kutular.setdefault(k, []).append(h)
        else:
            sonuc.append(h)
    for (_, ust, _, alt), l in kutular.items():
        if any(VKN_ETIKET.search(h.sade) or SAYIN.search(h.sade) for h in l):  # kişi bilgisi satır satır okunur
            sonuc += l
            continue
        l.sort(key=lambda h: (h.satir, h.sol))
        orta, yarim = (ust + alt) / 2, (l[0].alt - l[0].ust) / 2
        yazi = " ".join(h.yazi for h in l)
        sonuc.append(Hucre(min(h.sol for h in l), orta - yarim, max(h.sag for h in l), orta + yarim, yazi, sade(yazi), 0))
    sonuc.sort(key=lambda h: h.ust + h.alt)
    satir, onceki = -1, None
    for n, h in enumerate(sonuc):
        orta = (h.ust + h.alt) / 2
        if onceki is None or orta - onceki > (h.alt - h.ust) * .4:
            satir, onceki = satir + 1, orta
        sonuc[n] = h._replace(satir=satir)
    return sorted(sonuc, key=lambda h: (h.satir, h.sol))


# ---------- PDF: başlık bilgileri ----------

def _komsu(hucreler, h):
    """Etiketin değeri olabilecek hücreler: önce sağındaki, sonra altındaki."""
    sag = sorted(x for x in hucreler if x.satir == h.satir and x.sol >= h.sag - 1)
    alt = [x for x in hucreler if 0 < x.satir - h.satir <= 2 and x.sol < h.sag and x.sag > h.sol and x.ust - h.alt < (h.alt - h.ust) * 1.5]
    return sag[:2] + alt[:1]


def _degerler(hucreler, etiket, deger):
    """Etiketi bulur, değeri aynı hücrede, sağında ya da altında arar."""
    for h in hucreler:
        e = etiket.search(h.sade)
        if not e:
            continue
        if d := deger.search(h.yazi, e.end()):
            yield h, d[1]
            continue
        for x in _komsu(hucreler, h):
            if d := deger.search(x.yazi):
                yield h, d[1]
                break


FATURA_NO = re.compile(r"\b([A-Z0-9]{3}20\d{11})\b")
SERBEST_NO = re.compile(r"\b((?=[\w/-]*\d)[A-Z0-9][A-Z0-9/-]{3,24})\b")
ETTN = re.compile(r"\b([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})\b")
TARIH = re.compile(r"\b(\d{1,2}\s?[-./]\s?\d{1,2}\s?[-./]\s?\d{4}|\d{4}-\d{2}-\d{2})\b")
VKN = re.compile(r"(?<!\d)(\d{10,11})(?!\d)")
VKN_ETIKET = re.compile(r"\b(vkn|tckn|vergi (?:kimlik )?(?:no|numarasi)|t\.?c\.? ?(?:kimlik )?(?:no|numarasi)|tc ?kn|vergi d\w*\s?/\s?no)\b")
SAYIN = re.compile(r"^(sayin|alici|musteri)\b(?: (?:bilgileri|unvani?|firma))?\s*:?")
UNVAN_SONU = re.compile(r"(a\.? ?s\.?|sti\.?|sirketi|ltd\.?|kooperatifi|vakfi|dernegi|mudurlugu|universitesi)$")
UNVAN = re.compile(r"\b(san(ayi)?|tic(aret)?|ltd|limited|sti|sirketi|anonim|a\.? ?s\.?|ve|ins(aat)?|paz(arlama)?|hizmetleri|kooperatifi)\b")
ADRES = re.compile(r"\b(mah(alle(si)?)?|cad(de(si)?)?|sok(ak|agi)?|sk|cd|mh|blv|bulvari?|no\s*:|kapi|tel|fax|faks|web|e-?posta|mail|vergi|"
                   r"vkn|tckn|mersis|ticaret sicil|kat|daire|turkiye)\b|@|www\.|/ ?\w+$")


def _unvan(sutun):
    """Kişi ya da firma adı; uzun unvan alt satıra taşmış olabilir."""
    ad = []
    for h in sutun:
        if ad and (UNVAN_SONU.search(sade(" ".join(ad))) or ADRES.search(h.sade) or not UNVAN.search(h.sade)):
            break
        ad.append(h.yazi)
        if len(ad) == 4:
            break
    return re.sub(r"\s+", " ", " ".join(ad)).strip(" :,-")


def _sutun(hucreler, sol, bas, son):
    return [h for h in hucreler if bas <= h.satir <= son and abs(h.sol - sol) < 25 and re.search(r"[^\W\d_]{2}", h.yazi)]


def _taraflar(hucreler):
    """Faturayı kesen ve alan. Alan taraf "SAYIN" yazısının altındadır."""
    numaralar = [(h, no) for h, no in _degerler(hucreler, VKN_ETIKET, VKN) if "mersis" not in h.sade]
    kesen, alan = {"vkn": "", "ad": ""}, {"vkn": "", "ad": ""}
    sayin = next((h for h in hucreler if SAYIN.search(h.sade)), None)
    if not sayin:
        return kesen, alan
    alttaki = [(abs(h.sol - sayin.sol) * 3 + h.ust - sayin.ust, n) for n, (h, _) in enumerate(numaralar) if h.ust > sayin.ust - 2]
    alici = numaralar[min(alttaki)[1]] if alttaki else None
    if alici and abs(alici[0].sol - sayin.sol) > 120:
        alici = None
    if alici:
        alan["vkn"] = alici[1]
    son = alici[0].satir if alici else sayin.satir + 4
    ayni = sayin.yazi[SAYIN.search(sayin.sade).end():].strip(" :")
    altta = _sutun(hucreler, sayin.sol, sayin.satir + 1, son)
    altta = [h for h in altta if not VKN_ETIKET.search(h.sade)]
    if len(ayni) > 2:
        altta.insert(0, sayin._replace(yazi=ayni, sade=sade(ayni)))
    alan["ad"] = _unvan(altta)

    satici = next(((h, no) for h, no in numaralar if (h, no) != alici and no != alan["vkn"]), None)
    if satici:
        h, kesen["vkn"] = satici
        ustte, yukari = [], h
        for x in reversed(_sutun(hucreler, h.sol, 0, h.satir - 1)):
            if x is sayin or yukari.ust - x.alt > (h.alt - h.ust) * 3:
                break
            ustte.insert(0, x)
            yukari = x
        kesen["ad"] = _unvan([x for x in ustte if not re.fullmatch(r"e-?(fatura|arsiv( fatura)?)|satici.{0,12}|fatura", x.sade)])
    return kesen, alan


def _tarih(metin):
    p = re.split(r"[-./]", metin.replace(" ", ""))
    if len(p[0]) != 4:
        p.reverse()
    yil, ay, gun = map(int, p)
    return f"{yil:04}-{ay:02}-{gun:02}" if 1 <= ay <= 12 and 1 <= gun <= 31 else ""


# ---------- PDF: mal tablosu ----------

def _sutun_turu(b):
    if "dahil" in b:
        return None
    if "kdv" in b:
        return "kdvtutar" if "tutar" in b else "kdv"
    if re.search(r"isk|indirim", b):
        return "iskonto" if "tutar" in b else "iskoran"
    if re.search(r"vergi|tevkifat|otv|matrah", b):
        return None
    if "miktar" in b or b == "adet":
        return "miktar"
    if "fiyat" in b:
        return "fiyat"
    if b in ("birim", "birimi", "olcu birimi"):
        return "birim"
    if re.search(r"tutar|toplam|bedel", b):
        return "tutar"
    if re.search(r"kod|barkod|stok no", b):
        return "kod"
    if re.search(r"^(sira|s\.?|no|#)( ?no\.?)?$", b):
        return "sira"
    if re.search(r"\b(mal|hizmet|urun|aciklama|cins|tanim)", b):
        return "ad"
    return None


TOPLAM_BASI = re.compile(r"toplam tutar|hizmet toplam|toplam iskonto|ara toplam|vergiler dahil|odenecek|hesaplanan|^kdv ?(\(|%|:|toplam|tutari$|$)|^toplam kdv|genel toplam|^yalniz|^toplam\b|mal bedeli")


def _basliklar(hucreler):
    """Tablo başlığını bulur: [(tür, sol, sağ)], başlığın bittiği satır."""
    for h in hucreler:
        if not re.search(r"\bmiktar", h.sade):
            continue
        boy = h.alt - h.ust
        yakin = [x for x in hucreler if x.satir == h.satir]
        for yon in (-1, 1):  # başlık birkaç satıra bölünmüş olabilir
            sinir = h
            for n in range(h.satir + yon, h.satir + 4 * yon, yon):
                l = [x for x in hucreler if x.satir == n]
                if not l or abs(l[0].ust - sinir.ust) > boy * 1.15 or any(re.search(r"\d", x.yazi) for x in l):
                    break
                yakin += l
                sinir = l[0]
        grup = []
        for x in sorted(yakin):
            if grup and x.sol < grup[-1][1] - 1:
                grup[-1][0], grup[-1][1] = min(grup[-1][0], x.sol), max(grup[-1][1], x.sag)
                grup[-1][2].append(x)
            else:
                grup.append([x.sol, x.sag, [x]])
        sutunlar = []
        for sol, sag, l in grup:
            ad = " ".join(x.sade for x in sorted(l, key=lambda x: (x.satir, x.sol)))
            sutunlar.append([_sutun_turu(ad), sol, sag])
        turler = [s[0] for s in sutunlar]
        if "ad" in turler and ("tutar" in turler or "fiyat" in turler):
            for tur in set(turler) - {None}:  # aynı türden iki sütun varsa: tutarda sonuncu, diğerlerinde ilki
                ayni = [s for s in sutunlar if s[0] == tur]
                for s in ayni[:-1] if tur == "tutar" else ayni[1:]:
                    s[0] = None
            return sutunlar, max(x.satir for x in yakin)
    return None


def _sutuna_koy(h, sutunlar, dik):
    """Hücrenin hangi sütunda olduğunu, varsa tablo çizgilerinden, yoksa başlığa yakınlıktan bulur."""
    orta, y = (h.sol + h.sag) / 2, (h.ust + h.alt) / 2
    sinir = [c.yer for c in dik if c.bas <= y <= c.son]
    sol, sag = max((c for c in sinir if c <= orta), default=None), min((c for c in sinir if c > orta), default=None)
    if sol is not None and sag is not None:
        icinde = [s for s in sutunlar if sol - 1 <= (s[1] + s[2]) / 2 <= sag + 1]
        if len(icinde) == 1:
            return icinde[0][0]
    ad = next(n for n, s in enumerate(sutunlar) if s[0] == "ad")
    ad_sol = sutunlar[ad - 1][2] if ad else 0
    ad_sag = sutunlar[ad + 1][1] if ad + 1 < len(sutunlar) else 1e9
    ortusme = lambda s: min(h.sag, s[2]) - max(h.sol, s[1])
    miktar = re.fullmatch(rf"{SAYI}\s*(\S+)", h.yazi)
    yazi_mi = re.search(r"[^\W\d_]{2}", h.yazi) and birim_bul(miktar[1] if miktar else h.yazi) not in BIRIMLER
    if yazi_mi and ad_sol - 2 <= h.sol < ad_sag and (ortusme(sutunlar[ad]) > 0 or not any(ortusme(s) > 0 for s in sutunlar)):
        return "ad"
    return max(sutunlar, key=lambda s: (max(ortusme(s), 0), -abs((s[1] + s[2]) / 2 - orta)))[0]


def _satir_hesapla(d):
    """Bir tablo satırının sayılarını, birbirini doğrulayacak biçimde okur."""
    m = re.match(rf"\s*({SAYI})\s*(.*)", d.get("miktar", ""))
    tutar_yazi = re.search(SAYI, d.get("tutar", ""))
    fiyat_yazi = re.search(SAYI, d.get("fiyat", ""))
    if not m or not (tutar_yazi or fiyat_yazi):
        return None
    miktarlar = sayi_adaylari(m[1])
    tutarlar = sayi_adaylari(tutar_yazi[0]) if tutar_yazi else [None]
    fiyatlar = sayi_adaylari(fiyat_yazi[0]) if fiyat_yazi else [None]
    isk = re.search(SAYI, d.get("iskonto", ""))
    iskonto = sayi(isk[0]) or 0 if isk else 0
    oran = re.search(SAYI, d.get("iskoran", ""))
    oran = sayi(oran[0]) or 0 if oran else 0
    miktar, tutar, uyum = miktarlar[0], tutarlar[0], False
    for q in miktarlar:
        for f in fiyatlar:
            for t in tutarlar:
                if f is None or uyum:
                    continue
                if t is None:
                    miktar, tutar, uyum = q, round(q * f - (iskonto or q * f * oran / 100), 2), True
                # Birim fiyat faturada yuvarlanmış yazılabilir; miktar kadar kuruş payı bırakılır
                elif min(abs(q * f - t), abs(q * f - iskonto - t), abs(q * f * (1 - oran / 100) - t)) <= max(.02, min(q * .006, t * .01)):
                    miktar, tutar, uyum = q, t, True
    if not miktar or miktar <= 0 or tutar is None or tutar < 0:
        return None
    kdv = re.search(SAYI, d.get("kdv", ""))
    kdvtutar = re.search(SAYI, d.get("kdvtutar", ""))
    birim = birim_bul(m[2] or d.get("birim", ""))
    return {"ad": re.sub(r"\s+", " ", d.get("ad", "")).strip() or "Adı okunamadı", "kod": d.get("kod", "").strip()[:40], "miktar": miktar,
            "birim": birim, "tutar": tutar, "kdv": sayi(kdv[0]) if kdv else None, "kdvTutar": sayi(kdvtutar[0]) if kdvtutar else None,
            "uyum": uyum or fiyat_yazi is None}


def _tablo(hucreler, dik, yatay, onceki):
    """Bir sayfadaki mal satırları. Başlık tekrar etmiyorsa önceki sayfanın sütunları kullanılır."""
    bulunan = _basliklar(hucreler)
    sutunlar, bas = bulunan or (onceki, -1)
    if not sutunlar:
        return [], None, 0
    son = next((h.satir for h in hucreler if h.satir > bas and TOPLAM_BASI.search(h.sade)), max((h.satir for h in hucreler), default=0) + 1)
    satirlar = {}
    for h in hucreler:
        if bas < h.satir < son and (tur := _sutuna_koy(h, sutunlar, dik)):
            s = satirlar.setdefault(h.satir, {"y": (h.ust + h.alt) / 2})
            s[tur] = f"{s[tur]} {h.yazi}" if tur in s else h.yazi
    sirali = [satirlar[n] for n in sorted(satirlar)]
    ana = [s for s in sirali if re.search(r"\d", s.get("miktar", "")) and re.search(r"\d", s.get("tutar", s.get("fiyat", "")))]
    if not ana:
        return [], sutunlar, son
    cizgi = [c.yer for c in yatay if c.son - c.bas > 20]
    ayrik = lambda a, b: any(min(a, b) < c < max(a, b) for c in cizgi)
    for s in ana:
        s["parca"] = [(s["y"], s.get("ad", ""))]
    for n, s in enumerate(sirali):
        if s in ana or not s.get("ad"):
            continue
        yakin = [a for a in ana if not ayrik(a["y"], s["y"])]
        if cizgi and len(yakin) == 1:
            hedef = yakin[0]
        else:
            ust, alt = [a for a in ana if a["y"] < s["y"]], [a for a in ana if a["y"] > s["y"]]
            bosluk_ust = s["y"] - sirali[n - 1]["y"] if n else 1e9
            bosluk_alt = sirali[n + 1]["y"] - s["y"] if n + 1 < len(sirali) else 1e9
            hedef = alt[0] if alt and (not ust or bosluk_alt < bosluk_ust * .85) else ust[-1]
            if min(bosluk_ust, bosluk_alt) > 40:
                continue
        hedef["parca"].append((s["y"], s["ad"]))
    for s in ana:
        s["ad"] = " ".join(p for _, p in sorted(s["parca"]) if p)
    return [x for x in map(_satir_hesapla, ana) if x], sutunlar, son


# ---------- PDF: toplamlar ----------

def _toplamlar(hucreler):
    al = lambda kalip: [sayi(d) for _, d in _degerler(hucreler, re.compile(kalip), PARA)]
    t = {"dahil": al(r"vergiler dahil|genel toplam|kdv dahil toplam"), "odenecek": al(r"odenecek (?:toplam )?(?:tutar|miktar)?")}
    kdv = diger = kesinti = tevkifat = 0.0
    kdv_var = False
    for h in hucreler:
        s = h.sade
        kesinti_mi = re.search(r"tevkifat|stopaj", s) and not re.search(r"tabi|matrah|tutari uzerinden", s)
        hesaplanan = re.search(r"^(hesaplanan|toplam)?\s*(\S.*)", s)
        if not hesaplanan or re.search(r"matrah|dahil|haric|tabi|istisna|muaf", s):
            continue
        kdv_mi = re.search(r"^(hesaplanan |toplam )?(kdv|katma deger vergisi|kdv toplami?)\b", s) and "tevkifat" not in s
        diger_mi = not kdv_mi and not kesinti_mi and re.search(r"^hesaplanan (?!kdv)", s)
        if not (kdv_mi or kesinti_mi or diger_mi):
            continue
        # Etiketteki oran ("%20") para sayılmasın diye değer yalnızca sağdaki hücrede aranır
        etiket_sonu = re.search(r"%\s*\d+(?:[.,]\d+)?\s*\)?|\d+(?:[.,]\d+)?\s*%\s*\)?|:", h.yazi)
        ayni = PARA.search(h.yazi, etiket_sonu.end()) if etiket_sonu else None
        yanda = next((d for x in _komsu(hucreler, h)[:1] if x.satir == h.satir and (d := PARA.search(x.yazi))), None)
        d = ayni or yanda
        if not d:
            continue
        deger = abs(sayi(d[1]) or 0)
        if kdv_mi:
            kdv, kdv_var = kdv + deger, True
        elif kesinti_mi:
            kesinti += deger
            tevkifat += deger if "tevkifat" in s else 0
        else:
            diger += deger
    return {"dahil": t["dahil"][-1] if t["dahil"] else None, "odenecek": t["odenecek"][-1] if t["odenecek"] else None,
            "kdv": round(kdv, 2) if kdv_var else None, "diger": round(diger, 2), "kesinti": round(kesinti, 2), "tevkifat": round(tevkifat, 2)}


# ---------- Ortak sonuç ----------

def _yakin(a, b, pay=.05):
    return a is not None and b is not None and abs(a - b) <= pay


def _sonuc(f, satirlar, t):
    """Okunanları karşılaştırır; tutmayan yerleri sade cümleyle yazar."""
    uyari = f.setdefault("uyari", [])
    if not satirlar:
        uyari.append("Faturadaki mallar okunamadı.")
    if not all([s.pop("uyum", True) for s in satirlar]):
        uyari.append("Bir malda miktar ile fiyatın çarpımı tutarı vermiyor.")
    if any(s["ad"] == "Adı okunamadı" for s in satirlar):
        uyari.append("Bir malın adı okunamadı.")
    dahil = t["dahil"] if t["dahil"] is not None else None if t["odenecek"] is None else t["odenecek"] + t["kesinti"]
    odenecek = t["odenecek"] if t["odenecek"] is not None else None if dahil is None else dahil - t["kesinti"]
    satir_toplam = round(sum(s["tutar"] for s in satirlar), 2)
    kdv = t["kdv"]
    if kdv is None:
        satir_kdv = [s.get("kdvTutar") for s in satirlar]
        kdv = round(sum(k or 0 for k in satir_kdv), 2)
    if odenecek is None:
        uyari.append("Ödenecek tutar okunamadı.")
        odenecek = round(satir_toplam + kdv, 2)
    elif satirlar:
        net = round(dahil - kdv - t["diger"], 2)
        # Kuruş yuvarlaması satır başına bir kuruşa kadar fark yaratabilir
        pay = .05 + .01 * len(satirlar)
        if not _yakin(satir_toplam, net, pay):
            if 0 < net < satir_toplam and _yakin(satir_toplam - t.get("iskonto", 0), net, pay):  # faturanın altından düşülen iskonto
                for s in satirlar:
                    s["tutar"] = round(s["tutar"] * net / satir_toplam, 2)
                max(satirlar, key=lambda s: s["tutar"])["tutar"] += round(net - sum(s["tutar"] for s in satirlar), 2)
            else:
                uyari.append("Malların toplamı ile faturanın toplamı birbirini tutmuyor.")
        if not (_yakin(odenecek, dahil, 1) or _yakin(odenecek, dahil - t["kesinti"], 1)):
            uyari.append("Ödenecek tutar, faturanın toplamından farklı.")
    for s in satirlar:
        kdv_tutar, oran = s.pop("kdvTutar", None), s.pop("kdv", None)
        s["fiyat"] = birim_fiyat(s["tutar"], s["miktar"])
        # Altın gibi KDV'si tutarın bir kısmından hesaplanan mallarda gerçek oran kullanılır
        s["kdv"] = round(kdv_tutar / s["tutar"] * 100, 2) if kdv_tutar is not None and s["tutar"] else oran or 0
        if oran and abs(s["kdv"] - oran) < .2:
            s["kdv"] = oran
        mali_duzenle(s)
        s.pop("tutar")
    f.update(satirlar=satirlar, kdv=round(kdv, 2), tevkifat=round(min(t["tevkifat"], kdv), 2), odenecek=round(odenecek, 2))
    if any("soru" in s for s in satirlar):
        uyari.append("Gram hesabını kontrol et.")
    if f["odenecek"] <= 0:
        uyari.append("Ödenecek tutar sıfır görünüyor.")
    if f["doviz"] != "TRY":
        uyari.append(f"Fatura {f['doviz']} ile kesilmiş, program TL tutar. Bu faturayı TL karşılığıyla elle yaz.")
    if not f["no"]:
        uyari.append("Fatura numarası okunamadı.")
    if not f["tarih"]:
        uyari.append("Fatura tarihi okunamadı.")
    if not (f["kesen"]["vkn"] and f["alan"]["vkn"]):
        uyari.append("Tarafların vergi numarası okunamadı.")
    return f


# ---------- PDF ----------

def pdf_oku(icerik):
    with PDF_KILIDI:
        try:
            belge = pdfium.PdfDocument(icerik)
        except pdfium.PdfiumError as hata:
            sifreli = "password" in str(hata).lower()
            raise OkunamayanFatura("PDF şifreli, açılamadı." if sifreli else "PDF bozuk, açılamadı.") from None
        try:
            if len(belge) > EN_COK_SAYFA:
                raise OkunamayanFatura(f"PDF çok uzun. En çok {EN_COK_SAYFA} sayfa okunabilir.")
            sayfalar = []
            for n in range(len(belge)):
                sayfa = belge[n]
                sayfalar.append(_hucreler(sayfa))
                sayfa.close()
        finally:
            belge.close()
    if sum(len(h.yazi) for s in sayfalar for h in s[0]) < 40:
        raise OkunamayanFatura("Bu PDF fotoğraf ya da tarama, içinde okunabilir yazı yok. Faturanın internetten indirilen asıl PDF'ini dene.")
    # Bir PDF'te birden çok fatura olabilir; numara değişince yenisi başlar
    gruplar, son_no = [], None
    for s in sayfalar:
        no = _fatura_no(s[0])
        if not gruplar or no and son_no and no != son_no:
            gruplar.append([])
        son_no = no or son_no if gruplar[-1] else no
        gruplar[-1].append(s)
    return [_faturayi_coz(g) for g in gruplar]


def _fatura_no(hucreler):
    etiket = re.compile(r"\b(fatura|belge) ?(no|numarasi)\b|^no\s*:")
    for kalip in (FATURA_NO, SERBEST_NO):
        for h, no in _degerler(hucreler, etiket, kalip):
            if not re.search(r"irsaliye|siparis|iade", h.sade):
                return no
    return ""


def _faturayi_coz(sayfalar):
    ilk = sayfalar[0][0]
    satirlar, sutunlar, toplam_yeri = [], None, []
    for hucreler, dik, yatay in sayfalar:
        yeni, sutunlar, son = _tablo(hucreler, dik, yatay, sutunlar)
        satirlar += yeni
        toplam_yeri.append([h for h in hucreler if h.satir >= son])
    # Sayfa numaraları karışmasın diye toplamlar sayfa sayfa aranır, dolu olan son sayfa alınır
    adaylar = [_toplamlar(h) for h in toplam_yeri]
    t = next((a for a in reversed(adaylar) if a["odenecek"] is not None or a["dahil"] is not None), adaylar[-1])
    iskonto = [sayi(d) for h in toplam_yeri for _, d in _degerler(h, re.compile(r"toplam iskonto|iskonto toplam|toplam indirim"), PARA)]
    t["iskonto"] = iskonto[-1] if iskonto else 0
    no = _fatura_no(ilk)
    if not no and t["odenecek"] is None and t["dahil"] is None:
        raise OkunamayanFatura("Bu dosya faturaya benzemiyor.")
    kesen, alan = _taraflar(ilk)
    tarih = next((x for kalip in (r"fatura tarihi|duzenleme? tarihi", r"^tarih\b") for _, d in _degerler(ilk, re.compile(kalip), TARIH) if (x := _tarih(d))), "")
    tip = next((sade(d) for _, d in _degerler(ilk, re.compile(r"fatura tipi"), re.compile(r"\b([A-ZÇĞİÖŞÜ]{4,})\b"))), "")
    ettn = next((m[1].lower() for h in ilk if (m := ETTN.search(h.yazi))), "")
    tutar_yazisi = " ".join(h.yazi for s in toplam_yeri for h in s)
    doviz = re.search(r"\d\s?(USD|EUR|GBP|\$|€|£)", tutar_yazisi) if not re.search(r"\d\s?(TL|TRY|₺)", tutar_yazisi) else None
    doviz = {"$": "USD", "€": "EUR", "£": "GBP"}.get(doviz[1], doviz[1]) if doviz else "TRY"
    return _sonuc({"no": no, "ettn": ettn, "tarih": tarih, "iade": tip == "iade", "doviz": doviz, "kesen": kesen, "alan": alan}, satirlar, t)


# ---------- XML (UBL-TR) ----------

def xml_oku(icerik):
    if b"<!DOCTYPE" in icerik[:4096].upper() or b"<!ENTITY" in icerik.upper():
        raise OkunamayanFatura("XML dosyası okunamadı.")
    try:
        kok = ElementTree.fromstring(icerik)
    except (ElementTree.ParseError, ValueError):
        raise OkunamayanFatura("XML dosyası bozuk, açılamadı.") from None
    for e in kok.iter():  # ad alanlarını at
        if isinstance(e.tag, str):
            e.tag = e.tag.rpartition("}")[2]
    fatura = kok if kok.tag == "Invoice" else kok.find(".//Invoice")
    if fatura is None:
        raise OkunamayanFatura("Bu XML dosyası fatura değil.")
    yaz = lambda e, yol: (e.findtext(yol) or "").strip() if e is not None else ""
    para = lambda e, yol: float(yaz(e, yol) or 0)

    def taraf(ad):
        p = fatura.find(f"{ad}/Party")
        if p is None:
            return {"vkn": "", "ad": ""}
        vkn = next((x.text.strip() for x in p.findall("PartyIdentification/ID") if x.get("schemeID") in ("VKN", "TCKN") and x.text), "")
        kisi = f"{yaz(p, 'Person/FirstName')} {yaz(p, 'Person/FamilyName')}".strip()
        return {"vkn": vkn, "ad": re.sub(r"\s+", " ", yaz(p, "PartyName/Name") or kisi)}

    satirlar = []
    try:
        for s in fatura.findall("InvoiceLine"):
            miktar, tutar = para(s, "InvoicedQuantity"), para(s, "LineExtensionAmount")
            if miktar <= 0:
                continue
            kod = s.find("InvoicedQuantity").get("unitCode", "C62")
            alt = [x for x in s.findall("TaxTotal/TaxSubtotal") if yaz(x, "TaxCategory/TaxScheme/TaxTypeCode") == "0015"]
            satirlar.append({"ad": re.sub(r"\s+", " ", yaz(s, "Item/Name")) or "Adı okunamadı", "kod": yaz(s, "Item/SellersItemIdentification/ID")[:40],
                             "miktar": miktar, "birim": birim_bul(kod), "tutar": tutar, "kdv": para(alt[0], "Percent") if alt else 0,
                             "kdvTutar": sum(para(x, "TaxAmount") for x in alt)})
        vergiler = fatura.findall("TaxTotal/TaxSubtotal")
        kdv = sum(para(x, "TaxAmount") for x in vergiler if yaz(x, "TaxCategory/TaxScheme/TaxTypeCode") == "0015")
        t = {"dahil": para(fatura, "LegalMonetaryTotal/TaxInclusiveAmount"), "odenecek": para(fatura, "LegalMonetaryTotal/PayableAmount"), "kdv": round(kdv, 2),
             "diger": round(sum(para(x, "TaxAmount") for x in vergiler) - kdv, 2), "iskonto": para(fatura, "LegalMonetaryTotal/AllowanceTotalAmount"),
             "kesinti": round(sum(para(x, "TaxAmount") for x in fatura.findall("WithholdingTaxTotal")), 2)}
        t["tevkifat"] = t["kesinti"]
    except ValueError:
        raise OkunamayanFatura("XML dosyasındaki tutarlar okunamadı.") from None
    return [_sonuc({"no": yaz(fatura, "ID"), "ettn": yaz(fatura, "UUID").lower(), "tarih": yaz(fatura, "IssueDate")[:10],
                    "iade": yaz(fatura, "InvoiceTypeCode") == "IADE", "doviz": yaz(fatura, "DocumentCurrencyCode") or "TRY",
                    "kesen": taraf("AccountingSupplierParty"), "alan": taraf("AccountingCustomerParty")}, satirlar, t)]


# ---------- Dosya ----------

def dosya_oku(ad, icerik):
    """Dosyadaki bütün faturaları verir. Okunamayan her dosya için {"dosya", "hata"} döner."""
    try:
        if icerik[:4] == b"PK\x03\x04":
            return _zip_oku(ad, icerik)
        if b"%PDF-" in icerik[:1024]:
            faturalar = pdf_oku(icerik)
        elif icerik.lstrip(b"\xef\xbb\xbf \r\n\t")[:1] == b"<" and sade(PurePath(ad).suffix) == ".xml":
            faturalar = xml_oku(icerik)
        else:
            raise OkunamayanFatura("Bu dosya PDF değil. İnternetten indirdiğin fatura PDF'ini seç.")
        return [{"dosya": ad, **f} for f in faturalar]
    except OkunamayanFatura as hata:
        return [{"dosya": ad, "hata": str(hata)}]
    except Exception:  # beklenmedik bir düzen diğer faturaları durdurmasın
        return [{"dosya": ad, "hata": "Bu faturanın düzeni okunamadı. Elle yazabilirsin."}]


def _zip_oku(ad, icerik):
    try:
        with zipfile.ZipFile(io.BytesIO(icerik)) as z:
            dosyalar = [d for d in z.infolist() if sade(PurePath(d.filename).suffix) in (".pdf", ".xml") and not d.is_dir()]
            if len(dosyalar) > EN_COK_DOSYA or sum(d.file_size for d in dosyalar) > EN_BUYUK_ACILMIS:
                raise OkunamayanFatura("ZIP dosyası çok büyük. Faturaları parça parça yükle.")
            # XML kesin bilgidir, aynı faturanın PDF'inden önce okunur
            dosyalar.sort(key=lambda d: sade(d.filename).endswith(".pdf"))
            sonuc = [f for d in dosyalar for f in dosya_oku(PurePath(d.filename).name, z.read(d))]
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
        raise OkunamayanFatura("ZIP dosyası bozuk ya da şifreli.") from None
    if not sonuc:
        raise OkunamayanFatura("ZIP dosyasının içinde fatura yok.")
    return sonuc
