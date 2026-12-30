# WickWatch — CRT OOS 12 bulan

Empat fold 13 minggu meliputi 23 Desember 2024 sampai 22 Desember 2025 pada SOLUSDT, XRPUSDT, DOGEUSDT, dan ADAUSDT. Setiap fold mengambil estimasi tick dari 13 minggu sebelumnya. Zona entry, spread, RR, reclaim dan retest tetap memakai aturan yang sama di tiga varian. ATR dan Order Flow tidak memengaruhi keputusan.

Setiap kombinasi strategi dan modal memakai satu saldo bersama untuk empat aset dengan maksimum satu slot entry atau posisi. Saldo dibawa antar-fold. Replay memakai candle 15 menit untuk struktur, candle 1 menit untuk bid/ask dan depth proksi, fee taker 5 bps, slippage keluar 2 bps, stres SL 10 bps saat sizing, funding historis dan minimum notional $5. Step 0,01 dan MMR 0,5% merupakan asumsi. Checksum arsip cocok dengan manifest repo. [Arsip Binance USD-M](https://data.binance.vision/?prefix=data/futures/um/monthly/)

| Strategi | Modal | Sinyal | Fill | Closed | Unverified / open | P&L net | Expectancy | PF | DD closed | Win rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Monday baseline | $15 | 91 | 84 | 61 | 23 / 0 | -2.2484 | -0.4272R | 0.5053 | 2.2484 | 11.5% |
| Monday baseline | $50 | 112 | 105 | 81 | 24 / 0 | -15.0431 | -0.6105R | 0.3550 | 16.9529 | 12.3% |
| Monday multi-setup | $15 | 124 | 115 | 82 | 33 / 0 | -3.4360 | -0.5934R | 0.4115 | 3.4360 | 8.5% |
| Monday multi-setup | $50 | 180 | 163 | 117 | 45 / 1 | -15.1551 | -0.3912R | 0.5304 | 17.0649 | 14.5% |
| Daily CRT | $15 | 166 | 149 | 124 | 25 / 0 | -4.1995 | -0.4375R | 0.5102 | 5.2584 | 16.1% |
| Daily CRT | $50 | 320 | 292 | 234 | 58 / 0 | -30.8218 | -0.4926R | 0.4454 | 34.5674 | 15.8% |

P&L dan drawdown dalam USDT memakai trade closed. Win rate, expectancy, dan PF memakai trade yang sama. Jumlah sinyal mencakup entry yang antre namun gagal fill atau dibatalkan. Urutan TP/SL yang ambigu dicatat sebagai unverified.

## P&L net per fold

| Awal OOS | Akhir OOS | Baseline $15 | Baseline $50 | Multi $15 | Multi $50 | Daily $15 | Daily $50 |
|---|---|---:|---:|---:|---:|---:|---:|
| 2024-12-23 | 2025-03-24 | -0.6885 | -2.2956 | -1.0642 | -4.7068 | -1.5573 | -8.2661 |
| 2025-03-24 | 2025-06-23 | -0.7327 | -4.0908 | -1.1137 | -5.1309 | -0.9774 | -3.7072 |
| 2025-06-23 | 2025-09-22 | -0.3536 | -5.1128 | -0.0146 | -0.6690 | -1.0035 | -12.2652 |
| 2025-09-22 | 2025-12-22 | -0.4735 | -3.5440 | -1.2435 | -4.6484 | -0.6613 | -6.5833 |

## Keputusan

Monday multi-setup dan Daily CRT tetap SHADOW. Keduanya menambah frekuensi, sementara hasil net, gap verifikasi fill, dan ketiadaan validasi forward PAPER/DEMO belum mendukung promosi. LIVE terkunci dalam kode.

Uji lokal memakai mock exchange dan SQLite untuk timeout, restart, partial fill, SL gagal, pembatalan order dan emergency close parsial. Probe feed publik dari workspace gagal pada konektivitas/TLS. Kredensial DEMO tidak tersedia dan hostname VPS gagal di-resolve.

Untuk mereproduksi, jalankan `python fetch_walk.py` jika arsip terverifikasi belum ada, lalu `python crt_portfolio_replay.py --months 12`.
