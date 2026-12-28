# Memperbarui WickWatch di VPS · PAPER / SHADOW

Panduan ini mengasumsikan instalasi Ubuntu dengan dua proses PM2 yang sudah ada, wickwatch dan wickwatch-paper. Jalankan sebagai user pemilik proses. Walk-forward hanya alat offline dan hasilnya sudah tersedia di GitHub. Tidak perlu mengunduh ulang arsip di VPS.

## 1. Periksa instalasi

Di Telegram, lihat /health dan /positions. Pastikan mode PAPER. Gunakan /pause, lalu tunggu sampai tidak ada posisi terbuka, order pending atau kandidat aktif. Pastikan /setting → ATR memakai SHADOW. Konfigurasi tersimpan bertahan setelah update.

~~~bash
cd ~/futures/WickWatch
git status --short --branch
git remote get-url origin
pm2 list
grep -E '^(EXECUTION_MODE|LIVE_TRADING_ENABLED|PAPER_ATR_MODE)=' .env
~~~

Lanjutkan hanya pada main dengan working tree bersih dan origin Mavour/WickWatch. Pastikan mode efektif kedua proses PAPER, termasuk environment PM2. Jika memakai DEMO/LIVE, nama worker berbeda, satu proses lama, atau systemd, jangan jalankan blok restart di bawah. Lihat bagian deployment yang sesuai pada README. Jangan bagikan isi .env atau token.

## 2. Backup, tarik kode dan jalankan tes

Jalankan sebagai satu blok. Jika ada kesalahan, jangan lanjut ke restart. Simpan hash lama dan lokasi backup yang tercetak.

~~~bash
(
  set -eu
  cd ~/futures/WickWatch
  test "$(git branch --show-current)" = main
  test -z "$(git status --porcelain)"
  test -f telegram.sqlite
  umask 077
  mkdir -p "$HOME/wickwatch-backups"
  backup="$HOME/wickwatch-backups/telegram-$(date -u +%Y%m%dT%H%M%SZ).sqlite"
  git rev-parse HEAD
  sqlite3 telegram.sqlite ".backup '$backup'"
  test "$(sqlite3 "$backup" 'PRAGMA quick_check;')" = ok
  echo "$backup"
  git pull --ff-only origin main
  git log -1 --oneline
  .venv/bin/python -m pip install -r requirements-paper.txt pytest
  .venv/bin/python -m pytest -q
  .venv/bin/python paper_worker.py --probe
)
~~~

## 3. Restart manual setelah tes dan probe lulus

~~~bash
cd ~/futures/WickWatch &&
pm2 restart wickwatch &&
pm2 restart wickwatch-paper &&
pm2 list
~~~

Cek /health, /positions dan /setting. Pastikan kedua proses online dan mode PAPER. Pilih SHADOW untuk ATR, Session Context, Reaction Quality, Relative Strength, dan News Risk. Aturan exit batas Monday serta retest ketat hanya tersedia dalam replay. Tidak ada sakelar untuk mengaktifkannya di bot. Gunakan /resume jika pemeriksaan selesai dan Anda ingin membuka kembali entry PAPER.

Jika worker bermasalah, biarkan entry dijeda. Periksa log lokal dengan pm2 logs wickwatch --lines 40 --nostream dan pm2 logs wickwatch-paper --lines 40 --nostream. Jangan menimpa jurnal berjalan dengan backup lama.
