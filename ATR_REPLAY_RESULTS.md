# WickWatch · Validasi ATR PAPER

Arsip Binance USDⓈ-M untuk METUSDT, HYPEUSDT dan SOLUSDT. Kalibrasi 1–13 Desember 2026 UTC. Out-of-sample 14–25 Desember 2026 UTC. Watchlist VPS tidak tersedia lokal. Tidak ada threshold yang dipilih dari hasil test ini.

CRT dan ATR menggunakan candle 15m tertutup serta agregat 4H. Bid/ask proxy berasal dari close 1m ± tick yang diinferensikan dari warm-up. Fill memerlukan observasi berikutnya yang masih valid. Model memakai depth sintetis, minimum notional proxy 5 USDT, fee taker 0,05% dan slippage 0,02%. Funding disetel 0 karena tarif historis belum direkonsiliasi. Setiap simbol memakai saldo simulasi independen 15 USDT dengan CROSS bawaan.

| Periode | ATR SL minimum | Setup | Sinyal | Fill / closed | Stop-out | Win rate | Net USDT | Missed winner |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Kalibrasi | OFF | 3 | 3 | 3 / 3 | 1 | 66,7% | +0,6940 | 0 |
| Kalibrasi | 0,5 / 0,75 / 1,0 | 3 | 3 | 3 / 3 | 1 | 66,7% | +0,6940 | 0 |
| Kalibrasi | 1,5 | 3 | 2 | 2 / 2 | 0 | 100% | +0,8313 | 0 |
| Out-of-sample | OFF | 4 | 4 | 2 / 2 | 2 | 0% | −0,2188 | 0 |
| Out-of-sample | 0,5 | 4 | 3 | 1 / 1 | 1 | 0% | −0,1253 | 0 |
| Out-of-sample | 0,75 / 1,0 / 1,5 | 4 | 2 | 1 / 1 | 1 | 0% | −0,1253 | 0 |

Net menjumlahkan tiga replay independen yang dibulatkan per aset. Drawdown di bawah dihitung per aset pada penutupan trade.

| Periode | Aset | Kebijakan | Closed | Expectancy | Profit factor | Max drawdown USDT |
|---|---|---|---:|---:|---:|---:|
| Kalibrasi | MET | OFF, 0,5, 0,75, 1,0 | 1 | −1,051R | 0 | 0,1373 |
| Kalibrasi | SOL | Semua | 2 | +3,396R | ∞ | 0 |
| Out-of-sample | HYPE | OFF | 1 | −1,284R | 0 | 0,0935 |
| Out-of-sample | SOL | Semua | 1 | −1,065R | 0 | 0,1253 |

Kombinasi lain tidak memiliki posisi closed. ∞ pada SOL kalibrasi berarti sampelnya berisi dua win tanpa gross loss. Missed winner nol pada out-of-sample karena baseline sendiri tidak mempunyai winner. Replay close 15m sebagai proxy quote tidak menghasilkan fill di kedua periode.

Pertahankan **SHADOW**. Semua threshold memblokir stop HYPE yang sama pada out-of-sample. Ambang 0,75 ke atas juga memblokir satu sinyal SOL yang pada baseline tidak terisi. Sampel belum cukup untuk menyimpulkan perbaikan expectancy.

Reproduksi dengan python atr_replay.py --quote-interval 1m. [Arsip publik Binance](https://github.com/binance/binance-public-data)
