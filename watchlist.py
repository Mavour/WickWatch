"""Durable membership. A new row ID invalidates all work from a previous membership."""

import threading
import time
import signal_queue

import config


SCHEMA = """
CREATE TABLE IF NOT EXISTS watchlist(
    generation INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT UNIQUE NOT NULL,
    bootstrap INTEGER NOT NULL DEFAULT 0, pending INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS migrations(name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS alert_info(
    id TEXT PRIMARY KEY, symbol TEXT, stamp INTEGER, direction TEXT,
    confirmed INTEGER, attempts INTEGER, retry_at INTEGER);
CREATE INDEX IF NOT EXISTS decision_symbol ON decisions(symbol, evaluated_at);
"""

# Serialise removal and the final send check for this symbol only.
locks = {}


def lock(symbol):
    return locks.setdefault(symbol, threading.RLock())


def seed(db):
    with db:
        if db.execute("INSERT OR IGNORE INTO migrations VALUES ('initial_watchlist')").rowcount:
            db.executemany("INSERT OR IGNORE INTO watchlist(symbol) VALUES (?)",
                           [(s,) for s in config.SYMBOLS])


def members(db):
    return dict(db.execute("SELECT symbol,generation FROM watchlist ORDER BY generation"))


def active(db, symbol, generation):
    return db.execute("SELECT 1 FROM watchlist WHERE symbol=? AND generation=?",
                      (symbol, generation)).fetchone() is not None


def match(raw, symbols):
    raw = raw.strip()
    if not raw:
        return None
    if raw in symbols:
        return raw
    name = raw.upper()
    if not name.endswith("USDT"):
        name += "USDT"
    if name in symbols:
        return name
    matches = [s for s in symbols if s.upper() == name]
    return matches[0] if len(matches) == 1 else None


def add(db, raw, contracts):
    current = match(raw, members(db))
    if current:
        return f"{current} sudah aktif."
    if len(members(db)) >= config.MAX_ASSETS:
        return f"Batas {config.MAX_ASSETS} aset aktif. Gunakan /remove dulu."
    symbol = match(raw, contracts())
    if not symbol:
        return "Kontrak USDT perpetual aktif dengan tick valid tidak ditemukan."
    with lock(symbol), db:
        added = db.execute("INSERT OR IGNORE INTO watchlist(symbol,bootstrap,pending) "
                           "SELECT ?,1,1 WHERE (SELECT COUNT(*) FROM watchlist) < ?",
                           (symbol, config.MAX_ASSETS)).rowcount
    if not added:
        return "Watchlist tidak berubah. Cek /coins."
    return f"✅ {symbol} aktif · DATA PENDING\nMengambil candle tertutup dan quote terbaru."


def remove(db, symbol):
    with lock(symbol), db:
        db.execute("DELETE FROM watchlist WHERE symbol=?", (symbol,))
        db.execute("UPDATE watches SET phase='REMOVED' WHERE symbol=? "
                   "AND phase IN ('DETECTED','WAITING','READY','TP1_HIT')", (symbol,))
        now = int(time.time())
        if signal_queue.get(db,"mode") == "split":
            db.execute("DELETE FROM entry_candidates WHERE symbol=?",(symbol,))
            for key, in db.execute("SELECT signal_id FROM execution_events WHERE symbol=? "
                                   "AND kind='ENTRY_READY' AND consumed_at IS NULL",(symbol,)).fetchall():
                signal_queue.put(db,key,symbol,"INVALIDATED",{"reason":"Dihapus dari watchlist"},now)
            db.execute("UPDATE paper_trades SET status='CANCELLED',closed_at=?,reason='Dihapus dari watchlist' "
                       "WHERE status IN ('WAIT_FILL','PENDING') AND NOT EXISTS "
                       "(SELECT 1 FROM venue_orders WHERE signal_id=paper_trades.id) AND id IN "
                       "(SELECT id FROM paper_signals WHERE symbol=?)",(now,symbol))
            return f"{symbol} dihapus. Posisi paper terbuka tetap dipantau."
        db.execute("UPDATE paper_trades SET status=CASE status WHEN 'PENDING' THEN 'CANCELLED' "
                   "ELSE 'UNVERIFIED' END,closed_at=?,reason='Dihapus dari watchlist' "
                   "WHERE status IN ('OPEN','PENDING') AND id IN "
                   "(SELECT id FROM paper_signals WHERE symbol=?)", (now, symbol))
    return f"{symbol} dihapus. Riwayat alert tetap tersimpan."


def coins(db):
    lines = [f"<b>Watchlist · {len(members(db))}/{config.MAX_ASSETS}</b>"]
    for symbol, pending in db.execute("SELECT symbol,pending FROM watchlist ORDER BY generation"):
        row = db.execute("SELECT code FROM decisions WHERE symbol=? ORDER BY rowid DESC LIMIT 1",
                         (symbol,)).fetchone()
        state = "DATA PENDING" if pending or not row else row[0]
        lines.append(f"{symbol} · {state}")
    return "\n".join(lines + ["\n/coin BTC · /add BTC · /remove BTC"])
