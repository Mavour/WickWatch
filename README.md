# Monday CRT · Binance USDⓈ-M

Bot alert-only untuk METUSDT, HYPEUSDT, SOLUSDT. Python 3.11+ dengan pustaka standar, SQLite lokal, pytest untuk tes. Tidak ada AI, API key Binance, akses akun, order, atau pengaturan leverage.

## VPS Ubuntu

Contoh untuk user `ubuntu` dan folder `/home/ubuntu/futures/WickWatch`. Gunakan Python 3.11+ dan jam sistem yang sinkron. Tidak perlu mengubah zona waktu VPS. Jika repo privat, gunakan URL SSH dengan kunci baca yang sudah terdaftar di GitHub.

```bash
sudo apt update
sudo apt install -y git python3 python3-venv ca-certificates sqlite3
python3 --version
timedatectl show -p NTPSynchronized
mkdir -p ~/futures
cd ~/futures
git clone https://github.com/Mavour/WickWatch.git WickWatch
cd WickWatch
python3 -m venv .venv
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q
```

Jika sudah pernah clone, masuk ke direktori repo dan gunakan `git pull --ff-only`.

### PM2 dan Telegram

Pilih satu pengelola proses. Jika unit wickwatch.service sudah terpasang, hentikan dengan `sudo systemctl disable --now wickwatch`. Jika PM2 belum tersedia dan Node.js serta npm sudah terpasang, jalankan `npm install -g pm2`. Jalankan PM2 sebagai user ubuntu.

Launcher PM2 langsung mengaktifkan Telegram. Buka chat pribadi bot dan tekan Start, lalu siapkan kredensial di VPS. Jika kredensial kosong atau ID chat pribadi tidak valid, launcher berhenti.

```bash
cd ~/futures/WickWatch
touch .env && chmod 600 .env
nano .env
```

Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID mengikuti .env.example, satu KEY=value per baris tanpa kutip. Gunakan ID chat pribadi berupa angka. Launcher membaca kredensial dan opsi PAPER_ yang tercantum di .env.example saat mulai. Hindari memasukkan token di command line atau konfigurasi PM2.

```bash
pm2 start run-pm2.sh --name wickwatch --interpreter bash
pm2 logs wickwatch --lines 30 --nostream
```

Jika proses wickwatch sudah terdaftar dengan run-pm2.sh, gunakan `pm2 restart wickwatch` sebagai pengganti start. Kirim `/start` di chat pribadi terdaftar setelah bot aktif. Bot memasang menu khusus chat itu.

- `/start` dan `/help` menampilkan menu dan enam tombol pintas.
- `/ping` mengecek respons bot Telegram.
- `/status` menampilkan harga, waktu evaluasi, waktu tutup candle 15m dan alasan keputusan. `/met`, `/hype`, dan `/sol` menampilkan detail aset, kode keputusan dan tautan chart. Saat data valid, posisi di dalam range dinyatakan sebagai persentase lebar range dari low (0%) hingga high (100%). Di luar range, persentase menunjukkan jarak harga terhadap batas yang dilewati.
- `/range` menampilkan low, midpoint dan high Senin yang tersimpan untuk minggu berjalan.

### Watchlist aktif

Perintah hanya diproses dalam chat pribadi bila ID pengirim dan ID chat sama dengan TELEGRAM_CHAT_ID. Kontrak harus terdaftar persis di exchangeInfo Binance USDⓈ-M, TRADING, PERPETUAL, quote USDT dan memiliki PRICE_FILTER.tickSize positif. Batas MAX_ASSETS di config.py adalah 10 total termasuk aset bawaan.

| Perintah | Hasil |
|---|---|
| `/add BTC` atau `/add BTCUSDT` | Aktifkan BTCUSDT dan antrekan evaluasi sekarang. Pengulangan aman. |
| `/coins` | Daftar aktif dan kode terakhir atau DATA PENDING. |
| `/coin BTC` | Detail keputusan, range dan alert terakhir. |
| `/remove BTC` | Hentikan pemantauan dan batalkan pekerjaan BTC. Riwayat tetap tersimpan. |
| `/status` dan `/range` | Ikuti watchlist aktif. Shortcut /met, /hype, /sol hanya untuk aset yang aktif. |

Saat pertama kali menjalankan versi ini, SQLite lama mendapat tabel tambahan tanpa menghapus data. METUSDT, HYPEUSDT, SOLUSDT ditambahkan sekali. Daftar yang dikosongkan tetap kosong setelah restart. Setiap penambahan mendapat ID baru. Hasil pekerjaan untuk ID yang sudah dihapus dibuang sebelum pengiriman. Pesan yang sudah dikirim ke Telegram tidak dapat ditarik kembali oleh /remove.

Setelah /add, DATA PENDING berarti aset aktif dan sedang dimuat atau datanya belum lengkap. Bot mengisi riwayat candle tertutup, lalu mengecek quote baru. Setup yang masih valid langsung menghasilkan Entry Ready tanpa menunggu penutupan berikutnya. Jika belum layak, bot memberi alasan, misalnya MONDAY_WITA, DATA_GAP atau WAIT_RETEST. Saat data pulih aset diproses normal. Tidak ada pengiriman ulang entry minggu yang sama setelah remove dan add lagi.

### Verifikasi Telegram

Lihat baris Alert di /status. Contoh `Alert 22/12 14:35 · LONG · SENT · ID 1234` berarti Telegram mengembalikan message_id untuk alert entry. Ini tidak memastikan pesan dibaca atau terjadi transaksi. FAILED berarti Telegram jelas menolak permintaan. Bot hanya mencoba satu kali lagi untuk arah dan reclaim yang sama setelah jeda dan validasi ulang. UNKNOWN mencakup timeout atau proses berhenti saat pengiriman. Bot tidak mengirim ulang otomatis. Riwayat sebelum migrasi bisa tidak mempunyai waktu atau arah yang lengkap. Respons /ping hanya membuktikan bot menjawab perintah.

Harga berasal dari evaluasi SQLite terakhir. DATA LAMA berarti evaluasi sudah lebih dari 17 menit. Bot mengabaikan perintah berusia lebih dari 120 detik. Gunakan satu instance dengan token khusus dan tanpa webhook. Alert dan ringkasan harian 09.25 WITA aktif otomatis.

Untuk autostart, jalankan `pm2 startup`, ikuti perintah sudo yang dicetak, lalu `pm2 save`. Untuk update gunakan `git pull --ff-only && .venv/bin/python -m pytest -q && pm2 restart wickwatch`. Perubahan .env dibaca saat restart.

### Alternatif systemd untuk dry-run

Jika memilih systemd, lewati langkah PM2 dan sesuaikan lokasi serta user pada file unit.

```bash
sudo install -m 0644 wickwatch.service /etc/systemd/system/wickwatch.service
sudo systemctl daemon-reload
sudo systemctl enable --now wickwatch
sudo systemctl status wickwatch --no-pager
sudo journalctl -u wickwatch -n 30 --no-pager
```

Unit ini hanya dry-run, aktif setelah reboot dan restart jika proses gagal. Jangan menjalankan proses kedua secara manual saat layanan aktif. Log bisa sepi saat SKIP. Untuk melihat keputusan terakhir dari direktori repo, jalankan

```bash
sqlite3 -readonly -header -column dry-run.sqlite "SELECT datetime(evaluated_at,'unixepoch','+8 hours') AS WITA,symbol,code,last_price FROM decisions ORDER BY rowid DESC LIMIT 12;"
```

Untuk memperbarui kode, gunakan `git pull --ff-only && .venv/bin/python -m pytest -q && sudo systemctl restart wickwatch`. Untuk menghentikan layanan sekaligus menonaktifkan autostart, gunakan `sudo systemctl disable --now wickwatch`. Pertahankan file SQLite saat memperbarui.

## Menjalankan di PowerShell

Dari direktori repo, gunakan Python yang sudah terpasang.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe bot.py --replay examples.json
.\.venv\Scripts\python.exe bot.py --once
.\.venv\Scripts\python.exe bot.py
```

Jika alias Python Windows tidak aktif, gunakan `uv venv .venv` dan `uv pip install pytest` untuk dua langkah pertama. Di Linux/macOS gunakan `.venv/bin/python`.

- Replay sepenuhnya offline, tanpa database atau Telegram. Setiap objek JSON merupakan snapshot terpisah. `start` adalah waktu buka Senin UTC minggu sebelumnya dengan offset eksplisit. Setiap baris `bars` berisi [jumlah pengulangan, high, low, close] untuk interval 15m berurutan. Quote dianggap segar saat penutupan terakhir. Pakai string untuk harga. Gunakan tick dan quote historis yang benar untuk replay pasar. Kline saja tidak menyediakan bid/ask historis.
- `--once` mengevaluasi sekali dan mencetak alasan SKIP. Tanpa opsi, proses tetap berjalan dalam dry-run. Terminal menampilkan alert actionable satu kali dan ringkasan harian. Gangguan koneksi masuk stderr. Hentikan dengan Ctrl+C.
- Jalankan dari direktori yang sama dengan database persisten. Dry-run memakai `dry-run.sqlite`, Telegram memakai `telegram.sqlite`. Menghapus atau mengganti database menghilangkan riwayat dedupe.

## Telegram opsional

Hanya jalankan perintah berikut jika memang ingin mengirim pesan nyata. Masukkan token melalui prompt tersembunyi agar nilainya tidak masuk riwayat perintah. `.env.example` hanya contoh nama variabel. Bot tidak membaca file .env.

```powershell
$env:TELEGRAM_BOT_TOKEN = [System.Net.NetworkCredential]::new('', (Read-Host 'Token bot' -AsSecureString)).Password
$env:TELEGRAM_CHAT_ID = Read-Host 'Chat ID'
.\.venv\Scripts\python.exe bot.py --telegram
```

Tanpa flag tersebut, kredensial di environment diabaikan. Jika flag dipakai dan salah satu variabel kosong, proses berhenti. Jangan simpan token di repo. Tes memakai mock pengiriman.

## Keputusan dan waktu

Parameter ada di `config.py`. Fungsi `evaluate` menerima waktu eksplisit, bar, quote, tick dan simbol. Untuk input dan konfigurasi yang sama hasilnya sama. SQLite menerapkan batas pengiriman setelah evaluasi.

1. Saat mulai dan saat tanggal UTC berubah, bot mengambil seluruh jendela dari awal minggu UTC sebelumnya sampai bar terakhir yang selesai. Setiap penutupan 15m (jeda 6 detik), bot memuat ulang bar terakhir di cache dan semua bar baru. Cache di RAM hanya menyimpan riwayat lengkap per aset. Gap membatalkan cache dan memicu pemuatan penuh pada percobaan berikutnya. Koreksi bursa pada bar yang lebih lama baru terbaca saat pemuatan penuh. Setelah restart hanya kondisi terbaru yang dievaluasi. Candle hidup dibuang. Jam komputer harus sinkron dengan server dalam 5 detik. Quote lebih tua dari 60 detik atau dari masa depan diblokir.
2. Agregasi 96 bar membentuk Senin UTC, 672 bar membentuk minggu sebelumnya, dan 16 bar membentuk 4H UTC. Senin WITA selalu diblokir. Range terkunci Selasa 08.00 WITA. Perubahan level tersimpan menyebabkan RANGE_CHANGED.
3. Sweep dimulai saat close 15m pertama yang low/high-nya melampaui batas. Ekstrem diperbarui sampai close 4H pertama yang benar-benar di dalam range, maksimal 24 jam. Jika dua sisi valid bersamaan, AMBIGUOUS. Konfirmasi terbaru menggantikan yang lama. Pembatalan sendiri tidak memicu arah lain.
4. Retest pertama setelah reclaim harus bersinggungan dengan zona ±0,3% dan close di dalam range dalam 8 jam. Umur dihitung dari close retest sampai detik evaluasi, maksimal 75 menit. Retest berikutnya tidak memperpanjang masa berlaku konfirmasi yang sama. Close reclaim yang sudah mencapai TP1, sentuhan TP1 pada bar tertutup berikutnya, atau close di luar batas setelah retest membatalkan setup. High/low candle berjalan hanya boleh membatalkan entry bila TP1 sudah tersentuh. Candle berjalan tidak pernah mengonfirmasi setup.
5. LONG memakai ask, SHORT memakai bid. Ujung band 0,3% mengikuti tick Binance. SL satu tick melewati wick terjauh dari sweep sampai retest pertama. Sentuhan SL sesudah retest memblokir entry, sekalipun harga kembali ke range. TP1 adalah midpoint matematis dan TP2 batas lawan. R:R bruto dihitung dari quote aktual dan harus minimal 2R. Estimasi net membebankan taker dan slippage untuk skenario TP2 penuh versus SL, sebelum funding.
6. Untuk level minggu lalu di antara quote entry dan TP1, cek 4H lengkap sejak Senin UTC. LONG ditolak bila bar menyentuh level lalu close di bawahnya, sampai close di atasnya. SHORT berlaku simetris. Tidak ada pemicu jam NY.
7. Jika seluruh syarat struktural lolos, WAIT_ENTRY_BAND memantau quote tiap 30 detik sampai ada alert, pembatalan atau usia retest melewati 75 menit. WIDE_SPREAD menunggu spread membaik. Maksimum spread awal 0,20% dari mid-quote (MAX_SPREAD). Riwayat bar tertutup dipakai ulang dalam slot yang sama. Bot memeriksa freshness dan veto TP1 sebelum mengirim. Harga yang melintas di antara pemeriksaan dapat terlewat.
8. Ringkasan berjalan terpisah pukul 09.25 WITA dengan harga ticker dan keputusan terakhir di SQLite. Jika proses baru hidup sesudahnya, satu ringkasan dikirim untuk hari WITA tersebut selama ID harian belum dipakai. Ringkasan tidak memicu evaluasi entry.

### Notifikasi dan paper trading

Setup Detected menunggu retest. Waiting Entry menunggu quote yang memenuhi band, spread dan R:R. Entry Ready menampilkan PRICE TO ENTER, zona toleransi, SL, target, waktu kedaluwarsa dan ID paper. Invalidated atau Expired menutup kandidat yang batal. Pesan TP dan SL adalah hasil simulasi.

Alert dengan status SENT membuat kandidat paper secara atomik di SQLite. Fill hanya terjadi pada quote lebih baru yang masih valid, termasuk ketika proses sudah restart. Posisi open direkonsiliasi dari quote baru serta candle yang tersedia. Gap data, urutan TP/SL yang ambigu, atau sentuhan di candle tanpa quote pendukung menghasilkan UNVERIFIED. /remove membatalkan kandidat dan mengakhiri posisi simulasi yang masih open sebagai UNVERIFIED. Alert lama bermigrasi sebagai LEGACY. Simpan database lama saat mengganti versi.

Profil PAPER baru memakai modal 15 USDT, margin maksimum 0,40 USDT per trade, CROSS 20×–50×, risiko per trade dan total 1%, serta batas rugi harian 2% dari ekuitas awal hari WITA. Mesin memilih quantity yang memenuhi margin, dana tersedia, likuiditas, dan jarak ke SL termasuk fee dan slippage. Di antara leverage yang mendukung quantity itu, mesin memilih yang terendah. Jika minimum kontrak atau jarak ke likuidasi estimasi tidak terpenuhi, setup dilewati. Estimasi likuidasi memakai margin yang dialokasikan serta parameter maintenance lokal sebagai skenario konservatif. Nilai ini dapat berbeda dari CROSS Binance yang mempertimbangkan saldo dan posisi lain.

Gunakan /setting untuk konfigurasi PAPER yang tersimpan di SQLite. Pilih kategori atau field melalui tombol. Nilai presisi bisa diisi lewat \`/setting FIELD NILAI\`. DB lama mempertahankan profil yang tersimpan. Pemilik dapat memilih **Profil $15** dan mengonfirmasi penerapan. Mengubah modal memerlukan seluruh posisi PAPER tertutup. Saldo virtual memulai periode modal baru dan statistik lama tetap tersedia.

TP1 melepas 50%, TP2 sisanya dan SL tetap di level awal. Harga exit memakai bid untuk LONG dan ask untuk SHORT. Gap harga dapat memperbesar rugi simulasi. Fill market dan limit IOC yang mengambil likuiditas memakai fee taker. Setting maker disimpan untuk model maker mendatang. Funding memakai tarif per 8 jam yang disetel, default 0, dengan snapshot fee, slippage, dan tarif funding saat fill.

- `/paper` menampilkan saldo, equity, posisi aktif dan P&L.
- `/stats all`, `/stats 7d` atau `/stats 30d` menampilkan statistik total dan per aset. Periode mengikuti waktu sinyal. Win rate memakai posisi CLOSED terverifikasi. Breakeven masuk penyebut tanpa menjadi win. Drawdown diukur pada kurva net closed, tanpa pergerakan equity intratrade. Legacy, unverified, open, cancelled dan missed tidak masuk statistik hasil closed.
- `/trades` menampilkan 10 trade terakhir. `/trade ID` menampilkan kronologi fill, fee dan funding.

Tabel baru paper_signals, paper_trades, paper_fills dibuat otomatis. Event sinyal terkirim tidak bisa diubah. Harga acuan alert dan harga fill dicatat terpisah.

### Strategy dan executor sebagai dua proses PM2

#### PAPER, DEMO dan LIVE

PAPER menggunakan telegram.sqlite. DEMO memakai telegram-demo.sqlite dan host demo Binance. Keduanya menulis event ENTRY_READY dari CRT yang sama dan menyimpan antrean, statistik serta riwayat secara terpisah. DEMO menggunakan quote venue sendiri untuk entry, sementara range dan struktur CRT tetap dari candle futures publik. Kunci akun terikat ke journal.

Konfigurasikan .env dengan chmod 600. DEMO perlu key, secret, UID akun khusus, dan timestamp aktivasi Unix. Jalankan pemeriksaan akun read-only dengan `bash run-pm2.sh --paper-worker --check-account` dan probe publik dengan `bash run-pm2.sh --paper-worker --probe`. Bot memerlukan UID yang cocok, akun one-way dan single-asset, serta pemeriksaan akun flat pada pemeriksaan awal. Gunakan akun khusus WickWatch dengan withdrawal dan transfer API nonaktif.

Sebelum mengganti mode, jeda entry, tutup posisi dengan prosedur yang sesuai dan tunggu rekonsiliasi fill serta pembatalan outstanding order. Pastikan akun lama benar-benar flat di Binance. Hentikan kedua proses PM2, backup database, ubah EXECUTION_MODE, lalu mulai strategy dan executor melalui launcher yang sama. Jangan jalankan lebih dari satu executor. Journal lokal yang masih memiliki posisi, entry pending, atau order tak selesai memblokir switch. Hanya retest dan sinyal yang lebih baru dari waktu aktivasi dapat dieksekusi.

Pada profil PAPER baru, modal awal $15. Riwayat dan modal journal existing dipertahankan. DEMO memakai margin balance USDT dari akun. Sizing baru memakai cap margin 2,67% dari equity terbaru, risiko per trade dan total maksimal 1%, batas rugi harian maksimal 2%, serta satu posisi. DEMO memilih leverage CROSS 20–50× yang feasible pada tier maintenance pertama dan menunggu verifikasi leverage sebelum IOC. Risiko DEMO menggunakan biaya taker aktual, stres SL 10 bps dan cadangan funding hingga tiga settlement berdasarkan rate terakhir. PAPER memakai asumsi funding yang tercantum di /risk. Leverage terendah dipilih untuk ukuran feasible terbesar. Kill switch harian disimpan di journal dan cashflow menggeser equity pembanding. Sinyal Monday multi-setup dan Daily CRT dicatat di `crt_shadow`. Baseline Monday menjalankan jalur eksekusi PAPER/DEMO. [Laporan OOS 12 bulan](CRT_PORTFOLIO_12M.md)

**Readiness LIVE — terkunci dalam kode**

- [ ] Owner menyetujui rilis terpisah setelah hasil walk-forward dan forward PAPER/DEMO memenuhi kriteria risiko, biaya, fill, serta drawdown yang disepakati.
- [ ] Key produksi khusus, IP allowlist VPS, izin futures dan baca aktif, withdrawal dan transfer nonaktif. Cocokkan UID, one-way, single-asset, CROSS, akun flat dan journal khusus.
- [ ] Verifikasi venue memakai IOC, actual leverage/fee/liquidation, SL close-all, TP reduce-only, partial fill, emergency residual, penolakan SL, timeout dan restart VPS. Cocokkan journal dengan order dan fills Binance.
- [ ] Uji cashflow dan kill switch pasca-restart, ambiguitas status fail-closed, dan prosedur respons operator. Aktifkan hanya melalui perubahan rilis yang disetujui owner.

Entry menggunakan limit IOC; partial fill dikelola berdasarkan executedQty. SL menggunakan conditional STOP_MARKET dengan closePosition, sehingga tetap menutup seluruh sisa posisi setelah TP1 tanpa mengganti proteksi. TP1 dan TP2 memakai conditional reduce-only dengan pembulatan venue. Jika SL tidak dapat dipastikan, bot menyimpan blokir entry dan mencoba emergency MARKET reduce-only terhadap ukuran posisi yang dibuktikan. Jika ukuran berubah, status ambigu atau exchange tidak dapat dijangkau, operator harus memeriksa posisi dan conditional order langsung di Binance. Jangan hapus journal atau mencoba order ulang sebelum status client ID diketahui. Blokir keselamatan bertahan setelah `/resume`; audit dan pulihkan akun secara manual sebelum membuka kembali.

Rollback DEMO/LIVE harus dilakukan setelah akun flat atau semua proteksi aktif diverifikasi dan pengelolaan posisi dialihkan ke operator. Jangan berhenti di tengah IOC atau memulihkan backup lama ke akun aktif. Simpan journal hasil eksekusi. Untuk kembali ke PAPER, gunakan journal PAPER asli setelah memastikan tidak ada order/posisi venue tersisa.

Mode ini memakai database `telegram.sqlite` yang sama. Strategy worker mencatat retest dari candle 15m tertutup. Executor subscribe bookTicker untuk kandidat, termasuk yang belum mengirim alert. Quote segar divalidasi terhadap zona, spread, tick, R:R, fee, slippage, risiko dan depth. Event Entry Ready dan pekerjaan notifikasi disimpan atomik sebelum Telegram dihubungi. Thread pengiriman tersendiri membiarkan executor tetap berjalan ketika Telegram lambat atau gagal. Satu ID per simbol/minggu menjadi satu posisi pada journal lama. Setelah dikonsumsi, status menjadi WAIT_FILL, OPEN, TP1_PARTIAL atau CLOSED. Terminal lain adalah REJECTED, EXPIRED, CANCELLED, UNVERIFIED.

PAPER_ENTRY_MODEL default market. Estimasi fill pasar memakai slippage lalu membulatkan ke tick secara konservatif. Fill di luar zona ditolak. Alternatif limit_ioc memakai bid atau ask yang benar-benar teramati dan jumlah dibatasi depth. Harga acuan alert, estimasi, dan fill akhir dicatat terpisah dalam alert/journal. Riwayat penolakan per sinyal tersimpan di entry_rejections dan alasan terakhir terlihat di /trade ID, termasuk sebelum kandidat menghasilkan transaksi. Harga yang terlihat di top-of-book tetap hanya proksi simulasi.

Saat siap mengganti konfigurasi VPS, jalankan dari ~/futures/WickWatch.

```bash
git pull --ff-only origin main
.venv/bin/python -m pip install -r requirements-paper.txt
.venv/bin/python -m pytest -q
.venv/bin/python paper_worker.py --probe
```

Probe memeriksa data publik tanpa membuka journal atau terhubung ke Telegram. Setelah hasil tes dan koneksi diterima, buat backup SQLite dan ganti proses PM2 lama. Hentikan juga unit systemd WickWatch lama jika masih aktif.

```bash
sqlite3 telegram.sqlite ".backup 'telegram-pre-split-$(date +%Y%m%d-%H%M%S).sqlite'"
pm2 delete wickwatch
pm2 start run-pm2.sh --name wickwatch --interpreter bash -- --split-paper
pm2 start run-pm2.sh --name wickwatch-paper --interpreter bash -- --paper-worker
pm2 save
```

Gunakan satu strategy worker dan satu executor untuk database yang sama. Keduanya membaca konfigurasi .env yang sama. Gunakan /health untuk status worker, umur quote, WebSocket, fallback REST, dan antrean. /positions menampilkan posisi terbuka. /risk menampilkan batas risiko. /pause mencegah fill baru, /resume membukanya kembali dengan tetap mengikuti batas rugi harian. Tombol dan command tetap khusus pemilik. Semua pesan otomatis memberi label PAPER MODE.

Profil PAPER memakai latensi minimal 1 detik dan paling banyak 25% dari volume bid/ask yang terlihat, keduanya dapat disetel. Latch rugi harian tetap aktif sampai tanggal WITA berganti. Entry sebagian memakai simulasi IOC, jadi sisa quantity entry dibatalkan. Exit sebagian mengurangi posisi sesuai kedalaman quote. Pemantauan exit memakai bid/ask, TP1 separuh quantity dengan pembulatan lot, TP2 sisanya dan SL awal. Snapshot order book teratas hanya proksi likuiditas dan tidak memprediksi antrean atau market impact. Bila data tidak mencukupi untuk mengurutkan sentuhan target/SL setelah disconnect, hasil menjadi UNVERIFIED. Feed memakai route publik Binance untuk bookTicker dan aggTrade, dengan REST untuk rekonsiliasi.

Rollback paling aman dilakukan setelah menyelesaikan posisi open dan mengosongkan antrean. Untuk rollback darurat, simpan backup versi saat ini terlebih dahulu. Hentikan kedua proses, kembalikan kode lama dan pulihkan **salinan** backup pra-split. Simpan database hasil split untuk audit. Backup lama hanya memuat histori sampai waktu backup, sehingga melanjutkannya dapat kehilangan dedupe untuk alert yang lebih baru. Periksa histori pengiriman sebelum menyalakan ulang mode alert.

### Audit perbandingan strategi

#### ATR volatility guard

Lihat [hasil replay ATR](ATR_REPLAY_RESULTS.md) untuk angka dan rekomendasi.

Default SHADOW menghitung ATR Wilder periode 14 pada candle 15m dan 4H tertutup, dengan minimum tiga periode pemanasan. Snapshot menyimpan ATR, ATR%, jarak SL, SL/ATR, dan volatilitas relatif dari median hingga 50 nilai ATR/close sebelum bar terbaru. HIGH berarti rasio relatif minimal 1,5. Ini ukuran volatilitas, tanpa interpretasi peluang menang.

Di /setting → ATR tersedia OFF, SHADOW, atau PAPER_FILTER. Atur periode 2–28, timeframe 15m/4h dan threshold 0,5/0,75/1/1,5. SHADOW hanya menulis audit dan memberi konteks pada alert. PAPER_FILTER hanya berlaku setelah dipilih eksplisit. Ia menahan kandidat dengan SL terlalu sempit atau data ATR belum valid dan menyimpan alasannya. DEMO dan LIVE tetap memakai observasi SHADOW. SL, TP dan ukuran posisi tidak disesuaikan dengan ATR.

Jalankan \`python atr_replay.py --quote-interval 1m\`. Default UTC kalibrasi 1–13 Desember 2026 dan out-of-sample 14–25 Desember 2026. Opsi \`--symbols\` menerima snapshot watchlist yang ingin dibandingkan. Metrik dipisah per aset dan periode. Arsip USDⓈ-M 15m membentuk CRT dan ATR, sementara close 1m yang sudah tersedia saat evaluasi menjadi proxy bid/ask. Tick ditaksir dari warm-up, minimum notional proxy 5 USDT, depth disimulasikan, fee dan slippage mengikuti profil PAPER, funding tetap 0. Hasil tidak mengukur fill yang bisa dijamin. Drawdown dihitung pada kurva P&L CLOSED, dan winner yang terlewat dihitung dari baseline CLOSED positif.

`python audit_backtest.py --archive --train 2026-12-01 --test 2026-12-14 --end 2026-12-22` membandingkan baseline ea166db dengan kode saat ini pada candle yang sama. Batas UTC dan akhir eksklusif. Data warm-up menentukan presisi proxy saat memakai arsip. Quote proxy berupa close ± satu tick. Angka yang dilaporkan adalah jumlah sinyal. Arsip candle tidak membuktikan bid/ask, spread, fill, atau return nyata.

### Insight khusus replay

`python bot.py --replay examples.json` berjalan offline. Replay mencatat sweep daily UTC yang kembali ditutup di dalam range hari sebelumnya, high atau low hari tertutup terakhir yang terdekat, dan sesi indikatif UTC tetap (Asia 00–09, London 07–16, NY 13–22, tanpa penyesuaian DST). Uji arah D+1 membentuk kandidat dari dua hari yang telah tutup, lalu membandingkan close hari berikutnya setelah selesai. Hasil per snapshot simbol hanya ilustrasi arah, bukan PnL. Tidak ada filter sesi, daily atau NY open pada strategi live. Data sintetis belum cukup untuk memvalidasi performa pasar.

## Audit dan kegagalan

`ranges` menyimpan high, low, midpoint dan dua level minggu lalu. `decisions` menyimpan waktu Unix detik, simbol, kode dan harga (close 15m terakhir, termasuk untuk pemeriksaan quote). Contoh pemeriksaan dengan SQLite:

```sql
SELECT datetime(evaluated_at,'unixepoch','+8 hours') AS wita, symbol, code, last_price
FROM decisions ORDER BY rowid DESC LIMIT 12;
SELECT id, status, message_id FROM deliveries;
```

ID unik berupa simbol dan awal minggu UTC, tanpa arah, atau tanggal lokal untuk ringkasan. Bot menyimpan PENDING sebelum I/O lalu SENT dengan message_id, DRY_RUN, FAILED atau UNKNOWN. Setelah crash atau timeout status PENDING/UNKNOWN tetap memblokir pengiriman ulang. Pesan bisa tidak sampai. Periksa chat dan database secara manual. DUPLICATE berarti ID sudah dipakai.

DATA_ERROR, DATA_GAP, BAD_DATA, CLOCK_SKEW dan STALE_QUOTE memblokir entry. Umur quote dihitung terhadap waktu server Binance setelah quote diterima.

Bot mencari alamat IPv4 publik fapi.binance.com langsung lewat Google DNS-over-HTTPS. Jika resolusi gagal, bot mencoba Cloudflare DNS-over-HTTPS. Kegagalan verifikasi sertifikat menghentikan permintaan. Resolver hanya menerima kueri DNS untuk nama host. Windows tetap menangani resolusi nama resolver. Cache alamat Binance mengikuti TTL hingga 60 detik.

Koneksi Binance tetap memeriksa rantai sertifikat dan nama fapi.binance.com, dengan nama yang sama untuk SNI dan Host. Untuk koneksi terputus, timeout atau HTTP 5xx sementara, bot mencoba hingga tiga kali per GET dengan jeda 0,5 dan 1 detik. HTTP 418, 429 dan 503 dengan Retry-After menghentikan request sementara. Bot mengikuti Retry-After dalam detik. Jika tidak tersedia, jeda untuk 418 adalah 15 menit dan untuk 429 adalah 60 detik. Jeda ini berlaku selama proses berjalan. Pengaturan DNS sistem dan jalur Telegram tidak berubah.

## Operasi berkelanjutan

Pekerjaan untuk simbol yang sama berjalan serial. Simbol lain dan ringkasan dapat berjalan bersamaan. Data tidak lengkap dijadwalkan ulang setelah 30, 60, 120, 240, lalu maksimal 300 detik, atau saat slot baru. Cooldown Binance diutamakan. Setiap restart memuat ulang data terbaru dan watchlist dari SQLite.

Pantau stderr dan tabel decisions. Jika RANGE_CHANGED berulang, bandingkan level tersimpan dengan data Binance sebelum bertindak. Pastikan direktori kerja tetap sama, SQLite dapat ditulis dan ruang disk cukup. Bot tidak memasang layanan sistem atau menyalakan diri setelah komputer reboot. Jalankan kembali perintah mode kontinu setelah reboot. Simulasi jadwal di pytest menggunakan waktu virtual.

## Contoh replay sintetis

Angka berikut hanya untuk pengujian. Output dipersingkat.

```text
[SOLUSDT] LONG | Monday CRT
15/12/2026 12:15:00 WITA

PRICE TO ENTER: 100.10 USDT (ask)
Zona valid: 100 - 100.30 USDT
SL: 98.99
TP1: 105 | TP2: 110
R:R aktual TP2: 8.92R bruto

[HYPEUSDT] SHORT | Monday CRT
15/12/2026 12:15:00 WITA

PRICE TO ENTER: 109.90 USDT (bid)
Zona valid: 109.67 - 110 USDT
SL: 111.01
TP1: 105 | TP2: 100
R:R aktual TP2: 8.92R bruto

METUSDT SKIP | WAIT_ENTRY_BAND
```

Integrasi memakai [Binance USDⓈ-M](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/) pada host fapi.binance.com dengan GET publik untuk time, exchangeInfo, klines, bookTicker dan ticker/price. Pengiriman opsional memakai [Telegram sendMessage](https://core.telegram.org/bots/api#sendmessage).

#### Monday CRT · fase 4

Lihat [pengaturan dan hasil replay konteks](CRT_CONTEXT.md). Fitur baru hanya OFF atau SHADOW. Jalur Telegram tetap memakai validasi CRT dan batas risiko yang sama.

[Hasil walk-forward delapan aset](CRT_WALK.md) · [Cara memperbarui VPS PAPER dengan PM2](VPS_UPDATE.md)

[Order Flow SHADOW dan replay](ORDER_FLOW.md)

### Dashboard Telegram dan preset PAPER

Ketik /menu untuk membuka kartu PNG lokal, dengan navigasi inline ke Dashboard, Posisi, Statistik, Riwayat, Kalender P&L, Pengaturan dan Health. Kalender memakai tanggal close WITA. Statistik memakai waktu close untuk jendela 7d, 30d dan all. Kurva mulai dari nol dan memperlihatkan akumulasi P&L trade closed dengan fill tercatat. Saldo dashboard memakai ledger cashflow termasuk fee, funding, dan TP yang benar-benar tercatat pada trade UNVERIFIED. Statistik dan kalender mengecualikan UNVERIFIED.

Kartu posisi memakai leverage, notional dan margin awal dari paper_margin. Margin sisa ditaksir proporsional terhadap kuantitas sisa. ROE memakai estimasi uPnL setelah taker dan slippage keluar dibagi margin sisa. Riwayat tanpa data margin atau bukti TP1 diberi N/A. Untuk DEMO/LIVE, saldo memakai snapshot venue dan rincian yang belum dipersist tetap N/A. PAPER menampilkan asumsi funding efektif di /risk, dengan default nol.

Pilih Pengaturan → Terapkan Profil $15 untuk memakai settings_store.DEFAULTS termasuk semua mode SHADOW. Jika posisi masih terbuka, executor PAPER menerapkan preset saat sudah flat. Jadwal tersimpan dan bisa dibatalkan dari Pengaturan. Perubahan capital mengganti modal dasar dan kunci drawdown harian, dengan cashflow yang sudah masuk saldo tetap dibawa. Jurnal dan posisi tidak ditulis ulang.

Kartu dirender oleh Pillow dan dikirim dengan sendPhoto, tanpa hosting. Ikuti [panduan update dan backup VPS](VPS_UPDATE.md).
