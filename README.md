# Cari Hesap

Kime mal sattığını, kimden mal aldığını, kime para verdiğini ve kimin kime ne kadar borcu olduğunu gösteren Windows programı. Muhasebe bilmeyen biri de kullanabilsin diye sade Türkçe yazıldı. Her sektörde kullanılabilir.

![Özet ekranı](docs/ozet.png)

## Neler yapar

- **Fatura yükle (F6):** İnternetten indirilen e-Arşiv ve e-Fatura PDF'lerini okur. Kişiyi, malları, KDV'yi ve ödenecek tutarı doldurur, alış mı satış mı olduğunu vergi numarandan anlar.
- **Aynı fatura iki kez yazılmaz:** Fatura numarasına ve faturayı kesene birlikte bakılır.
- **Her malın kendi birimi:** Altın gram, kumaş metre, eşya adet olarak sayılır.
- **Sektör seçimi:** İnşaat, kuyumculuk, market, giyim, oto tamir, üretim ve hizmet için önerilen birim ve düğme adları değişir.
- **Dört temel işlem:** Mal aldım (F1), Mal sattım (F2), Para verdim (F3), Para aldım (F4). Kaydetmeden önce borcun ne olacağını cümleyle gösterir.
- **Kişiler:** Her kişiyle yapılan bütün alışveriş, ödemeler ve kalan borç tek kartta durur.
- **Mallar:** Kendi mal kodunu yazabilirsin. Elde kalan miktar kendiliğinden hesaplanır, işte kullanılan mal ayrıca düşülür.
- **Hesap dökümü:** Bir kişiyle bütün alışveriş ve ödemeler, firma başlığıyla yazdırılır ya da PDF yapılır.
- **KDV özeti:** Seçilen ayın hesaplanan KDV'si (satışlardan) ve indirilecek KDV'si (alışlardan) Özet sayfasının en üstünde, son 6 ayı tabloda durur. Satışta tevkif edilen KDV hesaplanandan düşülür. Önceki aylardan devreden KDV katılmaz.
- **Özet:** Son 6 ayın para giriş ve çıkışı grafikte görünür, uzun süren alacaklar ayrıca yazılır.
- **Hesabım:** Birden çok hesap ve şirket açılabilir. Her şirketin kişileri, malları ve borçları ayrı dosyada durur. Hesaplarda şifre yoktur.
- **Hızlı arama (Ctrl+K):** Kişi, mal ve fatura numarası tek kutudan bulunur.
- **Fiyat geçmişi:** Bir malın kimden kaça alındığı, kime kaça satıldığı ve fiyatın nasıl değiştiği görünür.
- **KDV ve stopaj:** Alış ve satışta fiyatı KDV hariç mi dahil mi yazacağını seçersin, son seçim hatırlanır. Listelerdeki fiyatların KDV hariç mi dahil mi görüneceği de seçilir. Stopaj isteğe bağlıdır ve KDV hariç tutardan hesaplanır.
- **Excel ve yedek:** İşlemler, mallar ve kişi dökümü Excel'de açılan CSV dosyasına aktarılır. Her gün kendiliğinden yedek alınır.

![Fatura yükleme](docs/fatura.png)

![Hesabım](docs/hesabim.png)

![Hesap dökümü](docs/hesap-dokumu.png)

![Mal kartı](docs/mal-karti.png)

## Fatura nasıl okunur

1. **Fatura yükle** sayfasına PDF'leri bırak. ZIP ve XML dosyaları da olur.
2. İlk seferde program "Bu faturada sen hangisisin?" diye sorar. Faturayı sen kestiysen satış, sana kesildiyse alış yazılır.
3. "Hazır" olanları tek düğmeyle kaydet. "Kontrol et" yazanlarda programın emin olamadığı yer yanında yazar.

- Okunan malların toplamı, KDV ve ödenecek tutar birbirini tutmuyorsa fatura "Hazır" sayılmaz.
- Fatura borcu gösterir, ödendiğini göstermez. Ödendiyse "Ödendi" kutusunu işaretle.
- Fotoğraf ya da tarama olan PDF'ler ve döviz faturaları otomatik okunmaz, elle yazılır.
- Faturalar bilgisayarda okunur, internete gönderilmez.

## Kurulum

Windows 10 ya da 11 yeterlidir, Python kurmak gerekmez.

1. [Releases](../../releases/latest) sayfasını aç ve **CariDefter.exe** dosyasını indir. Depo gizli olduğu için GitHub'a giriş yapmış ve depoya erişim izni almış olmak gerekir.
2. İnen `CariDefter.exe` dosyasına çift tıkla.

Program imzasız olduğu için Windows ilk açılışta uyarı gösterebilir. "Ek bilgi", sonra "Yine de çalıştır" seçilir.

## Kayıtlar nerede durur

| Ne | Nerede |
| --- | --- |
| İlk şirketin kayıtları | `%LOCALAPPDATA%\CariDefter\cari-defter.db` |
| Diğer şirketlerin kayıtları | `%LOCALAPPDATA%\CariDefter\sirketler` |
| Hesap ve şirket listesi | `%LOCALAPPDATA%\CariDefter\hesaplar.json` |
| Günlük yedekler (son 30) | `Belgeler\Cari Defter Yedek` |

Kayıtlar internete gönderilmez. Bilgisayar bozulursa diye yedek klasörünü arada bir USB belleğe de kopyala. Yedek, programdaki **Yedek ve Excel** sayfasından geri yüklenir.

> [!WARNING]
> Kayıt ve yedek dosyalarında kişi adları ve borçlar bulunur. Bu dosyaları depoya ekleme.

## Hesap nasıl yapılır

- Ödenecek para = KDV hariç tutar + KDV − stopaj
- Örnek: 200.000 TL iş, %20 KDV ve %5 stopajla 200.000 + 40.000 − 10.000 = 230.000 TL
- "Bana borçlu olanlar" muhasebede 120 Alıcılar, "Benim borçlu olduklarım" 320 Satıcılar hesabına karşılık gelir.

Program kişisel takip içindir. Resmi defter, e-Defter ya da vergi beyannamesi yerine geçmez.

## Geliştirme

Python 3.12 ya da üstü gerekir. Tek ek kütüphane, PDF okumak için kullanılan pypdfium2'dir.

```
pip install -r requirements.txt  PDF kütüphanesini kurar
python cari_defter.py            programı açar
python -m unittest               testleri çalıştırır
derle.bat                        Windows'ta dist\CariDefter.exe üretir
```

| Dosya | Görevi |
| --- | --- |
| `cari_defter.py` | Veritabanı, denetim, yedek, yerel sunucu ve pencere |
| `fatura_oku.py` | PDF, XML ve ZIP faturaları okur, tutarları karşılaştırır |
| `surum.txt` | .exe dosyasının sürüm bilgisi |
| `arayuz.html` | Ekranlar; borç, stok, KDV ve stopaj hesapları |
| `test_cari_defter.py`, `test_fatura_oku.py` | Kayıt, yedek, erişim ve fatura okuma testleri |
| `ornek-faturalar/` | Testler için uydurma faturalar, içindeki kişi ve firmalar gerçek değildir |
| `.github/workflows/derle.yml` | Her değişiklikte Windows'ta test eder ve .exe üretir, `v1.0.0` gibi bir etikette Releases sayfasına koyar |

Program yalnızca o bilgisayardan erişilen küçük bir sunucu başlatır ve ekranı Microsoft Edge penceresinde açar. Her açılışta yeni bir anahtar üretilir, anahtarı bilmeyen web sayfaları kayıtlara ulaşamaz.
