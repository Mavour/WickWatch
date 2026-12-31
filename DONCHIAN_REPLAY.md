# WickWatch Donchian

Kedua strategi mulai dalam SHADOW untuk BTCUSDT, SOLUSDT, HYPEUSDT, dan METUSDT. Di Telegram, buka /setting → Strategies untuk memilih OFF atau SHADOW. PAPER terkunci untuk Donchian. Monday CRT tetap memakai venue dan jalur eksekusinya sendiri. Mode OFF menghentikan entry baru dari strategi yang dipilih dan posisi yang sudah terbuka tetap dipantau.

Call memakai bid/ask Binance pertama yang lolos validasi dari polling setelah candle ditutup, dalam jendela 60 detik. Donchian 1H hanya mengambil breakout pertama per arah dalam satu rangkaian, dengan target 2R bruto dan timeout 72 jam. Donchian 4H menilai setiap breakout dan keluar pada SL atau close yang melewati channel lawan 10 candle. Kedua strategi memakai SL 1,5 ATR Wilder (14), dibulatkan ke tick, dan menutup kuantitas penuh.

SHADOW memakai satu saldo simulasi $15 bersama kedua Donchian. Simulasi menghormati pause, batas risiko dan margin, batas rugi harian WITA, serta slot satu posisi. Donchian juga memeriksa posisi dan blokir di jurnal Monday CRT sebelum membuka simulasi. Posisi virtual Donchian tidak mengambil slot Monday CRT. Call masuk jurnal SHADOW dan outbox Telegram tersendiri.

## Replay independen sementara

Rentang yang selesai adalah 27 Des 2025–30 Nov 2026 UTC (339 hari), dengan warm-up 30 hari dan pembagian pada 29 Jun 2026. Aturan ditetapkan sebelum menjalankan replay. Tiap strategi diuji mandiri dengan satu saldo bersama keempat aset, lalu keduanya diuji dalam satu saldo. Tiap bagian split dimulai dengan $15. Trade terbuka di batas periode dicatat di equity mark dan dikeluarkan dari statistik closed.

Simulasi memakai risiko 1%, margin maksimum 2,67% equity, CROSS 20–50×, maksimal satu posisi, batas rugi harian WITA 2%, serta fee taker 0,05% per sisi. Sizing menggunakan kerugian pada stop dengan slippage stres. Jika SL dan TP tersentuh di candle 1 menit yang sama, replay memilih SL. Close 4H menghasilkan exit di open menit berikutnya.

Candle 15m dan 1m diverifikasi dengan checksum Binance. Funding menggunakan rate arsip aktual, dengan open kontrak 1m sebagai proksi mark settlement. Harga entry historis memakai open 1m setelah close sebagai proksi bid/ask. Filter provisional memakai snapshot Binance testnet. Snapshot itu mengenakan minimum notional $50 pada BTC, melebihi kapasitas awal $20,025, sehingga BTC tidak mendapat fill dalam run ini.

| Strategi | Slippage | Closed | Net USDT | PF | Max DD closed USDT |
|---|---:|---:|---:|---:|---:|
| Donchian 1H | 0,02% | 447 | +1,5591 | 1,040 | 2,3196 |
| Donchian 1H | 0,05% | 432 | −2,4265 | 0,932 | 3,0816 |
| Donchian 4H | 0,02% | 36 | −0,1771 | 0,951 | 2,3341 |
| Donchian 4H | 0,05% | 36 | −0,2354 | 0,935 | 2,3617 |
| Gabungan | 0,02% | 425 | +5,5559 | 1,141 | 2,5227 |
| Gabungan | 0,05% | 410 | −2,0047 | 0,943 | 3,3673 |

| Aset | 1H base closed / net | 1H stres closed / net | 4H base closed / net | 4H stres closed / net |
|---|---:|---:|---:|---:|
| BTC | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| SOL | 230 / +1,1612 | 225 / −2,1767 | 28 / −1,5672 | 28 / −1,6126 |
| HYPE | 123 / −0,4758 | 126 / −0,2557 | 7 / +1,2174 | 7 / +1,2044 |
| MET | 94 / +0,8737 | 81 / +0,0059 | 1 / +0,1727 | 1 / +0,1727 |

| Strategi | Sebelum split base / stres | Sejak split base / stres | Closed stres sejak split |
|---|---:|---:|---:|
| Donchian 1H | −1,1333 / −2,5077 | +2,1222 / +0,1599 | 222 |
| Donchian 4H | −0,9385 / −0,9766 | +1,9332 / +1,8832 | 20 |
| Gabungan | −0,2619 / −2,5477 | +5,9770 / +0,3329 | 203 |

Replay penuh sampai 26 Des 2026 memerlukan funding mainnet bulan Desember, filter mainnet yang berlaku selama periode, dan data bid/ask historis untuk memverifikasi harga entry. Saat diuji, REST mainnet gagal terhubung dari lingkungan kerja dan Data Vision mengembalikan 404 untuk funding Desember. Binance juga menyatakan arsip publik bookTicker USD-M berakhir 30 Maret 2024. Snapshot exchangeInfo saat ini tidak memberi riwayat perubahan filter. [Arsip bookTicker Binance](https://github.com/binance/binance-public-data/issues/380) · [Riwayat filter](https://github.com/binance/binance-public-data/issues/539)

## Menjalankan replay

Siapkan arsip dari `fetch_annual.py` dan jalankan dari repo. File quotes opsional berisi kolom `symbol,quote_ms,bid,ask,bid_qty,ask_qty` yang diurutkan berdasarkan timestamp exchange. Tanpa file quotes, laporan memakai proksi entry dan menandainya pada output. Output JSONL mencakup fee, funding, expectancy, drawdown closed dan mark, serta penolakan per aset dan strategi.

```bash
python donchian_replay.py --fetch-inputs .venv/donchian-mainnet.json
python donchian_replay.py --manifest .venv/annual.sha256 \
  --inputs .venv/donchian-mainnet.json --quotes .venv/donchian-bbo.csv
```

Untuk run sementara, gunakan snapshot testnet pada `--inputs`, tambahkan `--through-november`, dan sediakan ZIP funding bulanan empat aset beserta `.venv/donchian-funding.sha256`. Snapshot testnet yang dipakai pada laporan ini memiliki tick/step/minimum notional BTC 0,1/0,0001/$50, SOL 0,01/0,01/$5, HYPE 0,001/0,01/$5, dan MET 0,0001/1/$5.

PAPER tetap terkunci. Evaluasi prospektif 60–90 hari mencakup sampel yang memadai per strategi, net positif dengan biaya stres, PF dan drawdown yang sehat, serta kelengkapan data dan delivery. Angka stres /stats SHADOW mengestimasi kenaikan biaya dari fill yang sama. Replay stres menghitung ulang sizing dan urutan entry. LIVE terkunci.
