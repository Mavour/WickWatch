# Memperbarui WickWatch di VPS · PAPER / SHADOW

Jalankan dari `ubuntu@VM-13-17-ubuntu:~/futures/WickWatch` sebagai pemilik dua proses PM2 yang sudah ada, wickwatch dan wickwatch-paper. Replay tidak diperlukan saat deployment.

## 1. Periksa instalasi

Di Telegram, lihat /health dan /positions. Pastikan mode PAPER. Gunakan /pause, lalu tunggu sampai posisi terbuka, entry pending, dan kandidat aktif selesai. Pastikan ATR dan Order Flow memakai SHADOW di /setting. Database dan konfigurasi existing dipakai kembali.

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
  test -z "$(git status --porcelain --untracked-files=no)"
  test -f telegram.sqlite
  umask 077
  mkdir -p "$HOME/wickwatch-backups"
  backup="$HOME/wickwatch-backups/telegram-$(date -u +%Y%m%dT%H%M%SZ).sqlite"
  git rev-parse HEAD
  .venv/bin/python - "$backup" <<'PY'
import sqlite3
import sys

with sqlite3.connect("file:telegram.sqlite?mode=ro", uri=True) as source:
    with sqlite3.connect(sys.argv[1]) as backup:
        source.backup(backup)
        if backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise SystemExit("Backup gagal quick_check")
PY
  echo "$backup"
  git pull --ff-only origin main
  git log -1 --oneline
  .venv/bin/python -m pip install -r requirements-paper.txt pytest
  .venv/bin/python -m pytest -q
  .venv/bin/python paper_worker.py --probe
  .venv/bin/python paper_worker.py --probe-shadow
)
~~~

## 3. Restart manual setelah tes dan probe lulus

~~~bash
cd ~/futures/WickWatch &&
pm2 restart wickwatch &&
pm2 restart wickwatch-paper &&
pm2 status wickwatch &&
pm2 status wickwatch-paper
~~~

Cek /health, /risk, /positions, dan /setting. Pastikan dua proses online, mode PAPER, saldo dan histori sesuai, serta worker menerima quote saat kandidat aktif. Monday multi-setup dan Daily CRT berada di SHADOW. Gunakan /resume untuk melanjutkan forward PAPER setelah pemeriksaan.

Di /setting → Strategies, periksa MONDAY CRT dalam mode PAPER dan kedua Donchian dalam SHADOW. Gunakan /stats atau tombol Strategi di Dashboard. Call Donchian pertama membutuhkan candle tertutup yang memenuhi setup dan quote setelah close. Cek ringkasan harian untuk penolakan market, risiko, sizing, dan delivery.

Jika worker bermasalah, biarkan entry dijeda. Periksa log lokal dengan pm2 logs wickwatch --lines 40 --nostream dan pm2 logs wickwatch-paper --lines 40 --nostream. Jangan menimpa jurnal berjalan dengan backup lama.

## Audit stop sebelum entry

`PRE_ENTRY_SPREAD_HOLD` menahan fill saat bid/ask melintasi SL. `PRE_ENTRY_SL` membatalkan kandidat setelah high/low perdagangan kontrak menyentuh SL. Ini mengikuti `workingType=CONTRACT_PRICE`. Mark tersimpan sebagai data pembanding. Audit baru mencatat observasi pertama per aset, reclaim, dan jenis keputusan, termasuk timestamp bid/ask, sumber candle, last/mark bila tersedia, serta bukti pemicu. Kartu notifikasi baru membuka catatan lewat tombol **Detail**.

Untuk membaca audit METUSDT dari VPS, jalankan dari direktori WickWatch. Gunakan `telegram-demo.sqlite` jika memeriksa DEMO.

~~~bash
.venv/bin/python - <<'PY'
import json
import sqlite3

with sqlite3.connect("file:telegram.sqlite?mode=ro", uri=True) as db:
    rows = db.execute("""
        SELECT datetime(stamp+28800,'unixepoch'), code, payload
        FROM pre_entry_stop_audit WHERE symbol=?
        ORDER BY stamp DESC LIMIT 15
    """, ("METUSDT",))
    for wita, code, payload in rows:
        print(wita, "WITA", code, json.dumps(json.loads(payload), ensure_ascii=False))
PY
~~~
