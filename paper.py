"""Quote-driven paper execution and additive persistence."""

from decimal import Decimal as D
from typing import Protocol

from strategy import STEP, WITA
from datetime import datetime
import signal_queue
import json
import config
from risk import adjusted, executable_entry, limits, quantize_step, settings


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
CREATE TABLE IF NOT EXISTS paper_margin(
 id TEXT PRIMARY KEY, leverage INTEGER, margin TEXT, notional TEXT, liq_estimate TEXT);
"""


def migrate(db):
    db.executescript(SCHEMA)
    with db:
        db.execute("""INSERT OR IGNORE INTO paper_signals(id,symbol,side,sent_at)
            SELECT d.id, substr(d.id,1,instr(d.id,':')-1),
                   CASE a.direction WHEN 'LONG' THEN 1 WHEN 'SHORT' THEN -1 END, a.stamp
            FROM deliveries d LEFT JOIN alert_info a ON a.id=d.id
            WHERE d.status='SENT' AND substr(d.id,1,instr(d.id,':')-1) LIKE '%USDT'
            AND NOT EXISTS (SELECT 1 FROM execution_events e
                            WHERE e.signal_id=d.id AND e.kind='ENTRY_READY')
            AND substr(d.id,instr(d.id,':')+1) <> ''
            AND substr(d.id,instr(d.id,':')+1) NOT GLOB '*[^0-9]*'""")
        db.execute("""INSERT OR IGNORE INTO paper_trades(id,status,reason)
            SELECT id,'LEGACY','Alert lama tanpa fill terverifikasi' FROM paper_signals
            WHERE expires IS NULL""")


class ExecutionAdapter(Protocol):
    def accept(self, db, key, symbol, now, decision): ...
    def advance(self, db, symbol, now, decision, bars, quote, live=None, rules=None): ...


def ledger(db, key):
    return sum((D(pnl) for pnl, in db.execute(
        "SELECT pnl FROM paper_fills WHERE trade_id=?", (key,))), D(0))


def fill(db, key, kind, stamp, price, qty, fee, funding, pnl):
    db.execute("INSERT INTO paper_fills VALUES (?,?,?,?,?,?,?,?)",
               (key, kind, stamp, *map(str, (price, qty, fee, funding, pnl))))


def fill_notice(db,key,event,now,note):
    kind, _, partial = event.partition(":")
    if kind not in {"FILLED","TP1","TP2","SL"}:
        return {}
    fill_row = db.execute("SELECT price,qty,pnl FROM paper_fills WHERE trade_id=? AND kind=? AND stamp=?",
                          (key,"ENTRY" if kind=="FILLED" else kind,now)).fetchone()
    if not fill_row:
        return {}
    price,qty,net = fill_row
    return dict(fill_price=price,fill_qty=qty,pnl=net if kind!="FILLED" else None,
                partial=bool(partial) or "IOC parsial" in note,stamp=now)


def balance(db, now=None):
    import settings_store
    capital = settings(db, now)[0]
    profile = settings_store._stored(db) or {}
    epoch = settings_store.cashflow_epoch(profile)
    return capital + sum((D(pnl) for pnl, in db.execute(
        "SELECT f.pnl FROM paper_fills f JOIN paper_trades t ON t.id=f.trade_id "
        "WHERE t.status IN ('OPEN','TP1_PARTIAL','CLOSED','UNVERIFIED') AND f.stamp>=?",(epoch,))), D(0))


def equity(db, now=None):
    return balance(db, now) + sum((D(q)*(side*(adjusted(D(mark),-side,D(slip))-D(entry))
                             -adjusted(D(mark),-side,D(slip))*D(fee))
                            for side,q,entry,mark,slip,fee in db.execute(
        "SELECT side,remaining,entry,mark,slip,taker FROM paper_trades JOIN paper_signals USING(id) "
        "WHERE status IN ('OPEN','TP1_PARTIAL')")), D(0))


def daily_equity_key(db, now):
    day_key = "equity:" + datetime.fromtimestamp(now,WITA).date().isoformat()
    import settings_store
    profile = settings_store._stored(db) or {}
    if profile.get("_capital_origin") == "owner":
        day_key += f":{profile['_capital_epoch']}"
    return day_key


def daily_blocked(db, now):
    current = equity(db, now)
    day_key = daily_equity_key(db, now)
    anchor = signal_queue.get(db,day_key)
    if anchor is None:
        signal_queue.set_value(db,day_key,current)
        anchor = current
    allowance_key = ":".join(day_key.split(":")[:2])+":loss_basis"
    basis = D(signal_queue.get(db,allowance_key,str(anchor)))
    signal_queue.set_value(db,allowance_key,basis)
    daily_loss = min(D(".02"),limits(db, now)[1])
    if current <= 0 or D(anchor)-current >= abs(basis)*daily_loss:
        signal_queue.set_value(db,"daily_kill",day_key)
    return signal_queue.get(db,"daily_kill") == day_key


def entry_budget(db, now=None):
    current = equity(db, now)
    open_rows = db.execute("SELECT entry,remaining,qty,risk,margin FROM paper_trades "
                           "LEFT JOIN paper_margin USING(id) WHERE status IN ('OPEN','TP1_PARTIAL')").fetchall()
    reserved = sum((D(margin)*D(left)/D(qty) if margin is not None else D(entry)*D(left)
                    for entry,left,qty,_,margin in open_rows),D(0))
    open_risk = sum((D(risk)*D(left)/D(qty) for _,left,qty,risk,_ in open_rows),D(0))
    return (max(D(0),min(current*min(D(".01"),settings(db, now)[1]),
                         current*min(D(".01"),limits(db, now)[0])-open_risk)),
            max(D(0),min(current,balance(db, now))-reserved))


class PaperExecution:
    def accept(self, db, key, symbol, now, decision):
        setup, levels = decision.setup, decision.levels
        target = levels.high if setup.side == 1 else levels.low
        db.execute("INSERT OR IGNORE INTO paper_signals VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (key, symbol, setup.side, now, str(setup.quote), str(setup.stop),
                    str(levels.mid), str(target), setup.confirmed, setup.expires))
        db.execute("INSERT OR IGNORE INTO paper_trades(id,status) VALUES (?,'PENDING')", (key,))

    def advance(self, db, symbol, now, decision, bars, quote, live=None, rules=None):
        events = []
        def emit(key, event, reason=""):
            events.append((key, event, reason))
        with db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT s.id,s.symbol,s.side,s.sent_at,s.price,s.stop,s.tp1,s.tp2,s.confirmed,s.expires,"
                "t.status,t.filled_at,t.entry,t.qty,t.remaining,t.checked,t.funded,"
                "t.taker,t.slip,t.rate,t.reason FROM paper_signals s JOIN paper_trades t USING(id) "
                "WHERE s.symbol=? AND t.status IN ('PENDING','WAIT_FILL','OPEN','TP1_PARTIAL') ORDER BY sent_at,id",
                (symbol,)).fetchall()
            for row in rows:
                if row[10] in ("PENDING","WAIT_FILL") and not signal_queue.monday_enabled(db):
                    signal_queue.terminate_pending(db,row[0],"CANCELLED",now,"STRATEGY_DISABLED")
                    continue
                self._advance(db, row, now, decision, bars, quote, live, rules, emit)
            if rules:
                daily_blocked(db,now)
                for key,event,note in events:
                    signal_queue.notice(db,f"paper:{key}:{event}",key,event,note,
                                        **fill_notice(db,key,event,now,note))
        return events

    def _advance(self, db, row, now, decision, bars, quote, live, rules, emit):
        (key, symbol, side, sent, signal, stop, tp1, tp2, confirmed, expires, state,
         filled, entry, qty, remaining, checked, funded, fee, slip, rate, prior_reason) = row
        stop, tp1, tp2 = map(D, (stop, tp1, tp2))

        def finish(status, reason):
            db.execute("UPDATE paper_trades SET status=?,closed_at=?,reason=? WHERE id=?",
                       (status, now, reason, key))
            emit(key, status, reason)

        fresh = quote and 0 <= now - quote.time <= config.QUOTE_MAX_SECONDS and 0 < quote.bid <= quote.ask
        if fresh and rules:
            fresh = now - quote.time <= 3
        if state in ("PENDING","WAIT_FILL"):
            def reject(reason):
                if rules:
                    signal_queue.reject(db,key,now,reason,quote)
            if now > expires:
                reject("EXPIRED")
                return finish("EXPIRED" if state == "WAIT_FILL" else "MISSED", "Batas entry lewat sebelum fill")
            if decision.code in {"TP1_TOUCHED", "PRE_ENTRY_SL", "LOST_BOUNDARY", "RETEST_EXPIRED",
                                  "RETEST_LATE", "MONDAY_WITA", "RANGE_UNLOCKED"} or (
                    decision.setup and decision.setup.confirmed != confirmed):
                reject(decision.code)
                return finish("CANCELLED", decision.code)
            if not fresh or quote.time <= sent or not decision.message or decision.setup.confirmed != confirmed:
                reject("STALE_QUOTE" if not fresh else decision.code if not decision.message else "ENTRY_LATENCY")
                return
            if signal_queue.get(db,"paused",False):
                reject("PAUSED")
                return
            if (decision.setup.stop != stop or decision.levels.mid != tp1
                    or (decision.levels.high if side == 1 else decision.levels.low) != tp2):
                return finish("CANCELLED", "Level berubah sejak alert")
            _, risk_fraction, _, fee, slip, rate = settings(db, now)
            entry = adjusted(quote.ask if side == 1 else quote.bid, side, slip)
            if rules:
                import settings_store
                profile = settings_store._stored(db)
                if profile and db.execute("SELECT 1 FROM paper_trades WHERE "
                        "status IN ('OPEN','TP1_PARTIAL') LIMIT 1").fetchone():
                    reject("MAX_POSITIONS")
                    return
                latency = limits(db, now)[3]
                if db.execute("SELECT 1 FROM execution_events WHERE signal_id=? AND "
                              "kind IN ('INVALIDATED','EXPIRED')",(key,)).fetchone():
                    return finish("CANCELLED","Setup dibatalkan oleh strategy worker")
                if quote.time < sent + latency:
                    reject("ENTRY_LATENCY")
                    return
                s = decision.setup
                original = db.execute("SELECT payload FROM execution_events WHERE signal_id=? "
                                      "AND kind='ENTRY_READY'",(key,)).fetchone()
                if original:
                    event = json.loads(original[0])
                    lower = max(s.entry_min,D(event["entry_min"]))
                    upper = min(s.entry_max,D(event["entry_max"]))
                else:
                    lower,upper = s.entry_min,s.entry_max
                if db.execute("SELECT 1 FROM paper_trades JOIN paper_signals USING(id) "
                              "WHERE symbol=? AND status IN ('OPEN','TP1_PARTIAL')",(symbol,)).fetchone():
                    return finish("REJECTED","Sudah ada posisi untuk aset ini")
                if daily_blocked(db,now):
                    return finish("REJECTED","Batas rugi harian paper tercapai")
                budget,cash = entry_budget(db, now)
                if budget <= 0 or cash <= 0:
                    return finish("REJECTED","Batas modal atau risiko portofolio")
                checked_entry = executable_entry(quote,now,s._replace(entry_min=lower,entry_max=upper,
                    expires=expires),tp2,rules.tick,rules=rules,risk_budget=budget,cash=cash,db=db,
                    settings_now=now,equity=equity(db,now),tp1=tp1)
                if checked_entry.reason != "OK":
                    reject(checked_entry.reason)
                    return
                entry,qty,per_unit = checked_entry.price,checked_entry.quantity,checked_entry.loss_per_unit
                desired = budget/per_unit if profile else min(budget/per_unit,cash/(entry*(1+fee)))
            else:
                stop_fill = adjusted(stop,-side,slip)
                per_unit = side*(entry-stop_fill)+fee*(entry+stop_fill)
                cash = balance(db)
                reserved = sum((D(p)*D(q) for p,q in db.execute(
                    "SELECT entry,remaining FROM paper_trades WHERE status IN ('OPEN','TP1_PARTIAL')")),D(0))
                qty = min(cash*risk_fraction/per_unit,(cash-reserved)/(entry*(1+fee)))
            if qty <= 0:
                return finish("MISSED", "Modal virtual tersedia tidak cukup")
            cost = entry * qty * fee
            fill(db, key, "ENTRY", now, entry, qty, cost, 0, -cost)
            if rules and profile:
                db.execute("INSERT INTO paper_margin VALUES (?,?,?,?,?)",
                           (key,checked_entry.leverage,str(checked_entry.margin),str(checked_entry.notional),
                            str(checked_entry.liq_price) if checked_entry.liq_price is not None else None))
            db.execute("""UPDATE paper_trades SET status='OPEN',filled_at=?,entry=?,qty=?,remaining=?,
                       risk=?,mark=?,checked=?,funded=?,taker=?,slip=?,rate=? WHERE id=?""",
                       (now, str(entry), str(qty), str(qty), str(qty*per_unit),
                        str(quote.bid if side == 1 else quote.ask), quote.time, quote.time//28800,
                        str(fee), str(slip), str(rate), key))
            partial = " · IOC parsial, sisa dibatalkan" if rules and qty < quantize_step(desired,rules.step) else ""
            emit(key, "FILLED", f"{entry:.10g} USDT · {qty:.8g} unit · fee {cost:.6f} USDT{partial}")
            return

        if not fresh or quote.time <= checked:
            return
        entry, qty, remaining, fee, slip, rate = map(D, (entry, qty, remaining, fee, slip, rate))
        mark = quote.bid if side == 1 else quote.ask
        stop_hit = side*(mark-stop) <= 0
        half = quantize_step(qty/2,rules.step) if rules else qty/2
        first = remaining > qty-half
        target_hit = side*(mark-(tp1 if first else tp2)) >= 0
        latched = prior_reason in ("SL_LIQUIDATING","TP2_LIQUIDATING")
        if latched:
            stop_hit = prior_reason == "SL_LIQUIDATING"
            target_hit = not stop_hit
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
        final = side*(mark-tp2) >= 0 or prior_reason == "TP2_LIQUIDATING"
        kind = "SL" if stop_hit else "TP2" if final else "TP1"
        size = remaining if stop_hit or final else remaining-(qty-half)
        price = adjusted(mark, -side, slip)
        if rules:
            price = quantize_step(price,rules.tick,up=side==-1)
            depth_qty = quote.bid_qty if side == 1 else quote.ask_qty
            fingerprint = [str(mark),str(depth_qty),quote.sequence]
            if signal_queue.get(db,"depth:"+key) == fingerprint:
                return
            visible = depth_qty*limits(db, now)[2]
            size = quantize_step(min(size,visible),rules.step)
            if size <= 0:
                if remaining < rules.step:
                    return finish("UNVERIFIED","Sisa posisi lama di bawah step size")
                return
        cost = price*size*fee
        fill(db, key, kind, now, price, size, cost, 0, side*(price-entry)*size-cost)
        if rules:
            signal_queue.set_value(db,"depth:"+key,fingerprint)
        db.execute("UPDATE paper_trades SET remaining=? WHERE id=?", (str(remaining-size), key))
        if size == remaining:
            db.execute("UPDATE paper_trades SET status='CLOSED',closed_at=?,reason=? WHERE id=?",
                       (now, kind, key))
        elif rules:
            status = "TP1_PARTIAL" if kind == "TP1" else state
            reason = f"{kind}_LIQUIDATING" if kind in ("SL","TP2") else "TP1"
            db.execute("UPDATE paper_trades SET status=?,reason=? WHERE id=?", (status,reason,key))
        event = f"{kind}:{quote.time}" if rules and size < remaining else kind
        emit(key, event, f"{price:.10g} USDT · {size:.8g} unit · fee {cost:.6f} USDT · Net {ledger(db,key):+.4f} USDT")
