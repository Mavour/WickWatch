# Monday CRT · Observasi fase 4

CROSS, menu dan ATR sudah ada pada 6655687. Instal requirements-paper.txt (zona IANA via sistem atau tzdata). Jam sesi adalah asumsi penelitian lokal tiap zona, berlaku setiap hari termasuk weekend. Window [buka,tutup), batas 15 menit. Rentang terakhir yang lengkap per sesi menjadi acuan. Sweep ketat, reclaim saat close 15m kembali melewati batas, kedalaman memakai Wilder 15m sebelum breach. Offset dihitung sampai close bar breach. Confluence searah dari awal candle konfirmasi 4H hingga retest.

Reaksi memakai wick sisi sweep, body absolut, kedalaman dalam harga, displacement bertanda / ATR 4H sebelumnya, posisi close dari low (0–1), volume / rata-rata 20 bar sebelumnya. Engulfing tubuh berlawanan 30m dan breach lalu close kembali di dalam Monday range 1H dihitung sejak awal candle 4H hingga observasi. Breakout adalah close 15m di luar batas, touch berikutnya dibedakan dari close yang bertahan. Tidak ada trigger baru.

RS memakai close 15m persis pada t, t−7D dan t−30D. Return sederhana dalam pp relatif BTCUSDT. Percentile = persentase anggota lain dengan return lebih rendah, seri mendapat setengah bobot. Tanpa pembanding hasil null. Tidak ada imputasi.

Kalender opsional crt_calendar.json adalah cuplikan manual, bukan feed lengkap. Format [jenis, waktu UTC, boleh digunakan mulai UTC, URL resmi]. Pakai Z dan tanggal pengetahuan konservatif, jangan backfill perubahan jadwal. Event makro ±60 menit, NYSE sepanjang tanggal New York. Tidak ada kecocokan berarti UNKNOWN. Binance tetap 24/7. Peringatan deskriptif memakai ATR/close ≥1,5× median 50 sebelumnya, volume <0,5× mean 20 sebelumnya, spread ≥10 bps atau notional salah satu sisi best quote <1000 USDT. BBO bukan seluruh depth.
