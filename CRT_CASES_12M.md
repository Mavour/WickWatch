# Bukti per fill · Monday CRT

Semua waktu UTC. Kolom entry memakai waktu fill, bukan waktu call. MFE memakai mark proxy terbaik dari close 1m setelah fill, dibagi risiko awal. SL/ATR dihitung saat sinyal. Net dalam USDT sudah mencakup fee. Detail harga, timestamp dan seluruh fill termasuk enam winner ada di [CSV](CRT_FILL_AUDIT.csv).

## 55 trade rugi

Semua berakhir di SL sebelum TP1. Kolom jalur membedakan retrace dari ≥1R, stop cepat dalam 15 menit tanpa mencapai 1R, dan stop lebih lambat tanpa mencapai 1R. Kolom batas menandai close 15m di luar Monday range sisi entry sebelum SL. Kolom retest memerlukan body searah dan close di separuh candle yang mendukung. Kolom Δ batas membandingkan exit di close yang kehilangan batas dengan P&L asli pada kuantitas tetap. Nilai positif berarti kerugian berkurang.

| Fill UTC | Aset | Menit | SL/ATR | Retest | MFE R | Jalur | Batas | Net | Δ batas |
|---|---|---:|---:|---|---:|---|---|---:|---:|
| 2025-12-28 08:19 | SOL LONG | 597 | 3,05 | ya | 0,61 | <1R lalu SL | lepas | -0,1044 | 0,0610 |
| 2026-01-06 12:07 | SOL SHORT | 126 | 0,89 | tidak | 1,01 | ≥1R lalu SL | — | -0,1053 | — |
| 2026-01-29 20:22 | MET SHORT | 103 | 0,66 | ya | 0,58 | <1R lalu SL | lepas | -0,1028 | 0,0619 |
| 2026-02-11 04:16 | SOL LONG | 8 | 0,76 | tidak | 0,04 | cepat | — | -0,0859 | — |
| 2026-02-15 13:24 | HYPE LONG | 26 | 1,05 | tidak | 0,11 | <1R lalu SL | lepas | -0,1228 | 0,0714 |
| 2026-02-17 20:31 | HYPE LONG | 257 | 1,33 | ya | 1,03 | ≥1R lalu SL | lepas | -0,1341 | 0,1065 |
| 2026-02-25 10:02 | SOL SHORT | 92 | 0,89 | tidak | 0,43 | <1R lalu SL | lepas | -0,0994 | 0,0435 |
| 2026-02-27 11:46 | MET LONG | 60 | 0,34 | tidak | 0,79 | <1R lalu SL | — | -0,0830 | — |
| 2026-03-03 04:31 | MET LONG | 26 | 1,64 | tidak | 0,00 | <1R lalu SL | lepas | -0,1384 | 0,0763 |
| 2026-03-07 21:24 | HYPE LONG | 545 | 0,99 | tidak | 1,71 | ≥1R lalu SL | — | -0,0936 | — |
| 2026-03-10 12:37 | MET SHORT | 148 | 2,88 | ya | 0,88 | <1R lalu SL | lepas | -0,1393 | 0,0709 |
| 2026-03-10 13:04 | SOL SHORT | 111 | 2,25 | ya | 1,77 | ≥1R lalu SL | lepas | -0,1197 | 0,0636 |
| 2026-03-17 12:16 | HYPE SHORT | 517 | 1,33 | ya | 3,42 | ≥1R lalu SL | lepas | -0,1499 | 0,0702 |
| 2026-03-25 08:19 | SOL SHORT | 188 | 2,43 | tidak | 0,10 | <1R lalu SL | lepas | -0,1311 | 0,0552 |
| 2026-04-02 00:16 | SOL LONG | 50 | 0,88 | tidak | 1,06 | ≥1R lalu SL | — | -0,1345 | — |
| 2026-04-07 04:16 | SOL LONG | 120 | 1,48 | tidak | 0,52 | <1R lalu SL | lepas | -0,0927 | 0,0304 |
| 2026-05-07 16:33 | MET SHORT | 14 | 1,20 | tidak | 0,00 | cepat | lepas | -0,1228 | 0,0263 |
| 2026-05-08 00:46 | HYPE SHORT | 435 | 1,12 | ya | 2,05 | ≥1R lalu SL | lepas | -0,0796 | 0,0521 |
| 2026-05-12 10:33 | HYPE LONG | 30 | 0,58 | tidak | 1,07 | ≥1R lalu SL | — | -0,0647 | — |
| 2026-05-13 11:16 | SOL LONG | 68 | 1,04 | tidak | 0,68 | <1R lalu SL | — | -0,0594 | — |
| 2026-06-02 21:02 | MET SHORT | 21 | 0,39 | tidak | 0,48 | <1R lalu SL | — | -0,0963 | — |
| 2026-06-13 01:02 | HYPE LONG | 141 | 0,92 | ya | 0,76 | <1R lalu SL | lepas | -0,1512 | 0,1107 |
| 2026-06-18 11:49 | SOL LONG | 206 | 0,55 | ya | 2,66 | ≥1R lalu SL | — | -0,0628 | — |
| 2026-06-23 05:03 | SOL LONG | 23 | 0,64 | tidak | 0,25 | <1R lalu SL | — | -0,1047 | — |
| 2026-06-23 14:42 | MET LONG | 39 | 0,79 | tidak | 0,37 | <1R lalu SL | lepas | -0,1437 | 0,0533 |
| 2026-07-03 04:40 | MET SHORT | 386 | 0,99 | tidak | 1,27 | ≥1R lalu SL | lepas | -0,1637 | 0,0917 |
| 2026-07-09 12:30 | MET LONG | 1563 | 0,99 | tidak | 2,05 | ≥1R lalu SL | lepas | -0,1361 | 0,0513 |
| 2026-07-21 04:38 | SOL SHORT | 71 | 1,42 | ya | 0,20 | <1R lalu SL | lepas | -0,0829 | 0,0272 |
| 2026-07-28 22:46 | SOL LONG | 6 | 1,05 | tidak | 0,00 | cepat | — | -0,0615 | — |
| 2026-08-04 08:21 | HYPE SHORT | 122 | 1,38 | ya | 0,54 | <1R lalu SL | lepas | -0,1097 | 0,0520 |
| 2026-08-04 15:03 | MET SHORT | 19 | 1,09 | tidak | 0,07 | <1R lalu SL | — | -0,1033 | — |
| 2026-08-04 20:31 | SOL SHORT | 13 | 0,79 | tidak | 0,00 | cepat | — | -0,0738 | — |
| 2026-08-18 08:41 | SOL SHORT | 159 | 1,26 | ya | 0,55 | <1R lalu SL | — | -0,0724 | — |
| 2026-08-27 00:21 | HYPE SHORT | 546 | 1,15 | ya | 2,03 | ≥1R lalu SL | lepas | -0,1261 | 0,0685 |
| 2026-09-05 20:31 | HYPE SHORT | 284 | 2,63 | ya | 0,11 | <1R lalu SL | lepas | -0,1413 | 0,0940 |
| 2026-09-08 04:56 | SOL LONG | 84 | 1,08 | tidak | 0,64 | <1R lalu SL | — | -0,0706 | — |
| 2026-09-08 12:31 | MET LONG | 568 | 1,47 | ya | 2,01 | ≥1R lalu SL | lepas | -0,1493 | 0,0575 |
| 2026-09-15 16:33 | HYPE LONG | 130 | 1,52 | ya | 1,03 | ≥1R lalu SL | lepas | -0,1570 | 0,0823 |
| 2026-09-18 04:16 | SOL SHORT | 3 | 0,92 | tidak | 0,00 | cepat | — | -0,0894 | — |
| 2026-09-25 00:16 | HYPE LONG | 2 | 0,39 | tidak | 0,02 | cepat | — | -0,0459 | — |
| 2026-10-01 07:58 | SOL LONG | 313 | 1,10 | tidak | 1,06 | ≥1R lalu SL | — | -0,0954 | — |
| 2026-10-02 20:18 | HYPE LONG | 27 | 0,71 | tidak | 0,53 | <1R lalu SL | — | -0,0842 | — |
| 2026-10-15 20:55 | SOL LONG | 299 | 1,10 | tidak | 0,76 | <1R lalu SL | lepas | -0,0858 | 0,0300 |
| 2026-10-20 12:16 | MET LONG | 49 | 0,66 | ya | 0,93 | <1R lalu SL | — | -0,0793 | — |
| 2026-10-20 20:16 | SOL SHORT | 59 | 1,30 | tidak | 0,08 | <1R lalu SL | lepas | -0,1052 | 0,0385 |
| 2026-10-20 20:16 | HYPE SHORT | 18 | 0,56 | tidak | 0,03 | <1R lalu SL | — | -0,0636 | — |
| 2026-10-27 08:16 | SOL LONG | 115 | 1,95 | tidak | 0,07 | <1R lalu SL | lepas | -0,0948 | 0,0576 |
| 2026-10-27 16:31 | MET SHORT | 2 | 0,49 | tidak | 0,00 | cepat | — | -0,0969 | — |
| 2026-11-10 21:32 | MET LONG | 78 | 0,83 | tidak | 0,38 | <1R lalu SL | lepas | -0,1087 | 0,0335 |
| 2026-11-17 20:16 | SOL SHORT | 7 | 0,42 | tidak | 0,00 | cepat | — | -0,0725 | — |
| 2026-11-20 04:47 | HYPE LONG | 20 | 0,46 | tidak | 0,37 | <1R lalu SL | — | -0,0745 | — |
| 2026-11-26 06:02 | HYPE LONG | 8 | 0,34 | tidak | 0,56 | cepat | — | -0,0375 | — |
| 2026-12-11 00:40 | MET SHORT | 25 | 1,45 | tidak | 0,00 | <1R lalu SL | lepas | -0,1373 | 0,0464 |
| 2026-12-15 04:16 | HYPE LONG | 33 | 0,42 | tidak | 0,52 | <1R lalu SL | lepas | -0,0935 | 0,0343 |
| 2026-12-23 20:32 | SOL SHORT | 690 | 1,73 | tidak | 1,10 | ≥1R lalu SL | lepas | -0,1253 | 0,0779 |

## 13 exit tanpa konfirmasi quote

Menit sentuh adalah akhir candle 1m pertama yang menyentuh level dalam candle veto 15m. Mark adalah proxy bid untuk LONG atau ask untuk SHORT saat veto. Dua kolom terakhir adalah skenario harga simulasi dalam USDT pada kuantitas tetap. Keduanya tidak mengubah status historis.

| Veto UTC | Aset | Sentuh UTC | Level | Harga level | Ekstrem 15m | Mark | Close saja | Stres SL |
|---|---|---|---|---:|---:|---:|---:|---:|
| 2026-01-01 15:00 | HYPE SHORT | 14:56 | TP2 | 25,246 | 25,195 | 25,311 | 0,3282 | 0,3282 |
| 2026-01-13 08:45 | SOL LONG | 08:45 | TP1 | 141,315 | 141,34 | 141,24 | 0,4241 | 0,4241 |
| 2026-01-22 14:00 | SOL LONG | 13:54 | SL | 129,07 | 129,01 | 129,29 | -0,1305 | -0,1143 |
| 2026-02-17 11:30 | SOL SHORT | 11:26 | TP1 | 84,695 | 84,67 | 85,07 | 0,3624 | 0,3624 |
| 2026-04-16 18:15 | SOL SHORT | 18:03 | SL | 87,12 | 87,19 | 86,8 | -0,0976 | -0,0780 |
| 2026-04-21 17:30 | SOL SHORT | 17:20 | TP1 | 84,73 | 84,65 | 84,99 | 0,0011 | 0,0071 |
| 2026-04-29 17:00 | SOL LONG | 16:52 | SL | 82,9 | 82,9 | 83,05 | -0,1343 | -0,1330 |
| 2026-05-26 14:00 | MET LONG | 13:51 | TP2 | 0,1367 | 0,1367 | 0,1365 | 0,3389 | 0,3389 |
| 2026-07-21 16:30 | HYPE SHORT | 16:25 | TP1 | 61,3895 | 61,386 | 61,489 | 0,3840 | 0,3840 |
| 2026-08-11 06:15 | MET LONG | 06:09 | SL | 0,1553 | 0,1551 | 0,1554 | -0,1595 | -0,1527 |
| 2026-08-11 11:15 | SOL LONG | 11:04 | TP1 | 76,34 | 76,35 | 76,17 | -0,0740 | -0,0672 |
| 2026-10-02 16:30 | MET LONG | 16:28 | SL | 0,3096 | 0,3096 | 0,3099 | -0,0726 | -0,0681 |
| 2026-11-05 01:00 | SOL SHORT | 00:52 | SL | 96,25 | 96,25 | 95,71 | -0,1009 | -0,0892 |
