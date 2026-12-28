# Monday CRT · replay 12 bulan

**Pertahankan SHADOW.** Baseline OOS rugi 1,6685 USDT pada 33 transaksi tertutup. Kombinasi keempat fitur hanya menyisakan lima transaksi. Satu winner SOL menghasilkan +0,5565 USDT, sedangkan empat transaksi lainnya bersama-sama rugi 0,3913 USDT. Belum ada dasar untuk mengaktifkan filter.

## Cakupan dan validasi

- SOLUSDT, HYPEUSDT, METUSDT, BTCUSDT perpetual USD-M, 27 Desember 2025 hingga 26 Desember 2026 UTC inklusif. Tanggal 27 Desember 2026 belum tersedia di arsip saat pengambilan. Keempat aset memiliki 365 hari penuh, masing-masing 525.600 candle 1m dan 35.040 candle 15m ditambah pemanasan 31 hari pada 15m.
- Seluruh 308 ZIP bulanan dan harian lolos pemeriksaan SHA-256 terhadap checksum Binance, CRC dan urutan timestamp. [Manifest](CRT_ARCHIVES_12M.sha256) dan [hasil per simbol, periode, skenario serta trade tertutup](CRT_ABLATION_12M.jsonl).
- Kalibrasi 27 Desember 2025–28 Juni 2026 (184 hari). OOS 29 Juni–26 Desember 2026 (181 hari). Split Senin 00.00 UTC. Saldo direset per periode dan simbol. Pengujian November–Desember sebelumnya tumpang tindih dengan OOS ini, sehingga sebagian data sudah pernah dilihat. Tidak ada optimasi ambang baru.
- Kelompok empat aset ditentukan sejak awal pengujian. Riwayat watchlist VPS sepanjang tahun tidak tersedia. Risiko bias pemilihan aset tetap ada. RS memakai timestamp yang sama untuk aset dan BTC. Kalender tidak dipakai untuk memfilter transaksi.
- [Aturan dan asumsi replay](CRT_CONTEXT.md) tetap berlaku. CROSS 15 USDT per aset, margin maksimum 0,40 USDT, leverage maksimum 50×. Proxy quote dari close 1m ± satu tick, depth sintetis, taker 0,05%, slippage 0,02%, funding nol. Hasil mengukur simulasi setelah fee dan slippage, tanpa biaya funding aktual.
- Baseline dan SHADOW dievaluasi secara independen. Seluruh jurnal sinyal, event, margin, transaksi dan fill identik pada 8 pasangan simbol/periode. Total 86 sinyal, 74 fill, 61 closed dan 13 UNVERIFIED. Transaksi UNVERIFIED dikeluarkan dari metrik hasil. Ketidakpastian urutan sentuhan dalam candle dapat menimbulkan bias. Tidak diasumsikan impas.
- BTC tetap menjadi benchmark. Tidak ada sinyal executable BTC karena proxy step dan minimum kuantitas 0,01 BTC. Harga low minimum 40.797,10 USDT sudah membuat satu step bernilai 407,97 USDT, melebihi maksimum notional 20 USDT. Nol sinyal tidak mengukur kualitas pola BTC. Tidak ada penyesuaian modal, SL, R:R, atau leverage untuk memaksakan fill.

## Hasil out-of-sample

| Skenario | Sinyal | Fill | Closed | SL | Net USDT | R/trade | PF | DD USDT | Winner terlewat | UNVERIFIED |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline |41|38|33|30|−1,6685|−0,585|0,432|2,1917|0|5|
| SHADOW |41|38|33|30|−1,6685|−0,585|0,432|2,1917|0|5|
| ATR |24|22|18|16|−0,7716|−0,433|0,551|1,0978|1|4|
| Session |31|27|25|23|−1,3544|−0,650|0,411|1,6921|1|2|
| Reaction |41|38|33|30|−1,6685|−0,585|0,432|2,1917|0|5|
| Strength |15|15|12|11|−0,4510|−0,658|0,552|0,9140|2|3|
| Session + Reaction |31|27|25|23|−1,3544|−0,650|0,411|1,6921|1|2|
| Keempat fitur |6|6|5|4|+0,1652|+0,075|1,422|0,3913|2|1|

## Hasil kalibrasi

| Skenario | Sinyal | Fill | Closed | SL | Net USDT | R/trade | PF | DD USDT | Winner terlewat | UNVERIFIED |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline |45|36|28|26|−1,8578|−0,744|0,318|1,8578|0|8|
| SHADOW |45|36|28|26|−1,8578|−0,744|0,318|1,8578|0|8|
| ATR |27|23|16|14|−0,6763|−0,324|0,561|1,1046|0|7|
| Session |34|28|20|19|−1,7110|−0,878|0,203|1,7110|1|8|
| Reaction |45|36|28|26|−1,8578|−0,744|0,318|1,8578|0|8|
| Strength |19|12|9|9|−1,0385|−1,092|0,000|1,0385|3|3|
| Session + Reaction |34|28|20|19|−1,7110|−0,878|0,203|1,7110|1|8|
| Keempat fitur |9|7|5|5|−0,6644|−1,017|0,000|0,6644|3|2|

Net menjumlahkan hasil closed akun independen sebelum pembulatan. R/trade adalah rata-rata net dibagi risiko awal tiap trade. PF adalah total profit positif dibagi nilai absolut total loss. DD adalah penurunan maksimum dari puncak kumulatif closed gabungan berdasarkan waktu exit, dengan ID sebagai pemecah seri. Tidak mencakup floating P&L atau pembatasan saldo bersama. SL menghitung exit terakhir karena stop, termasuk setelah TP1. Winner terlewat menghitung winner baseline yang tidak mendapat fill dalam skenario terkait.

## Konsistensi OOS

| Aset | Sinyal baseline | Fill | Closed | SL | Net USDT | R/trade | PF | DD USDT | Net keempat fitur |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| BTC |0|0|0|0|0|—|—|0|0|
| HYPE |12|12|11|10|−0,5437|−0,581|0,418|0,8237|−0,1097|
| MET |12|10|8|8|−0,9745|−1,148|0,000|0,9745|−0,1033|
| SOL |17|16|14|12|−0,1504|−0,267|0,854|0,9043|+0,3782|

| Skenario | 29 Jun–30 Sep closed | Net USDT | 1 Okt–26 Des closed | Net USDT |
|---|---:|---:|---:|---:|
| Baseline / SHADOW / Reaction |16|−1,1932|17|−0,4753|
| ATR |11|−0,6843|7|−0,0873|
| Session / Session + Reaction |13|−0,9222|12|−0,4322|
| Strength |4|−0,3697|8|−0,0813|
| Keempat fitur |3|−0,2959|2|+0,4611|

Periode bagian ditentukan dari waktu exit UTC tanpa reset di Oktober. ATR memperkecil kerugian agregat pada kedua bagian, tetapi hasil SOL memburuk dari −0,1504 menjadi −0,2374 USDT. Reaction tidak menyaring satu pun sinyal. Konfirmasi 1H dapat bertepatan dengan close 4H. Strength mengurangi jumlah trade dan melewatkan dua dari tiga winner OOS.

Dari 69.504 candle aset OOS, 6.483 berada pada ATR rendah, 58.107 normal, dan 4.914 tinggi. Sinyal baseline menurut kondisi ATR masing-masing 2, 38, dan 1. Hanya satu trade closed di ATR tinggi. Belum cukup untuk menilai konsistensi lintas volatilitas.

## Reproduksi lokal

Jalankan dari root proyek dengan virtualenv aktif dan tzdata tersedia. Unduhan memakai [arsip publik Binance USD-M](https://github.com/binance/binance-public-data). Seluruh variasi filter berjalan offline di SQLite in-memory.

~~~text
python fetch_annual.py
python context_replay.py .venv --train 2025-12-27 --test 2026-06-29 --end 2026-12-27
python -m pytest -q
~~~

Lihat [audit seluruh loss, exit UNVERIFIED dan eksperimen perbaikan](CRT_LOSS_AUDIT.md).
