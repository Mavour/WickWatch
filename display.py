"""Telegram views for WickWatch. All times are WITA."""

from datetime import datetime
from decimal import Decimal
from html import escape

import config
from watchlist import members
from strategy import DAY, STEP, WITA, monday


MENU = (
    "🧭 <b>WickWatch</b>  ·  Monday CRT\n"
    "Binance USDⓈ-M  ·  Candle 15 menit\n\n"
    "<b>Pantauan pasar</b>\n"
    "/status  ·  Keputusan terakhir tiap aset\n"
    "/range  ·  Batas dan titik tengah Senin\n\n"
    "<b>Detail aset</b>\n"
    "/met     /hype     /sol\n\n"
    "<b>Watchlist</b>\n/coins  ·  /coin BTC\n/add BTC  ·  /remove BTC\n\n"
    "<b>Paper trading</b>\n/paper  ·  /positions  ·  /stats  ·  /trades  ·  /trade ID\n"
    "/setting  ·  Pengaturan PAPER\n"
    "/risk  ·  /pause  ·  /resume  ·  /health\n\n"
    "<b>Kontrol bot</b>\n"
    "/ping  ·  Cek respons Telegram\n"
    "/menu  ·  Dashboard     /start  ·  Mulai     /help  ·  Bantuan\n\n"
    "🔔 Setup → Entry → TP / SL simulasi\n"
    "Ringkasan harian pukul 09.25 WITA"
)

REASONS = {
    "DATA_PENDING": "Menunggu data lengkap untuk evaluasi.",
    "MONDAY_WITA": "Senin WITA. Entry dinonaktifkan.",
    "RANGE_UNLOCKED": "Range terkunci Selasa pukul 08.00 WITA.",
    "NO_SWEEP": "Harga belum menyapu batas Senin.",
    "WAIT_RECLAIM": "Menunggu candle 4H tutup di dalam range.",
    "WAIT_RETEST": "Menunggu retest pertama pada candle 15m.",
    "AMBIGUOUS": "Kedua sisi tersapu pada konfirmasi yang sama.",
    "RECLAIM_LATE": "Reclaim 4H melewati 24 jam sejak sweep.",
    "TP1_TOUCHED": "TP1 sudah tercapai. Entry dibatalkan.",
    "RETEST_LATE": "Tidak ada retest valid dalam 8 jam.",
    "LOST_BOUNDARY": "Setelah retest, candle 15m tutup lagi di luar batas.",
    "RETEST_EXPIRED": "Retest sudah lewat 75 menit.",
    "WAIT_ENTRY_BAND": "Menunggu bid atau ask masuk zona entry.",
    "WIDE_SPREAD": "Spread terlalu lebar. Tunggu quote berikutnya.",
    "FAILED": "Telegram menolak alert.",
    "LOW_RR": "Jarak ke target atau rasio imbalan belum cukup.",
    "LOW_RR_QUOTE": "R:R dari quote aktual kurang dari 2R.",
    "PRE_ENTRY_SL": "SL tersentuh setelah retest, sebelum entry.",
    "PRE_ENTRY_SPREAD_HOLD": "Fill ditahan. Bid/ask melewati SL, menunggu konfirmasi harga kontrak.",
    "WEEKLY_REJECTION": "Level minggu lalu masih menahan harga di jalur ke TP1.",
    "DATA_ERROR": "Data Binance gagal dimuat.",
    "DATA_GAP": "Riwayat candle 15m belum lengkap.",
    "BAD_DATA": "Data harga tidak valid.",
    "RANGE_CHANGED": "Range Binance berbeda dari catatan lokal.",
    "STALE_QUOTE": "Waktu bid atau ask tidak valid atau sudah basi.",
    "CLOCK_SKEW": "Jam VPS dan Binance tidak sinkron.",
    "DUPLICATE": "Alert minggu ini sudah diproses.",
    "UNKNOWN": "Pengiriman alert belum terkonfirmasi.",
    "SUMMARY_ONLY": "Setup terdeteksi saat ringkasan. Tidak ada alert baru.",
    "ALERT_SENT": "Alert minggu ini sudah terkirim.",
    "ALERT_PENDING": "Pengiriman alert belum terkonfirmasi.",
    "ALERT_UNKNOWN": "Pengiriman alert belum terkonfirmasi.",
    "ALERT_DRY_RUN": "Simulasi alert sudah dicatat.",
    "LONG": "Sinyal LONG tercatat. Periksa masa berlaku di alert.",
    "SHORT": "Sinyal SHORT tercatat. Periksa masa berlaku di alert.",
}

UNHEALTHY = {"DATA_ERROR", "DATA_GAP", "STALE_QUOTE", "BAD_DATA", "RANGE_CHANGED", "CLOCK_SKEW"}


def price(value):
    if value is None:
        return "—"
    whole, _, fraction = format(Decimal(value), "f").partition(".")
    fraction = fraction.rstrip("0")
    return f"{whole}.{fraction}" if fraction else whole


def telegram_alert(message, mode="paper"):
    heading, body = message.split("\n", 1)
    body, url = body.rsplit("\n", 1)
    icon = "🟢" if " LONG " in heading else "🔴"
    footer = {"paper":"TP/SL dipantau dari quote di atas. Simulasi tanpa order.",
              "shadow":"Observasi simulasi. Tidak mengirim order.",
              "demo":"Entry IOC di akun DEMO. Status fill dan proteksi mengikuti rekonsiliasi Binance."}[mode]
    return (f"{icon} <b>{escape(heading)}</b>\n<b>MONDAY CRT · {mode.upper()} · Signal</b>\n"
            f"<b>{'OBSERVASI' if mode == 'shadow' else 'ENTRY READY'}</b>\n{escape(body)}\n"
            "TF 4H / 15m · Batal jika SL/TP1 tersentuh sebelum entry, batas range hilang, atau expiry.\n"
            f"<i>{footer}</i>\n"
            f'<a href="{escape(url)}">Buka chart Binance ↗</a>')


def badge(code):
    if code in UNHEALTHY or code == "DATA_PENDING":
        return "⚠️ DATA"
    if code in ("LONG", "SHORT"):
        return "🟢 LONG" if code == "LONG" else "🔴 SHORT"
    if code.startswith("WAIT_") or code in ("NO_SWEEP", "MONDAY_WITA", "RANGE_UNLOCKED", "WIDE_SPREAD"):
        return "⏳ TUNGGU"
    if code.startswith("ALERT_") or code in ("DUPLICATE", "UNKNOWN", "SUMMARY_ONLY"):
        return "🔔 ALERT"
    return "⚪ SKIP"


PHASES = {
    "READY": "Pantau TP1 atau SL",
    "TP1_HIT": "🎯 TP1 tercapai · Pantau TP2 atau SL awal",
    "TP2_HIT": "🏁 TP2 tercapai",
    "SL_HIT": "🛑 SL tercapai",
    "SL_AFTER_TP1": "🛑 SL tercapai setelah TP1",
    "AMBIGUOUS_HIT": "⚠️ Urutan TP dan SL tidak pasti",
    "UNVERIFIED": "⚠️ Hasil tidak bisa dipastikan",
    "UNKNOWN": "⚠️ Pengiriman entry tidak terkonfirmasi",
}


def asset_block(db, symbol, code, value, now, stale=False, detail=False):
    watch = db.execute(
        "SELECT phase,direction,entry,stop,tp1,tp2,entry_at FROM watches WHERE symbol=? "
        "AND entry_at IS NOT NULL AND phase NOT IN ('REMOVED','FAILED','UNKNOWN') "
        "AND (week=? OR phase IN ('READY','TP1_HIT')) "
        "ORDER BY week DESC LIMIT 1", (symbol, monday(now))).fetchone()
    if watch and not stale and code not in UNHEALTHY:
        phase, direction, entry, stop, tp1, tp2, entered = watch
        block = (f"<b>{symbol}</b>  ·  <code>{price(value)}</code>  ·  {direction}\n"
                 f"Simulasi · {PHASES[phase]}")
        if detail:
            start = datetime.fromtimestamp(entered, WITA)
            block += (f"\nAcuan {start:%d/%m %H:%M} · <code>{price(entry)}</code>\n"
                      f"TP1 {price(tp1)}  ·  TP2 {price(tp2)}  ·  SL {price(stop)}")
        return block
    label = "⚠️ DATA LAMA" if stale else badge(code)
    reason = REASONS.get(code, escape(code))
    return (f"<b>{symbol}</b>  ·  <code>{price(value)}</code>  ·  {label}\n"
            f"{'Catatan lama · ' if stale else ''}{reason}")


def range_block(db, now, symbol, value=None):
    week = monday(now)
    if datetime.fromtimestamp(now, WITA).weekday() == 0 or now < week + DAY:
        return "Range Senin belum terkunci. Tunggu Selasa pukul 08.00 WITA."
    row = db.execute("SELECT low,mid,high,previous_low,previous_high FROM ranges "
                     "WHERE symbol=? AND week=?", (symbol, week)).fetchone()
    if not row:
        return "Range belum tersedia."
    low, mid, high, prev_low, prev_high = map(Decimal, row)
    levels = f"<code>{price(low)}  /  {price(mid)}  /  {price(high)}</code>"
    if value is None or high <= low:
        return levels
    last = Decimal(value)
    if last < low:
        position = f"{(low - last) / low:.2%} di bawah Low Senin"
    elif last > high:
        position = f"{(last - high) / high:.2%} di atas High Senin"
    else:
        ratio = (last - low) / (high - low)
        index = round(ratio * 12)
        position = f"<code>{'─' * index}●{'─' * (12-index)}</code>  {ratio:.1%} rentang"
    return (f"<b>Senin · Low / Mid / High</b>\n{levels}\n{position}\n\n"
            f"<b>Minggu lalu · Low / High</b>\n"
            f"<code>{price(prev_low)}  /  {price(prev_high)}</code>")


def last_alert(db, symbol):
    row = db.execute(
        "SELECT a.stamp,a.direction,d.status,d.message_id FROM alert_info a "
        "JOIN deliveries d ON d.id=a.id WHERE a.symbol=? ORDER BY a.stamp DESC LIMIT 1",
        (symbol,)).fetchone()
    if not row:
        row = db.execute(
            "SELECT x.evaluated_at,x.code,d.status,d.message_id FROM decisions x "
            "JOIN deliveries d ON d.id=x.symbol||':'||(((x.evaluated_at+259200)/604800)*604800-259200) "
            "WHERE x.symbol=? AND x.code IN ('LONG','SHORT') ORDER BY x.rowid DESC LIMIT 1",
            (symbol,)).fetchone()
    if not row:
        return "Alert · belum tercatat"
    stamp, side, state, message_id = row
    state = "UNKNOWN" if state == "PENDING" else state
    suffix = f" · ID {escape(str(message_id))}" if message_id is not None else ""
    return f"Alert {datetime.fromtimestamp(stamp, WITA):%d/%m %H:%M} · {side} · {state}{suffix}"


def status_text(db, now, symbols=None):
    local = datetime.fromtimestamp(now, WITA)
    detail = symbols is not None
    if symbols is None:
        symbols = tuple(members(db))
    if not symbols:
        return "Watchlist kosong. Gunakan /add BTC."
    lines = [f"📊 <b>WickWatch</b>  ·  {local:%d/%m %H:%M} WITA\nHarga saat evaluasi · USDT"]
    timings = []
    for symbol in symbols:
        row = db.execute("SELECT evaluated_at,code,last_price FROM decisions "
                         "WHERE symbol=? ORDER BY rowid DESC LIMIT 1", (symbol,)).fetchone()
        pending = db.execute("SELECT pending FROM watchlist WHERE symbol=?", (symbol,)).fetchone()
        if not row or (pending and pending[0]):
            lines.append(f"⏳ <b>{symbol}</b> · DATA PENDING · Belum ada data valid\n{last_alert(db, symbol)}")
            timings.append("")
            continue
        stamp, code, value = row
        stale = now - stamp > STEP + 120 or stamp > now + 5
        block = asset_block(db, symbol, code, value, now, stale, detail) + "\n" + last_alert(db, symbol)
        checked = datetime.fromtimestamp(stamp, WITA)
        stamp_format = "%H:%M" if checked.date() == local.date() else "%d/%m %H:%M"
        timing = f"Evaluasi {checked.strftime(stamp_format)}"
        if code not in UNHEALTHY:
            closed = datetime.fromtimestamp(stamp // STEP * STEP, WITA)
            timing += f" · Tutup 15m {closed:%H:%M}"
        timings.append(f"\n<i>{timing}</i>")
        lines.append(block + timings[-1] if detail else block)
        if detail:
            if not stale and code not in UNHEALTHY and monday(stamp) == monday(now):
                lines.append(range_block(db, now, symbol, value))
            lines.append(f'<a href="https://www.binance.com/en/futures/{symbol}">Buka chart Binance ↗</a>'
                         f"\nKode · <code>{escape(code)}</code>")
    if not detail:
        if len(set(timings)) == 1:
            lines[0] += timings[0]
        else:
            for i, timing in enumerate(timings, 1):
                lines[i] += timing
        lines.append("Detail  ·  /coin BTC     Daftar  ·  /coins")
    return "\n\n".join(lines)


def range_text(db, now):
    local = datetime.fromtimestamp(now, WITA)
    week = monday(now)
    if local.weekday() == 0 or now < week + DAY:
        return "⏳ Range Senin belum terkunci. Tunggu Selasa pukul 08.00 WITA."
    date = datetime.fromtimestamp(week, WITA)
    lines = [f"📐 <b>Range Senin</b>  ·  {date:%d/%m/%Y}\nLow  /  Midpoint  /  High  ·  USDT"]
    for symbol in members(db):
        lines.append(f"<b>{symbol}</b>\n{range_block(db, now, symbol)}")
    return "\n\n".join(lines)
