# Cari Hesap

Kime mal sattığını, kimden mal aldığını, kime para verdiğini ve kimin kime ne kadar borcu olduğunu gösteren Windows programı. Muhasebe bilmeyen biri de kullanabilsin diye sade Türkçe yazıldı.

![Özet ekranı](docs/ozet.png)

## Neler yapar

- **Dört temel işlem:** Mal aldım (F1), Mal sattım (F2), Para verdim (F3), Para aldım (F4). Kaydetmeden önce borcun ne olacağını cümleyle gösterir.
- **Kişiler:** Her kişiyle yapılan bütün alışveriş, ödemeler ve kalan borç tek kartta durur.
- **Mallar:** Kendi mal kodunu yazabilirsin. Elde kalan miktar kendiliğinden hesaplanır, şantiyede kullanılan mal ayrıca düşülür.
- **Fiyat geçmişi:** Bir malın kimden kaça alındığı, kime kaça satıldığı ve fiyatın nasıl değiştiği görünür.
- **KDV ve stopaj:** Fiyat KDV hariç ya da dahil yazılabilir. Stopaj isteğe bağlıdır ve KDV hariç tutardan hesaplanır.
- **Excel ve yedek:** İşlemler, mallar ve kişi dökümü Excel'de açılan CSV dosyasına aktarılır. Her gün kendiliğinden yedek alınır.

![Mal kartı](docs/mal-karti.png)

## Kurulum

Windows 10 ya da 11 yeterlidir, Python kurmak gerekmez.

1. [Releases](../../releases/latest) sayfasını aç ve **CariDefter.exe** dosyasını indir. Depo gizli olduğu için GitHub'a giriş yapmış ve depoya erişim izni almış olmak gerekir.
2. İnen `CariDefter.exe` dosyasına çift tıkla.

Program imzasız olduğu için Windows ilk açılışta uyarı gösterebilir. "Ek bilgi", sonra "Yine de çalıştır" seçilir.

## Kayıtlar nerede durur

| Ne | Nerede |
| --- | --- |
| Kayıtlar | `%LOCALAPPDATA%\CariDefter\cari-defter.db` |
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

Python 3.12 ya da üstü yeterlidir, çalıştırmak için ek kütüphane gerekmez.

```
python cari_defter.py            programı açar
python test_cari_defter.py       testleri çalıştırır
derle.bat                        Windows'ta dist\CariDefter.exe üretir
```

| Dosya | Görevi |
| --- | --- |
| `cari_defter.py` | Veritabanı, denetim, yedek, yerel sunucu ve pencere |
| `arayuz.html` | Ekranlar; borç, stok, KDV ve stopaj hesapları |
| `test_cari_defter.py` | Kayıt, yedek ve erişim testleri |
| `.github/workflows/derle.yml` | Her değişiklikte Windows'ta test eder ve .exe üretir, `v1.0.0` gibi bir etikette Releases sayfasına koyar |

Program yalnızca o bilgisayardan erişilen küçük bir sunucu başlatır ve ekranı Microsoft Edge penceresinde açar. Her açılışta yeni bir anahtar üretilir, anahtarı bilmeyen web sayfaları kayıtlara ulaşamaz.
