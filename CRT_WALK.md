# Monday CRT · Walk-forward delapan aset

**Pertahankan SHADOW.** Kombinasi ATR + retest ketat + exit batas Monday rugi 2,9444 USDT setelah biaya. Tujuh aset baru semuanya rugi. Hanya SOL yang positif (+0,0998 USDT, 10 closed). Hasil positif pada sampel audit terdahulu tidak bertahan di periode historis terpisah.

## Perbandingan setelah biaya

| Metrik | Baseline | Kombinasi |
|---|---:|---:|
| Sinyal |412|92|
| Fill |380|87|
| Closed |292|78|
| UNVERIFIED |87|9|
| Masih terbuka di akhir fold |1|0|
| Winner / loss |35 / 257|7 / 71|
| SL / exit batas |272 / 0|14 / 62|
| Fee taker USDT |3,6029|0,9086|
| Funding dibayar bersih USDT |0,0215|0,0148|
| Net USDT |−16,6255|−2,9444|
| Expectancy R/trade |−0,5952|−0,3237|
| Profit factor |0,4002|0,3561|
| Max DD closed USDT |16,6255|3,0111|
| Winner baseline tanpa fill |0|23|

Kombinasi mengalami kerugian lebih kecil pada tujuh dari delapan fold dan memperbaiki expectancy pada enam fold. Hanya fold mulai 24 Maret 2025 yang positif. Pada fold terakhir, kombinasi rugi lebih besar meski jumlah closed separuh baseline. Jumlah SL turun, tetapi 59 dari 62 exit batas tetap rugi. Penurunan jumlah trade berkontribusi pada penurunan rugi nominal. Profit factor juga memburuk.

Pada 63 pasangan simbol dan minggu yang closed di kedua skenario, net baseline −4,1880 dan kombinasi −2,1770 USDT. Ini perbandingan deskriptif dengan sizing masing-masing, bukan isolasi efek exit. Perbedaan proporsi UNVERIFIED (22,9% vs 10,3% dari fill) membatasi perbandingan. Satu posisi LTC baseline belum closed saat fold kelima berakhir. Tidak ada asumsi posisi tersebut impas.

**Tanpa SOL**, baseline menghasilkan −15,9148 USDT dari 255 closed, expectancy −0,6424R dan PF 0,3610. Kombinasi menghasilkan −3,0442 USDT dari 68 closed, expectancy −0,4113R dan PF 0,2265. Hasil belum mendukung aktivasi filter atau early exit.

## Per periode dan aset

B = baseline, K = kombinasi, UNV = UNVERIFIED. Net dalam USDT. Tanggal menunjukkan awal periode uji UTC.

| Awal fold | Closed B / K | Net B | Net K | R/trade B | R/trade K | UNV B / K |
|---|---:|---:|---:|---:|---:|---:|
| 2023-12-25 | 43 / 8 | -3,1175 | -0,3940 | -0,8477 | -0,4953 | 7 / 1 |
| 2024-03-25 | 36 / 6 | -2,4257 | -0,3253 | -0,7541 | -0,4866 | 12 / 1 |
| 2024-06-24 | 36 / 13 | -3,2543 | -0,6023 | -0,9429 | -0,4487 | 12 / 1 |
| 2024-09-23 | 26 / 7 | -1,0791 | -0,2144 | -0,3171 | -0,1258 | 8 / 2 |
| 2024-12-23 | 26 / 5 | -0,8725 | -0,3536 | -0,4015 | -0,7098 | 7 / 1 |
| 2025-03-24 | 45 / 13 | -1,7291 | 0,4352 | -0,2387 | 0,4912 | 17 / 1 |
| 2025-06-23 | 46 / 9 | -2,8025 | -0,1315 | -0,8035 | -0,2236 | 10 / 1 |
| 2025-09-22 | 34 / 17 | -1,3448 | -1,3586 | -0,2905 | -0,7341 | 14 / 1 |

| Aset | Closed B / K | Net B | Net K | R/trade B | R/trade K | UNV B / K |
|---|---:|---:|---:|---:|---:|---:|
| ADAUSDT | 37 / 8 | -2,2425 | -0,0102 | -0,7057 | -0,0655 | 14 / 2 |
| AVAXUSDT | 30 / 9 | -3,2478 | -0,3022 | -1,1006 | -0,3215 | 9 / 1 |
| DOGEUSDT | 36 / 10 | -2,6876 | -0,5247 | -0,8097 | -0,4909 | 15 / 0 |
| DOTUSDT | 36 / 5 | -1,7034 | -0,3382 | -0,3923 | -0,6035 | 7 / 2 |
| LINKUSDT | 35 / 10 | -2,2483 | -0,4517 | -0,5948 | -0,3983 | 14 / 0 |
| LTCUSDT | 48 / 12 | -3,0475 | -0,6424 | -0,7366 | -0,4903 | 8 / 2 |
| SOLUSDT | 37 / 10 | -0,7107 | 0,0998 | -0,2702 | 0,2718 | 10 / 1 |
| XRPUSDT | 33 / 14 | -0,7376 | -0,7747 | -0,1584 | -0,4828 | 10 / 1 |

## Desain pengujian

Hipotesis dibekukan sebelum pengujian. Baseline Monday CRT dibandingkan dengan kombinasi yang sama dari [audit terdahulu](CRT_LOSS_AUDIT.md). Eksekusi kombinasi hanya berlangsung di SQLite in-memory. Aturan di bot tidak berubah.

- **ATR** mensyaratkan jarak quote ke SL minimal satu ATR Wilder 14 pada candle 15m tertutup.
- **Retest ketat** mensyaratkan body 15m searah dan close di separuh candle yang mendukung. Trigger sweep → reclaim 4H → retest 15m dan zona entry asli tetap berlaku.
- **Exit batas** menutup sisa posisi pada proxy quote setelah close 15m di bawah Monday Low untuk LONG atau di atas Monday High untuk SHORT. Veto ambigu dan fill asli didahulukan. SL serta R:R tidak dilonggarkan.

Aset baru XRP, DOGE, ADA, LINK, AVAX, LTC, DOT dan pembanding SOL menggunakan perpetual USD-M Binance. Seluruh periode uji 25 Desember 2023–21 Desember 2025 UTC mendahului studi lama yang mulai 27 Desember 2025. Pemilihan aset dilakukan secara retrospektif berdasarkan ketersediaan historis. Kelompok ini tidak merekonstruksi watchlist VPS atau kontrak delisting. Risiko survivorship bias tetap ada.

Delapan fold bergeser maju 13 minggu per langkah. Setiap Senin awal fold memakai 13 minggu sebelumnya untuk inferensi tick dari presisi close dan pemanasan indikator, lalu menguji 13 minggu berikutnya tanpa penyesuaian parameter. Kalibrasi pertama mulai 25 September 2023. Periode uji tidak saling tumpang tindih. Saldo CROSS 15 USDT direset per aset, fold dan strategi. Hasil digabung untuk perbandingan, tanpa batas modal bersama. Pengujian historis ini tidak mengukur performa prospektif setelah Desember 2026.

## Biaya dan batasan

624 ZIP bulanan dari [arsip Binance](https://data.binance.vision/?prefix=data/futures/um/monthly/) mencakup kline 15m, kline 1m dan fundingRate. SHA-256 diperiksa terhadap checksum sumber. Urutan candle dan kelengkapan settlement diperiksa per aset. [Manifest arsip](CRT_WALK_ARCHIVES.sha256).

- Bid/ask proxy = close 1m ± satu tick. Fill perlu observasi berikutnya. Taker 0,05% dan slippage 0,02% per sisi dengan pembulatan tick. Depth sintetis dan minimum notional 5 USDT. Step kuantitas dan minimum 0,01 mengikuti studi terdahulu. Ini bukan rekonstruksi spesifikasi kontrak historis.
- Funding memakai tarif aktual setiap delapan jam. Notional diproksikan dengan close 1m saat settlement dikalikan kuantitas tersisa sebelum settlement. Posisi baru sesudah settlement tidak dikenai funding tersebut. Pembayaran masuk ke saldo simulasi sehingga memengaruhi sizing selanjutnya. Kolom funding_paid positif berarti biaya bersih, negatif berarti kredit.
- Net, expectancy dan profit factor hanya untuk closed. Net sudah mencakup biaya. UNVERIFIED dilaporkan terpisah tanpa imputasi. DD mengakumulasi P&L closed berdasarkan waktu exit lintas akun independen dengan ID sebagai pemecah seri, tanpa floating P&L. R/trade adalah rata-rata net dibagi risiko awal tiap trade. Winner terlewat menghitung winner baseline tanpa fill pada kombinasi.

## Reproduksi

Dengan virtualenv proyek aktif, jalankan perintah berikut secara lokal. Hasil disimpan di [CSV ringkasan](CRT_WALK.csv) dan [JSONL per fold, aset dan skenario](CRT_WALK.jsonl). VPS tidak memerlukan arsip ini untuk menjalankan bot.

~~~text
python fetch_walk.py
python walk_forward.py
python -m pytest -q
~~~
