# Order Flow SHADOW

Order Flow mengukur agresi transaksi yang didagangkan pada Binance USD-M. Sumber utama adalah kline 15m tertutup dari feed yang sudah dipakai CRT. Worker memakai basis data audit CRT, satu snapshot per sinyal dan retest. Reconnect memakai pemulihan kline yang sudah ada. Data stale, duplikasi candle, gap, volume kosong atau taker buy tidak valid menghasilkan UNAVAILABLE. Order Flow tidak menambah request, subscription, dependensi, atau penyimpanan raw trade pada VPS.

## Perhitungan

- Taker sell = volume total − taker buy, dalam unit aset dasar. Delta = taker buy − taker sell. Delta ternormalisasi = delta ÷ volume total.
- Sweep dimulai pada breach pertama dari ekskursi yang direclaim dan berakhir pada breach terakhir sebelum konfirmasi. Reclaim merangkum 16 candle yang berakhir pada close 4H. Retest memakai candle 15m yang dipilih CRT. Sweep dan reclaim dapat tumpang tindih.
- CVD fase menjumlahkan delta sejak awal fase. Setup CVD menjumlahkan seluruh delta sejak awal sweep tanpa menghitung candle yang tumpang tindih dua kali.
- Divergence menandai harga membuat ekstrem baru melawan arah setup dengan CVD bergerak searah setup. Sweep dan reclaim membandingkan ekstrem dalam fase. Retest membandingkan ekstrem dengan sweep sampai konfirmasi. Indikasi absorption muncul jika delta melawan setup dan close berada pada separuh range yang mendukung setup. Keduanya adalah indikator berbasis transaksi.
- Skor = rata-rata delta ternormalisasi 4H dan 15m dikali +1 untuk LONG atau −1 untuk SHORT. Sweep, divergence, dan absorption tampil dalam audit sebagai konteks. SHADOW menamai skor ≥+0,10 SUPPORT, ≤−0,10 CONFLICT, selain itu NEUTRAL. Data yang tidak dapat dihitung UNAVAILABLE.
- Telegram menampilkan status dan delta per fase. /setting flow menampilkan hitungan SHADOW kumulatif. /setting flow_mode menerima SHADOW atau OFF.

Referensi [kline Binance](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/market-data/rest-api/Kline-Candlestick-Data) dan [aggTrades Binance](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/market-data/rest-api/Compressed-Aggregate-Trades-List).

## Validasi aggTrades

Runner flow_detail.py membaca ZIP baris demi baris. Buyer maker menandai taker sell. Runner mengabaikan duplikat identik yang bersebelahan dan menolak ID terputus, timestamp mundur, duplikat konflik atau transaksi di luar tanggal. Hasil membandingkan volume taker buy/sell per candle dengan kline. Data ini tidak memodelkan order book atau footprint.

LTCUSDT 11 Maret 2025 UTC. Sebanyak 94 dari 96 candle cocok persis. Perbedaan taker sell sebesar +0,337 LTC dan −0,337 LTC pada candle berakhir 11.45 dan 12.00 UTC. Total harian cocok. Perbedaan bersebelahan konsisten dengan pengelompokan aggTrade di batas candle, tetapi urutan transaksi individual tidak tersedia dari dataset ini.

| Arsip | SHA-256 |
|---|---|
| LTCUSDT-aggTrades-2025-03-11.zip | 08692f0dcf9da298c498dfe81f8edd105e431e368e0ac6e713406195517f915b |
| LTCUSDT-15m-2025-03-11.zip | 2d3173524a4f74b0497bb35028ec3175983f2704978d5776ad91303aaf5e228c |

Ambil arsip dari [Binance Vision](https://data.binance.vision/?prefix=data/futures/um/daily/), lalu tempatkan kedua ZIP dalam folder yang sama.

~~~text
python flow_detail.py LTCUSDT 2025-03-11 .venv/LTCUSDT-aggTrades-2025-03-11.zip
~~~

## Replay historis OOS

Studi memakai 104 minggu dari 25 Desember 2023 sampai 21 Desember 2025 UTC, delapan aset dan delapan fold 13 minggu. Setiap fold memakai 13 minggu sebelumnya untuk kalibrasi. Periode ini pernah dipakai untuk penelitian CRT lain. OOS di sini berarti di luar jendela pelatihan ambang Order Flow, dengan cohort retrospektif.

- Ambang flow per simbol/fold adalah median nilai absolut rata-rata delta ternormalisasi dari 4H dan 15m berikutnya pada data training, dengan batas bawah 0,01. Kalibrasi memakai skala agresi dan tidak mengoptimasi P&L. Ambang dikunci sebelum periode test. Eksperimen flow menahan kandidat selain SUPPORT. ATR mensyaratkan SL ≥1 ATR Wilder 14 pada 15m. Kombinasi mensyaratkan keduanya. Entry, exit, sizing dan biaya sama dengan baseline replay.
- Fee taker 0,05% dan slippage 0,02% per sisi sebelum pembulatan tick. Funding memakai tarif settlement historis dengan close 1m sebagai proxy harga mark. Bid/ask memakai close 1m ± tick dan depth sintetis. P&L dan DD hanya untuk closed. UNVERIFIED dan posisi terbuka di akhir fold ditampilkan terpisah. [Model biaya dan cakupan data](CRT_WALK.md).
- SL terhindarkan menghitung ID baseline dengan exit SL yang ditahan oleh filter. Sebagian exit SL baseline bisa tetap untung setelah TP1. Winner terlewat menghitung ID baseline yang closed positif dan tidak mendapat fill. Hasil jumlah SL tidak mengasumsikan filter memperbaiki trade tersebut.

~~~text
python fetch_walk.py
python flow_replay.py
python -m pytest -q
~~~

### Hasil setelah biaya

| Skenario | Closed | Net USDT | R/trade | PF | Max DD | SL ditahan | Winner terlewat | Fee USDT | Funding bersih | UNV |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| CRT baseline | 292 | -16,6255 | -0,5952 | 0,4002 | 16,6255 | 0 | 0 | 3,6029 | 0,0215 | 87 |
| Order Flow | 58 | -4,0446 | -0,6924 | 0,2940 | 4,2959 | 217 | 27 | 0,6985 | 0,0024 | 10 |
| ATR | 177 | -12,0394 | -0,5859 | 0,3592 | 12,0747 | 111 | 9 | 2,0760 | 0,0074 | 61 |
| Order Flow + ATR | 42 | -3,2208 | -0,6502 | 0,2836 | 3,5820 | 233 | 29 | 0,4885 | -0,0007 | 7 |


Seluruh 64 baseline per aset/fold cocok dengan studi sebelumnya. Rincian sinyal, fill, posisi terbuka, biaya, ambang, dan trade tersedia di [CSV ringkasan](CRT_FLOW.csv) dan [JSONL tiap fold](CRT_FLOW.jsonl). Funding negatif berarti kredit. Baseline punya satu posisi LTC belum closed di akhir fold.

**Pertahankan SHADOW.** Order Flow + ATR mengurangi rugi nominal dengan 42 closed dibanding 292 pada baseline. Expectancy memburuk dari −0,5952R menjadi −0,6502R. Profit factor turun dari 0,4002 ke 0,2836 dan 29 dari 35 winner baseline tidak mendapat fill. Kedua variasi Order Flow hanya positif pada satu dari delapan fold. Belum ada bukti untuk mengaktifkan filter.

## VPS

Ikuti [panduan update PAPER dan PM2](VPS_UPDATE.md). Setelah restart manual, /setting flow menampilkan status dan hitungan audit. Arsip, virtualenv replay, dan aggTrades tidak diperlukan untuk worker.
