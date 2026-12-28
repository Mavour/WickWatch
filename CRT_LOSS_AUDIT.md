# Audit Monday CRT · 27 Desember 2025–26 Desember 2026 UTC

**Tetap SHADOW.** Baseline kehilangan 3,5263 USDT dari 61 transaksi dengan exit terverifikasi. Dari 56 exit SL, 55 rugi dan satu MET masih untung 0,0513 USDT setelah TP1. Ada 13 entry terisi yang bukti exit-nya tidak cukup. Tidak ada perubahan pada worker, aturan CRT, sizing, leverage, SL, R:R, atau pengaturan runtime.

[Bukti 55 loss dan 13 UNVERIFIED](CRT_CASES_12M.md) · [CSV 74 fill termasuk winner](CRT_FILL_AUDIT.csv) · [80 hasil per aset, periode dan skenario](CRT_AUDIT_TRIALS.jsonl) · [Metode replay tahunan](CRT_REPLAY_12M.md)

## Mengapa banyak SL?

1. **Harga sering gagal bergerak cukup jauh setelah retest.** Semua 55 loss terjadi sebelum TP1. Berdasarkan mark close 1m, sembilan kena SL dalam 15 menit, 30 bertahan lebih lama tanpa pernah mencapai +1R, dan 16 sempat mencapai +1R lalu berbalik. Median perjalanan terbaik 0,536R dan waktu ke SL 78 menit. Dari 35 LONG closed, 30 rugi. Dari 26 SHORT closed, 25 rugi. SOL menyumbang 23 loss, HYPE 17, MET 15.
2. **Validasi retest belum mensyaratkan penolakan searah.** Fungsi evaluate menerima sentuhan zona dengan close kembali dalam range Monday. Sebanyak 38 dari 55 loss tidak memenuhi kedua syarat tambahan sekaligus, yakni body 15m searah dan close di separuh candle yang mendukung. Tiga dari enam winner juga gagal memenuhi kombinasi itu. Syarat 1H sebelumnya dapat terpenuhi pada close 4H yang sama sehingga tidak memberi penyaringan independen.
3. **Batas Monday bisa lepas setelah fill.** LOST_BOUNDARY membatalkan calon entry. Ketika posisi sudah terbuka, PaperExecution melanjutkan pengelolaan SL/TP. Pada 30 loss, candle 15m sudah close melewati batas yang dipertahankan sebelum SL, juga pada satu winner parsial. Pada ukuran tetap, exit lebih awal memperbaiki hasil 31 kasus ini. Replay dinamis di bawah tetap rugi saat hanya memakai aturan tersebut.
4. **Jarak stop terhadap volatilitas berpengaruh pada seleksi.** Dari 28 closed dengan jarak quote ke SL di bawah 1 ATR, 27 rugi dengan net −2,2250 USDT. Pada jarak ≥1 ATR, 28 dari 33 rugi dengan net −1,3014. Sebanyak sembilan loss mendapat mark lebih buruk dari SL sebesar >0,25R sebelum tambahan slippage exit. Proxy per menit dapat melewatkan harga yang lebih dekat ke stop. Angka ini tidak membuktikan slippage bursa. Uji ATR melewatkan kandidat, tanpa melebarkan SL.
5. **Fee memperbesar kerugian.** Seluruh 55 loss sudah rugi sebelum fee. Net closed sebelum fee −2,7699 USDT, fee 0,7564 USDT. Harga sudah mencakup proxy spread, pembulatan dan slippage. Funding historis tidak tersedia dalam model ini.

Kategori pada butir pertama saling lepas. Temuan antarbutir saling tumpang tindih. MFE dan MAE memakai selisih mark terhadap entry × kuantitas awal dibagi risiko awal, sebelum biaya exit. Tidak ada pengukuran setelah entry yang dipakai sebagai filter entry.

## 13 UNVERIFIED

Semua berasal dari veto candle tertutup di PaperExecution._advance. Mesin memeriksa ekstrem high/low 15m terhadap SL dan target aktif, namun harga yang dapat diuji hanya proxy bid/ask dari close 1m ± satu tick. Pada 13 kasus, hanya satu sisi tersentuh setelah fill dan mark ketika 15m berakhir sudah berada di antara SL dan target. Tidak ditemukan gap atau candle yang menyentuh kedua sisi pada kasus ini.

| Sentuhan | Jumlah | Interpretasi |
|---|---:|---|
| SL | 6 | Harga berbalik sebelum ada konfirmasi exit pada proxy |
| TP1 | 5 | Pengambilan profit parsial tidak dapat dibuktikan |
| TP2 | 2 | TP1 sudah tercatat, exit sisa posisi belum pasti |

Contoh SOL LONG 13 Januari. High 15m mencapai 141,34 terhadap TP1 141,315 tetapi bid proxy saat pemeriksaan hanya 141,24. Contoh MET LONG 2 Oktober. Low mencapai SL 0,3096 pada menit berakhir 16.28 UTC dan mark pukul 16.30 UTC sudah 0,3099. Harga transaksi terakhir tidak menyediakan bid/ask, depth atau bukti fill pada saat sentuhan.

**Perbaikan audit** menyimpan level aktif, sisi, high/low veto, menit sentuhan pertama setelah fill dan mark terakhir di CSV. Status asli tetap UNVERIFIED. Untuk menyelesaikan ketidakpastian diperlukan rekaman bid/ask dan ukuran yang bertimestamp di sekitar sentuhan, serta laporan fill bila ada order riil. Tanpa bukti itu, dua variasi berikut hanya mengukur sensitivitas.

| Skenario exit, entry dan kuantitas tetap | Kalibrasi n / net USDT | OOS n / net USDT |
|---|---:|---:|
| Baseline terverifikasi | 28 / −1,8578 | 33 / −1,6685 |
| Hanya crossing mark close 1m | 36 / −0,7655 | 38 / −1,6915 |
| Wick SL, TP tetap memerlukan mark | 36 / −0,6768 | 38 / −1,5921 |

Variasi pertama mengabaikan veto wick untuk exit saja. Waktu exit dan P&L seluruh 61 closed cocok persis. Variasi kedua memprioritaskan SL jika wick 1m menyentuh stop, dengan harga terburuk antara mark dan SL ditambah satu tick merugikan, lalu slippage dan fee. Exit lebih dini bisa menghindari pergerakan lanjutan sehingga skenario ini bukan batas bawah. Kedua model memakai bar setelah menit fill, tanpa menyimpulkan urutan transaksi per detik. Tidak ada imputasi ke jurnal. Kedua skenario tetap negatif di OOS.

## Uji perubahan offline

Replay mengulang akun secara dinamis untuk tiap aset dan skenario. Sinyal menggunakan data tertutup saat keputusan. Budget, sizing, biaya, partial TP dan status posisi dihitung ulang. Aturan berikut hanya tersedia di runner audit.

- **Retest** mensyaratkan body 15m searah dan close di atas titik tengah candle untuk LONG atau di bawah untuk SHORT.
- **ATR** mensyaratkan jarak SL dari quote ≥1 ATR Wilder 15m periode 14.
- **TP1** mensyaratkan reward net per unit ke midpoint Monday ≥ risiko net per unit ke stop pada saat call. Ini tidak menyaring satu pun sinyal tambahan.
- **Batas** menutup sisa posisi pada quote proxy setelah close 15m di bawah Monday Low untuk LONG atau di atas Monday High untuk SHORT.
- **Proteksi** aktif setelah pergerakan mark searah ≥1R, lalu exit saat mark kembali ke entry atau melewatinya. Setelah biaya hasil bisa negatif. Exit dan veto asli mendapat prioritas. Tidak ada perubahan SL atau early exit di bot.

### OOS · 29 Juni–26 Desember 2026

| Skenario | Sinyal | Fill | Closed | SL | Net USDT | R/trade | PF | Max DD | Winner terlewat | UNV |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline |41|38|33|30|−1,6685|−0,585|0,432|2,1917|0|5|
| Retest |12|10|10|8|−0,2535|−0,224|0,724|0,7254|1|0|
| ATR |24|22|18|16|−0,7716|−0,433|0,551|1,0978|1|4|
| TP1 |41|38|33|30|−1,6685|−0,585|0,432|2,1917|0|5|
| ATR + retest |10|9|9|7|−0,1742|−0,131|0,792|0,6461|1|0|
| ATR + retest + TP1 |10|9|9|7|−0,1742|−0,131|0,792|0,6461|1|0|
| Batas |41|38|36|15|−0,9771|−0,360|0,565|1,6589|0|2|
| Proteksi |41|38|33|23|−1,3557|−0,559|0,393|1,9853|0|5|
| Retest + batas |12|10|10|2|+0,1281|+0,113|1,239|0,4231|1|0|
| ATR + retest + batas |10|9|9|1|+0,2074|+0,243|1,454|0,3438|1|0|

### Kalibrasi · 27 Desember 2025–28 Juni 2026

| Skenario | Sinyal | Fill | Closed | SL | Net USDT | R/trade | PF | Max DD | Winner terlewat | UNV |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline |45|36|28|26|−1,8578|−0,744|0,318|1,8578|0|8|
| Retest |16|15|11|10|−0,7630|−0,547|0,360|0,9773|2|4|
| ATR |27|23|16|14|−0,6763|−0,324|0,561|1,1046|0|7|
| TP1 |45|36|28|26|−1,8578|−0,744|0,318|1,8578|0|8|
| ATR + retest |12|11|8|7|−0,4472|−0,309|0,489|0,8755|2|3|
| ATR + retest + TP1 |12|11|8|7|−0,4472|−0,309|0,489|0,8755|2|3|
| Batas |46|37|31|11|−1,2073|−0,468|0,423|1,3366|0|6|
| Proteksi |46|37|31|17|−1,7503|−0,615|0,217|1,7503|0|6|
| Retest + batas |16|15|12|2|−0,2484|−0,101|0,633|0,5734|2|3|
| ATR + retest + batas |12|11|9|1|−0,1046|+0,067|0,804|0,5329|2|2|

Max DD dalam USDT dihitung dari akumulasi net closed lintas akun independen berdasarkan waktu exit. R/trade adalah rata-rata P&L dibagi risiko awal masing-masing. Ukuran berbeda dapat menghasilkan R positif dan net dolar negatif. Winner terlewat menghitung winner baseline tanpa fill, bukan winner yang berubah menjadi loss setelah diisi. Proteksi mengubah masing-masing satu winner menjadi loss pada kalibrasi dan OOS. Perubahan saldo atau lama posisi dapat mengubah jumlah entry berikutnya. Kolom alternatif CSV memakai kuantitas baseline tetap sehingga berbeda dari replay dinamis.

## Keputusan

Aturan batas saja menurunkan SL OOS dari 30 ke 15, tetapi ada 18 exit dini yang rugi. Total loss menjadi 33 dari 36 closed. Kombinasi ATR + retest + batas menghasilkan dua winner, enam exit dini rugi dan satu SL. Net HYPE +0,1524, SOL +0,1467, MET −0,0917 USDT. Tanpa winner SOL di Desember hasilnya −0,0675 USDT. BTC tetap tidak mendapat entry dengan proxy minimum kuantitas dan batas margin yang sama.

OOS di sini adalah pembagian waktu studi lama. Hasilnya sudah diketahui saat hipotesis audit dirumuskan. Karena itu hasil ini eksploratif dan belum memvalidasi perubahan untuk PAPER atau LIVE. Pertahankan SHADOW sampai ada periode baru dengan bukti quote memadai. Tidak ada perubahan di VPS.

## Reproduksi

Gunakan cache dan dependensi studi tahunan. Runner pertama memeriksa ulang baseline terhadap hasil tahunan dan menulis jurnal sementara ke .venv. Runner kedua menghasilkan CSV. Tes mengecek prioritas veto, simetri arah, proteksi, stres wick dan rekonsiliasi.

~~~text
python crt_audit.py
python crt_paths.py
python -m pytest -q
~~~
