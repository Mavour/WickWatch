"""Persist a single direction per asset and follow closed 15m candles."""

from datetime import datetime
from decimal import Decimal

import config
from display import REASONS, price
from strategy import STEP, WITA, monday


SCHEMA = """
CREATE TABLE IF NOT EXISTS watches(
    symbol TEXT, week INTEGER, phase TEXT, direction TEXT, confirmed INTEGER,
    entry_at INTEGER, entry TEXT, stop TEXT, tp1 TEXT, tp2 TEXT, checked INTEGER,
    PRIMARY KEY(symbol, week));
"""


def stamp(t):
    return datetime.fromtimestamp(t, WITA).strftime("%d/%m %H:%M")


def notice(symbol, direction, title, when, text):
    return (f"<b>{title}</b>\n<b>{symbol} · {direction}</b>  ·  Monday CRT\n"
            f"{stamp(when)} WITA\n\n{text}\n\n"
            f'<a href="https://www.binance.com/en/futures/{symbol}">Buka chart Binance ↗</a>')


def outcome(bars, direction, entry_at, checked, phase, stop, tp1, tp2):
    """Return only the latest transition, including when backfilling after restart."""
    event_at = None
    long = direction == "LONG"
    for b in bars:
        if b.end <= checked:
            continue
        if b.end != checked + STEP:
            return "UNVERIFIED", b.end
        checked = b.end
        hit_stop = b.low <= stop if long else b.high >= stop
        hit_first = b.high >= tp1 if long else b.low <= tp1
        hit_final = b.high >= tp2 if long else b.low <= tp2
        new_target = hit_final or (phase == "READY" and hit_first)
        if hit_stop and new_target:
            return "AMBIGUOUS_HIT", b.end
        # A wick in the candle already open when the quote was read may predate it.
        if b.end - STEP < entry_at:
            if hit_stop and (b.close > stop if long else b.close < stop):
                return "UNVERIFIED", b.end
            if new_target:
                level = tp2 if hit_final else tp1
                if (long and b.close < level) or (not long and b.close > level):
                    return "UNVERIFIED", b.end
        if hit_stop:
            return ("SL_AFTER_TP1" if phase == "TP1_HIT" else "SL_HIT"), b.end
        if hit_final:
            return "TP2_HIT", b.end
        if new_target:
            phase, event_at = "TP1_HIT", b.end
    return phase, event_at


def follow(db, symbol, now, bars, notify):
    row = db.execute(
        "SELECT week,direction,entry_at,checked,phase,entry,stop,tp1,tp2 FROM watches "
        "WHERE symbol=? AND phase IN ('READY','TP1_HIT')", (symbol,)).fetchone()
    if not row:
        return False
    week, direction, entered, checked, phase, entry, stop, tp1, tp2 = row
    key = f"{symbol}:{week}"
    if not db.execute("SELECT 1 FROM deliveries WHERE id=? AND status IN ('SENT','DRY_RUN')",
                      (key,)).fetchone():
        # An uncertain entry must not generate orphan TP/SL messages.
        with db:
            db.execute("UPDATE watches SET phase='UNKNOWN' WHERE symbol=? AND week=?",
                       (symbol, week))
        return False
    closed = [b for b in bars if checked < b.end <= now]
    if not closed:
        return True
    new, at = outcome(closed, direction, entered, checked, phase,
                      Decimal(stop), Decimal(tp1), Decimal(tp2))
    if at is None:
        with db:
            db.execute("UPDATE watches SET checked=? WHERE symbol=? AND week=?",
                       (closed[-1].end, symbol, week))
        return True
    titles = {
        "TP1_HIT": ("🎯 TP1 HIT", "TP1 tersentuh. Pemantauan berlanjut ke TP2 atau SL awal."),
        "TP2_HIT": ("🏁 TP2 HIT", "TP1 dan TP2 tercapai. Pemantauan selesai."),
        "SL_HIT": ("🛑 SL HIT", "Harga mencapai SL sebelum TP1. Pemantauan selesai."),
        "SL_AFTER_TP1": ("🛑 SL HIT", "Setelah TP1, harga mencapai SL awal. Pemantauan selesai."),
        "AMBIGUOUS_HIT": ("⚠️ Urutan tidak pasti", "Target dan SL tersentuh dalam satu candle. "
                          "Urutannya tidak diketahui. Pemantauan dihentikan."),
        "UNVERIFIED": ("⚠️ Hasil tidak pasti", "Riwayat setelah sinyal tidak cukup untuk memastikan "
                       "urutan harga. Pemantauan dihentikan."),
    }
    title, note = titles[new]
    body = (f"{note}\n\nSimulasi sejak {stamp(entered)} WITA\n"
            f"Entry acuan  <code>{price(entry)}</code>\n"
            f"TP1  <code>{price(tp1)}</code>  ·  TP2  <code>{price(tp2)}</code>\n"
            f"SL  <code>{price(stop)}</code>\n<i>Berdasarkan candle 15m tertutup.</i>")

    def save():
        db.execute("UPDATE watches SET phase=?,checked=? WHERE symbol=? AND week=?",
                   (new, closed[-1].end, symbol, week))

    if now - at < STEP:
        notify(f"{key}:{new}", notice(symbol, direction, title, at, body), save)
    else:
        with db:
            save()
    return True


def progress(db, symbol, now, decision, bars, notify, *, paper_mode=False):
    week = monday(now)
    key = f"{symbol}:{week}"
    prior = db.execute("SELECT status FROM deliveries WHERE id=?", (key,)).fetchone()
    if (not paper_mode and follow(db, symbol, now, bars, notify)) or (prior and prior[0] != "FAILED"):
        if decision.message or decision.code in ("WAIT_ENTRY_BAND", "WIDE_SPREAD"):
            return "DUPLICATE"
        return decision.code
    setup = decision.setup
    if decision.message:
        direction = decision.code
        levels = decision.levels
        target = levels.high if setup.side == 1 else levels.low

        def ready():
            if paper_mode:
                return
            db.execute("INSERT OR REPLACE INTO watches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (symbol, week, "READY", direction, setup.confirmed, now, str(setup.quote),
                        str(setup.stop), str(levels.mid), str(target), now // STEP * STEP))

        result = notify(key, decision.message, ready)
        return direction if result in ("SENT", "DRY_RUN") else result

    previous = db.execute("SELECT phase,direction,confirmed FROM watches WHERE symbol=? AND week=?",
                          (symbol, week)).fetchone()
    if paper_mode and decision.code in ("WAIT_ENTRY_BAND", "WIDE_SPREAD", "LOW_RR_QUOTE") and (
            previous is None or previous[0] == "DETECTED" and previous[2] == setup.confirmed):
        direction = "LONG" if setup.side == 1 else "SHORT"
        def waiting():
            db.execute("INSERT INTO watches(symbol,week,phase,direction,confirmed) "
                       "VALUES (?,?,'WAITING',?,?) ON CONFLICT(symbol,week) DO UPDATE SET phase='WAITING'",
                       (symbol, week, direction, setup.confirmed))
        notify(key + ":waiting", notice(symbol, direction, "⏳ WAITING ENTRY", now,
                                        REASONS[decision.code] + "\nTunggu Entry Ready. "
                                        f"Valid sampai {stamp(setup.expires)} WITA."), waiting)
        return decision.code
    if (previous is None and decision.code == "WAIT_RETEST" and setup
            and now - setup.confirmed < STEP):
        direction = "LONG" if setup.side == 1 else "SHORT"
        deadline = setup.confirmed + config.RETEST_SECONDS
        body = (f"Sweep  <code>{price(setup.extreme)}</code>\n"
                f"Batas direbut kembali  <code>{price(setup.edge)}</code>\n\n"
                f"<b>Belum ada sinyal entry · WAIT_RETEST</b>\nTunggu retest 15m pertama dan seluruh filter.\n"
                f"Batas retest  {stamp(deadline)} WITA")

        def detected():
            db.execute("INSERT INTO watches(symbol,week,phase,direction,confirmed) "
                       "VALUES (?,?,'DETECTED',?,?)", (symbol, week, direction, setup.confirmed))

        notify(key + ":setup", notice(symbol, direction, "👀 SETUP DETECTED",
                                      setup.confirmed, body), detected)
    elif previous and previous[0] in ("DETECTED", "WAITING"):
        _, direction, confirmed = previous
        replaced = setup is None or setup.confirmed != confirmed
        expired = decision.code in {"TP1_TOUCHED", "LOST_BOUNDARY", "RETEST_EXPIRED",
                                    "RETEST_LATE", "LOW_RR", "PRE_ENTRY_SL"}
        if replaced or expired:
            reason = "Konfirmasi lama sudah digantikan." if replaced else REASONS[decision.code]
            body = (f"Setup {stamp(confirmed)} WITA\n{reason}\n\n"
                    "Abaikan setup ini. Tidak ada sinyal balik otomatis.")

            def cancel():
                db.execute("UPDATE watches SET phase='INVALIDATED' WHERE symbol=? AND week=?",
                           (symbol, week))

            sent = db.execute("SELECT 1 FROM deliveries WHERE id IN (?,?) AND status IN ('SENT','DRY_RUN')",
                              (key + ":setup", key + ":waiting")).fetchone()
            if sent and now - confirmed <= config.RETEST_SECONDS + config.ENTRY_SECONDS + STEP:
                notify(key + ":cancel", notice(symbol, direction, "🚫 ENTRY INVALIDATED", now, body), cancel)
            else:
                with db:
                    cancel()
    return decision.code
