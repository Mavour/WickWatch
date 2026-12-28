# Monday CRT · Observasi fase 4

CROSS, menu dan ATR sudah ada pada 6655687. Instal requirements-paper.txt (zona IANA via sistem atau tzdata). Jam sesi adalah asumsi penelitian lokal tiap zona, berlaku setiap hari termasuk weekend. Window [buka,tutup), batas 15 menit. Rentang terakhir yang lengkap per sesi menjadi acuan. Sweep ketat, reclaim saat close 15m kembali melewati batas, kedalaman memakai Wilder 15m sebelum breach. Offset dihitung sampai close bar breach. Confluence searah dari awal candle konfirmasi 4H hingga retest.

Reaksi memakai wick sisi sweep, body absolut, kedalaman dalam harga, displacement bertanda / ATR 4H sebelumnya, posisi close dari low (0–1), volume / rata-rata 20 bar sebelumnya. Engulfing tubuh berlawanan 30m dan breach lalu close kembali di dalam Monday range 1H dihitung sejak awal candle 4H hingga observasi. Breakout adalah close 15m di luar batas, touch berikutnya dibedakan dari close yang bertahan. Tidak ada trigger baru.

RS memakai close 15m persis pada t, t−7D dan t−30D. Return sederhana dalam pp relatif BTCUSDT. Percentile = persentase anggota lain dengan return lebih rendah, seri mendapat setengah bobot. Tanpa pembanding hasil null. Tidak ada imputasi.

Kalender opsional crt_calendar.json adalah cuplikan manual, bukan feed lengkap. Format [jenis, waktu UTC, boleh digunakan mulai UTC, URL resmi]. Pakai Z dan tanggal pengetahuan konservatif, jangan backfill perubahan jadwal. Event makro ±60 menit, NYSE sepanjang tanggal New York. Tidak ada kecocokan berarti UNKNOWN. Binance tetap 24/7. Peringatan deskriptif memakai ATR/close ≥1,5× median 50 sebelumnya, volume <0,5× mean 20 sebelumnya, spread ≥10 bps atau notional salah satu sisi best quote <1000 USDT. BBO bukan seluruh depth.

Worker split Telegram menambahkan catatan setelah setup lolos validasi dan menyimpan crt_audit per sinyal/retest. /setting → Session Context, Reaction Quality, Relative Strength, News Risk mendukung OFF atau SHADOW. Contoh /setting london_window Europe/London,08:00,16:30. Mode baru tidak mempunyai filter eksekusi. Menu ATR lama tetap terpisah di /setting. Thread publik mengambil endpoint harga 15m tanpa memblokir transaksi. Data tidak lengkap atau belum segar menjadi UNKNOWN.

## Replay lokal

Gunakan Python 3.11+ dan [ZIP harian Binance USD-M](https://github.com/binance/binance-public-data) dengan nama asli SYMBOL-INTERVAL-YYYY-MM-DD.zip dalam satu folder. Untuk pengujian ini, 15m dari 1 Oktober sampai 25 Desember 2026, 1m dari 1 November sampai 25 Desember. Perintah berikut memakai cache lokal yang tidak masuk Git.

~~~text
python context_replay.py .venv
python context_replay.py .venv --train 2026-12-17 --test 2026-12-18 --end 2026-12-19 --membership observed_membership.json
~~~

Tanpa --membership, kelompok riset tetap SOL, HYPE, MET, BTC. Snapshot historis berupa array [epoch detik UTC berlaku, daftar simbol lengkap], urut naik. Sebelum snapshot pertama tidak ada anggota. Pakai snapshot yang benar-benar diketahui saat itu. Label tanggal berlaku sampai snapshot berikutnya. Seluruh simbol memerlukan arsip kontinu termasuk pemanasan 31 hari. Kontrak dengan arsip tidak lengkap menghentikan replay. Jangan menghapus aset delisting untuk meloloskan pengujian.

Pengujian terpisah memakai irisan waktu pengamatan per simbol dari 39 keputusan dry-run lokal pada 18 Desember 2026. MET, HYPE dan SOL diamati selama 73 menit dengan 15 candle aset tertutup dan nol sinyal. Snapshot kosong menandai batas akhir bukti lokal. Tidak tersedia arsip perubahan watchlist VPS. Hasil kelompok tetap rentan bias pemilihan aset.

Simulasi memakai akun CROSS $15 independen per simbol dan periode. Candle tertutup 15m untuk CRT, proxy quote close 1m ± tick dari warm-up, depth sintetis, minimum notional $5, fee taker 0,05%, slippage 0,02%, funding 0. Tidak ada data historis BBO untuk konteks. Jurnal SHADOW harus sama persis dengan baseline pada payload event, sinyal, trades, margin dan fills. Perbedaan menghentikan replay. Ini tidak menguji latensi atau fill bursa.

Hipotesis offline ditetapkan sebelum membandingkan hasil. ATR mensyaratkan jarak SL ≥1 ATR 15m. Session mensyaratkan sweep searah terkonfirmasi. Reaction mensyaratkan engulf 30m atau reclaim 1H (dapat bertepatan dengan close 4H). Strength mensyaratkan RS 7D searah, BTC sebagai benchmark lolos tanpa syarat RS. Kombinasi memakai AND. Replay menguji kandidat pertama yang executable tiap simbol/minggu. Kandidat yang ditahan tidak dicoba ulang minggu itu. Tidak ada threshold yang dioptimalkan.

## Hasil 2026

Kalibrasi 2–29 November UTC. OOS 30 November–25 Desember UTC. [64 hasil per aset, periode dan hipotesis](CRT_ABLATION.jsonl) berisi jumlah setup, sinyal, fill, closed, stop, winner yang terlewat, expectancy R, net USDT, profit factor dan drawdown realized. Tabel menjumlahkan net per aset yang sudah dibulatkan. Expectancy dibobot jumlah closed. DD adalah maksimum drawdown closed satu akun, bukan gabungan portofolio. Winner terlewat berarti baseline positif yang tidak terisi dalam skenario tersebut.

| Hipotesis | Closed kalibrasi | Net kalibrasi | Sinyal OOS | Fill / closed OOS | SL | Winner terlewat | Net OOS | R rata-rata | DD USDT |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline |4|−0,2933|7|5 / 5|3|0|+0,4752|0,678|0,1373|
| SHADOW |4|−0,2933|7|5 / 5|3|0|+0,4752|0,678|0,1373|
| ATR |0|0|5|4 / 4|2|0|+0,5687|1,169|0,1373|
| Session |3|−0,2557|6|4 / 4|2|0|+0,6125|1,111|0,1253|
| Reaction |4|−0,2933|7|5 / 5|3|0|+0,4752|0,678|0,1373|
| Strength |2|−0,1832|2|2 / 2|1|1|+0,4630|1,804|0,0935|
| Session + Reaction |3|−0,2557|6|4 / 4|2|0|+0,6125|1,111|0,1253|
| Keempatnya |0|0|1|1 / 1|0|1|+0,5565|4,891|0|

Satu fill SOL kalibrasi UNVERIFIED dikeluarkan dari P&L closed. Tidak ada sinyal BTC. OOS baseline mencatat PF SOL 6,633 (3 closed), HYPE dan MET 0 (masing-masing 1 closed). PF tak terhingga berarti belum ada loss, dan null berarti tidak ada hasil yang dapat dihitung.

Dari 9.984 candle aset OOS, 517 ber-ATR tinggi, 694 rendah dan 8.773 normal. Ketujuh sinyal OOS terjadi pada ATR normal. Kalibrasi memiliki satu sinyal ATR rendah dan empat normal. Dua winner OOS berasal dari SOL. Session hanya menghindari satu loss MET. Belum ada bukti lintas kondisi volatilitas dan aset yang memadai untuk mengaktifkan filter. Pertahankan SHADOW.

Lihat [replay 12 bulan dan uji konsistensi OOS](CRT_REPLAY_12M.md) untuk perluasan pengujian empat aset.
