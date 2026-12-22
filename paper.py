"""Quote-driven paper execution and additive persistence."""

from decimal import Decimal as D
from typing import Protocol

from risk import adjusted, settings
from strategy import STEP
import config


SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_signals(
 id TEXT PRIMARY KEY, symbol TEXT NOT NULL, side INTEGER, sent_at INTEGER,
 price TEXT, stop TEXT, tp1 TEXT, tp2 TEXT, confirmed INTEGER, expires INTEGER);
CREATE TRIGGER IF NOT EXISTS paper_signal_no_update BEFORE UPDATE ON paper_signals
 BEGIN SELECT RAISE(ABORT,'immutable signal'); END;
CREATE TRIGGER IF NOT EXISTS paper_signal_no_delete BEFORE DELETE ON paper_signals
 BEGIN SELECT RAISE(ABORT,'immutable signal'); END;
CREATE TABLE IF NOT EXISTS paper_trades(
 id TEXT PRIMARY KEY REFERENCES paper_signals(id), status TEXT NOT NULL,
 filled_at INTEGER, closed_at INTEGER, entry TEXT, qty TEXT, remaining TEXT,
 risk TEXT, mark TEXT, checked INTEGER, funded INTEGER, taker TEXT, slip TEXT, rate TEXT,
 reason TEXT);
CREATE TABLE IF NOT EXISTS paper_fills(
 trade_id TEXT, kind TEXT, stamp INTEGER, price TEXT, qty TEXT,
 fee TEXT, funding TEXT, pnl TEXT, PRIMARY KEY(trade_id,kind,stamp));
CREATE TABLE IF NOT EXISTS pre_entry_veto(
 symbol TEXT, confirmed INTEGER, PRIMARY KEY(symbol,confirmed));
"""


def migrate(db):
    db.executescript(SCHEMA)
    with db:
        db.execute("""INSERT OR IGNORE INTO paper_signals(id,symbol,side,sent_at)
            SELECT d.id, substr(d.id,1,instr(d.id,':')-1),
                   CASE a.direction WHEN 'LONG' THEN 1 WHEN 'SHORT' THEN -1 END, a.stamp
            FROM deliveries d LEFT JOIN alert_info a ON a.id=d.id
            WHERE d.status='SENT' AND substr(d.id,1,instr(d.id,':')-1) LIKE '%USDT'
            AND substr(d.id,instr(d.id,':')+1) <> ''
            AND substr(d.id,instr(d.id,':')+1) NOT GLOB '*[^0-9]*'""")
        db.execute("""INSERT OR IGNORE INTO paper_trades(id,status,reason)
            SELECT id,'LEGACY','Alert lama tanpa fill terverifikasi' FROM paper_signals
            WHERE expires IS NULL""")


class ExecutionAdapter(Protocol):
    def accept(self, db, key, symbol, now, decision): ...
    def advance(self, db, symbol, now, decision, bars, quote, live=None): ...


def ledger(db, key):
    return sum((D(pnl) for pnl, in db.execute(
        "SELECT pnl FROM paper_fills WHERE trade_id=?", (key,))), D(0))


def fill(db, key, kind, stamp, price, qty, fee, funding, pnl):
    db.execute("INSERT INTO paper_fills VALUES (?,?,?,?,?,?,?,?)",
               (key, kind, stamp, *map(str, (price, qty, fee, funding, pnl))))


def balance(db):
    capital = settings()[0]
    return capital + sum((D(pnl) for pnl, in db.execute(
        "SELECT f.pnl FROM paper_fills f JOIN paper_trades t ON t.id=f.trade_id "
        "WHERE t.status IN ('OPEN','CLOSED')")), D(0))


class PaperExecution:
    def accept(self, db, key, symbol, now, decision):
        setup, levels = decision.setup, decision.levels
        target = levels.high if setup.side == 1 else levels.low
        db.execute("INSERT OR IGNORE INTO paper_signals VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (key, symbol, setup.side, now, str(setup.quote), str(setup.stop),
                    str(levels.mid), str(target), setup.confirmed, setup.expires))
        db.execute("INSERT OR IGNORE INTO paper_trades(id,status) VALUES (?,'PENDING')", (key,))

    def advance(self, db, symbol, now, decision, bars, quote, live=None):
        events = []
        def emit(key, event, reason=""):
            events.append((key, event, reason))
        with db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT s.*,t.status,t.filled_at,t.entry,t.qty,t.remaining,t.checked,t.funded,"
                "t.taker,t.slip,t.rate FROM paper_signals s JOIN paper_trades t USING(id) "
                "WHERE s.symbol=? AND t.status IN ('PENDING','OPEN') ORDER BY sent_at,id",
                (symbol,)).fetchall()
            for row in rows:
                self._advance(db, row, now, decision, bars, quote, live, emit)
        return events

    def _advance(self, db, row, now, decision, bars, quote, live, emit):
        (key, _, side, sent, signal, stop, tp1, tp2, confirmed, expires, state,
         filled, entry, qty, remaining, checked, funded, fee, slip, rate) = row
        stop, tp1, tp2 = map(D, (stop, tp1, tp2))

        def finish(status, reason):
            db.execute("UPDATE paper_trades SET status=?,closed_at=?,reason=? WHERE id=?",
                       (status, now, reason, key))
            emit(key, status, reason)

        fresh = quote and 0 <= now - quote.time <= config.QUOTE_MAX_SECONDS and 0 < quote.bid <= quote.ask
        if state == "PENDING":
            if now > expires:
                return finish("MISSED", "Batas entry lewat sebelum fill")
            if decision.code in {"TP1_TOUCHED", "PRE_ENTRY_SL", "LOST_BOUNDARY", "RETEST_EXPIRED",
                                  "RETEST_LATE", "MONDAY_WITA", "RANGE_UNLOCKED"} or (
                    decision.setup and decision.setup.confirmed != confirmed):
                return finish("CANCELLED", decision.code)
            if not fresh or quote.time <= sent or not decision.message or decision.setup.confirmed != confirmed:
                return
            if (decision.setup.stop != stop or decision.levels.mid != tp1
                    or (decision.levels.high if side == 1 else decision.levels.low) != tp2):
                return finish("CANCELLED", "Level berubah sejak alert")
            _, risk_fraction, _, fee, slip, rate = settings()
            entry = adjusted(quote.ask if side == 1 else quote.bid, side, slip)
            stop_fill = adjusted(stop, -side, slip)
            per_unit = side * (entry - stop_fill) + fee * (entry + stop_fill)
            cash = balance(db)
            reserved = sum((D(p)*D(q) for p,q in db.execute(
                "SELECT entry,remaining FROM paper_trades WHERE status='OPEN'")), D(0))
            qty = min(cash * risk_fraction / per_unit, (cash - reserved) / (entry*(1+fee)))
            if qty <= 0:
                return finish("MISSED", "Modal virtual tersedia tidak cukup")
            cost = entry * qty * fee
            fill(db, key, "ENTRY", quote.time, entry, qty, cost, 0, -cost)
            db.execute("""UPDATE paper_trades SET status='OPEN',filled_at=?,entry=?,qty=?,remaining=?,
                       risk=?,mark=?,checked=?,funded=?,taker=?,slip=?,rate=? WHERE id=?""",
                       (quote.time, str(entry), str(qty), str(qty), str(qty*per_unit),
                        str(quote.bid if side == 1 else quote.ask), quote.time, quote.time//28800,
                        str(fee), str(slip), str(rate), key))
            emit(key, "FILLED", f"{entry:.10g} USDT · {qty:.8g} unit")
            return

        if not fresh or quote.time <= checked:
            return
        entry, qty, remaining, fee, slip, rate = map(D, (entry, qty, remaining, fee, slip, rate))
        mark = quote.bid if side == 1 else quote.ask
        stop_hit = side*(mark-stop) <= 0
        first = remaining == qty
        target_hit = side*(mark-(tp1 if first else tp2)) >= 0
        if live:
            adverse, favorable = (live.low, live.high) if side == 1 else (live.high, live.low)
            adverse_touch = side*(adverse-stop) <= 0 or stop_hit
            target_touch = side*(favorable-(tp1 if first else tp2)) >= 0 or target_hit
            if adverse_touch and target_touch:
                return finish("UNVERIFIED", "TP dan SL tersentuh pada candle yang sama")
        candle_end = (checked//STEP+1)*STEP
        lookup = {b.end: b for b in bars}
        for end in range(candle_end, quote.time+1, STEP):
            bar = lookup.get(end)
            # OHLC is a veto only. It cannot supply a fill or order of touches.
            if bar is None:
                return finish("UNVERIFIED", "Ada gap candle sejak quote terakhir")
            adverse, favorable = (bar.low, bar.high) if side == 1 else (bar.high, bar.low)
            touched_sl = side*(adverse-stop) <= 0
            touched_tp = side*(favorable-(tp1 if first else tp2)) >= 0
            if (touched_sl and not stop_hit) or (touched_tp and not target_hit) or (touched_sl and touched_tp):
                return finish("UNVERIFIED", "Candle menyentuh level tanpa urutan dan quote yang terverifikasi")
        for slot in range(funded+1, quote.time//28800+1):
            charge = side * remaining * entry * rate
            fill(db, key, "FUNDING", slot*28800, entry, remaining, 0, charge, -charge)
        db.execute("UPDATE paper_trades SET mark=?,checked=?,funded=? WHERE id=?",
                   (str(mark), quote.time, quote.time//28800, key))
        if not stop_hit and not target_hit:
            return
        final = side*(mark-tp2) >= 0
        kind = "SL" if stop_hit else "TP2" if final else "TP1"
        size = remaining if stop_hit or final else qty/2
        price = adjusted(mark, -side, slip)
        cost = price*size*fee
        fill(db, key, kind, quote.time, price, size, cost, 0, side*(price-entry)*size-cost)
        db.execute("UPDATE paper_trades SET remaining=? WHERE id=?", (str(remaining-size), key))
        if size == remaining:
            db.execute("UPDATE paper_trades SET status='CLOSED',closed_at=?,reason=? WHERE id=?",
                       (quote.time, kind, key))
        emit(key, kind, f"{price:.10g} USDT · Net tercatat {ledger(db,key):+.4f} USDT")
