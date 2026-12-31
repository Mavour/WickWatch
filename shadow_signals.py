"""Durable simulated trades. No access to an execution adapter or order queue."""

from collections import Counter
from contextlib import closing
from datetime import datetime
from decimal import Decimal as D
import json
import sqlite3
import time

from atr_guard import wilder
from binance_futures import BinanceError, FuturesREST
from donchian import (BASE, CAPITAL, ENTRY_WINDOW, FEE, MONDAY, STRATEGIES, VERSION,
                      Position, execution_price, setup, size, touched, trailing)
from execution_mode import Mode
from realtime import contracts, parse_book
import signal_queue
from strategy import Bar, WITA

SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_signals(
 strategy_id TEXT NOT NULL, strategy_version TEXT NOT NULL, symbol TEXT NOT NULL,
 setup_at INTEGER NOT NULL, side INTEGER NOT NULL, atr TEXT, state TEXT NOT NULL,
 category TEXT, reason TEXT, signal_at INTEGER, filled_at INTEGER, closed_at INTEGER,
 position TEXT, expiry INTEGER, checked INTEGER, pending_exit TEXT,
 PRIMARY KEY(strategy_id,symbol,setup_at));
CREATE UNIQUE INDEX IF NOT EXISTS shadow_one_open ON shadow_signals(state) WHERE state='OPEN';
CREATE TABLE IF NOT EXISTS shadow_fills(
 strategy_id TEXT NOT NULL, strategy_version TEXT NOT NULL, symbol TEXT NOT NULL,
 setup_at INTEGER NOT NULL, kind TEXT NOT NULL, stamp INTEGER NOT NULL,
 price TEXT NOT NULL, quantity TEXT NOT NULL, fee TEXT NOT NULL,
 funding TEXT NOT NULL, pnl TEXT NOT NULL,
 PRIMARY KEY(strategy_id,symbol,setup_at,kind));
CREATE TABLE IF NOT EXISTS shadow_notices(
 id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, strategy_version TEXT NOT NULL,
 stamp INTEGER NOT NULL, message TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0);
"""


def migrate(db):
    db.executescript(SCHEMA)
    # Existing journal tables are Monday-only. Virtual columns preserve positional INSERTs.
    with db:
        db.execute("BEGIN IMMEDIATE")
        for table in ("decisions", "entry_candidates", "entry_rejections", "execution_events",
                      "execution_notices", "paper_signals", "paper_trades", "paper_fills", "watches",
                      "crt_shadow", "pre_entry_stop_audit", "alert_info"):
            columns = {r[1] for r in db.execute(f"PRAGMA table_xinfo({table})")}
            for name, value in (("strategy_id", MONDAY), ("strategy_version", signal_queue.VERSION)):
                if name not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT AS ('{value}') VIRTUAL")
        columns = {r[1] for r in db.execute("PRAGMA table_xinfo(deliveries)")}
        shadow_key = "id LIKE 'shadow:%'"
        monday_key = "id GLOB '*USDT:[0-9]*' AND (instr(id,':')=instr(id,'USDT:')+4 OR id LIKE 'paper:%' OR id LIKE 'venue:%')"
        if "strategy_id" not in columns:
            db.execute("ALTER TABLE deliveries ADD COLUMN strategy_id TEXT AS ("
                       f"CASE WHEN {shadow_key} THEN substr(id,8,instr(substr(id,8),':')-1) "
                       f"WHEN {monday_key} THEN '{MONDAY}' END) VIRTUAL")
        if "strategy_version" not in columns:
            db.execute("ALTER TABLE deliveries ADD COLUMN strategy_version TEXT AS ("
                       f"CASE WHEN strategy_id='{MONDAY}' THEN '{signal_queue.VERSION}' "
                       f"WHEN {shadow_key} THEN '{VERSION}' END) VIRTUAL")


def mode(db, strategy_id):
    return signal_queue.get(db, f"strategy:{strategy_id}", "PAPER" if strategy_id == MONDAY else "SHADOW")


def notice(db, key, version, now, text):
    strategy_id, symbol, stamp = key
    db.execute("INSERT OR IGNORE INTO shadow_notices(id,strategy_id,strategy_version,stamp,message) "
               "VALUES (?,?,?,?,?)", (f"shadow:{strategy_id}:{symbol}:{stamp}", strategy_id, version, now, text))


def monday_observation(db, symbol, now, decision):
    if mode(db, MONDAY) != "SHADOW" or not decision.message:
        return
    from display import telegram_alert
    notice(db, (MONDAY, symbol, decision.setup.retest), signal_queue.VERSION, now,
           telegram_alert(decision.message, "shadow"))


def flush(db, send, deliver):
    for key, message in db.execute("SELECT id,message FROM shadow_notices WHERE done=0 "
                                  "ORDER BY stamp,id LIMIT 10").fetchall():
        deliver(db, key, message, send)
        with db:
            db.execute("UPDATE shadow_notices SET done=1 WHERE id=?", (key,))


def observe(db, strategy_id, symbol, bars):
    spec = STRATEGIES[strategy_id]
    stamp = bars[-1].end
    atr = wilder(bars, 14)[-1]
    side = setup(spec, bars, atr)
    db.execute("INSERT OR IGNORE INTO shadow_signals("
               "strategy_id,strategy_version,symbol,setup_at,side,atr,state,category,reason) "
               "VALUES(?,?,?,?,?,?,?,?,?)", (strategy_id, VERSION, symbol, stamp, side, str(atr),
                                             "PENDING" if side else "NO_SETUP",
                                             None if side else "market", None if side else "NO_BREAKOUT"))


def book_valid(book, now, stamp, rules, quote_ms):
    return (book and stamp*1000 < quote_ms and 0 <= now-book.time <= 3
            and all(x.is_finite() and x > 0 for x in (book.bid, book.ask, book.bid_qty, book.ask_qty))
            and book.bid <= book.ask and not (book.bid % rules.tick or book.ask % rules.tick))


def fill(db, key, version, kind, stamp, p, price, funding=0):
    fee = price*p.qty*FEE
    pnl = (D(0) if kind == "ENTRY" else p.side*(price-p.entry)*p.qty) - fee + funding
    db.execute("INSERT INTO shadow_fills VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (key[0], version, key[1], key[2], kind, stamp, *map(str, (price,p.qty,fee,funding,pnl))))


def call_message(key, p, expiry):
    strategy_id, symbol, stamp = key
    spec = STRATEGIES[strategy_id]
    direction = "LONG" if p.side == 1 else "SHORT"
    target = (f"TP {p.target:f} · 2R bruto" if p.target is not None else
              "Trailing · Exit saat close 4H tembus channel lawan 10 candle")
    end = datetime.fromtimestamp(expiry, WITA).strftime("%d/%m %H:%M WITA") if expiry else "mengikuti SL/trailing"
    entry_until = datetime.fromtimestamp(stamp+ENTRY_WINDOW, WITA).strftime("%d/%m %H:%M:%S WITA")
    edge = "high" if p.side == 1 else "low"
    return (f"<b>{spec.badge} · SHADOW · {symbol} {direction}</b>\n"
            f"Close {spec.interval.upper()} menembus {edge} 20 candle sebelumnya\n"
            f"Entry simulasi {p.entry:f} · SL {p.stop:f} (1,5 ATR)\n{target}\n"
            f"Expiry entry {entry_until} · Expiry posisi {end}\n"
            "Setup batal bila jendela quote habis atau pemeriksaan risiko/sizing gagal.\n"
            "<i>Observasi simulasi. Tidak mengirim order.</i>")


def shadow_cash(db):
    return CAPITAL + sum((D(pnl) for pnl, in db.execute("SELECT pnl FROM shadow_fills")), D(0))


def shadow_day(db, now, equity):
    day = datetime.fromtimestamp(now,WITA).date().isoformat()
    key = f"shadow-equity:{day}"
    anchor = signal_queue.get(db,key)
    if anchor is None:
        anchor = equity
        signal_queue.set_value(db,key,anchor)
    if equity <= 0 or D(anchor)-equity >= D(anchor)*D(".02"):
        signal_queue.set_value(db,f"{key}:blocked",True)
    return signal_queue.get(db,f"{key}:blocked",False)


def risk_gate(db, now):
    if signal_queue.get(db, "paused", False):
        return "PAUSED"
    if db.execute("SELECT 1 FROM shadow_signals WHERE state='OPEN' UNION ALL "
                  "SELECT 1 FROM paper_trades WHERE status IN ('PENDING','WAIT_FILL','OPEN','TP1_PARTIAL') "
                  "LIMIT 1").fetchone():
        return "MAX_POSITIONS"
    if signal_queue.get(db, "venue_block"):
        return "VENUE_BLOCK"
    day = datetime.fromtimestamp(now, WITA).date().isoformat()
    if (str(signal_queue.get(db, "daily_kill", "")).startswith(f"equity:{day}")
            or str(signal_queue.get(db,"venue_daily_kill","")) == day):
        return "DAILY_LOSS"
    if shadow_day(db,now,shadow_cash(db)):
        return "DAILY_LOSS"
    return None


def enter(db, symbol, now, book, rules, quote_ms=None):
    quote_ms = quote_ms if quote_ms is not None else book.time*1000 if book else 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        candidates = db.execute("SELECT strategy_id,strategy_version,setup_at,side,atr FROM shadow_signals "
                                "WHERE symbol=? AND state='PENDING' ORDER BY setup_at,strategy_id", (symbol,)).fetchall()
        for strategy_id, version, stamp, side, atr in candidates:
            key = strategy_id, symbol, stamp
            spec = STRATEGIES[strategy_id]
            valid = rules and book_valid(book, now, stamp, rules, quote_ms)
            signal_at = book.time if valid and quote_ms < (stamp+ENTRY_WINDOW)*1000 else None
            if mode(db, strategy_id) == "OFF":
                category, reason = "risk", "OFF"
            elif not rules:
                category, reason = "sizing", "MISSING_FILTERS"
            elif signal_at is None and now >= stamp+ENTRY_WINDOW:
                category, reason = "market", "QUOTE_EXPIRED"
            elif not valid:
                continue
            else:
                reason = risk_gate(db, now)
                category = "risk"
                if not reason:
                    reference, depth = (book.ask, book.ask_qty) if side == 1 else (book.bid, book.bid_qty)
                    p = size(spec, side, reference, D(atr), rules, shadow_cash(db), BASE, depth)
                    if p:
                        expiry = book.time + spec.timeout if spec.timeout else None
                        payload = json.dumps(vars(p) | {"tick": rules.tick, "entry_ms":quote_ms}, default=str)
                        db.execute("UPDATE shadow_signals SET state='OPEN',signal_at=?,filled_at=?,"
                                   "position=?,expiry=?,checked=? WHERE strategy_id=? AND symbol=? AND setup_at=?",
                                   (signal_at,book.time,payload,expiry,book.time//60*60,*key))
                        fill(db, key, version, "ENTRY", book.time, p, p.entry)
                        notice(db, key, version, now, call_message(key, p, expiry))
                        continue
                    category, reason = "sizing", "LOT_OR_MIN_NOTIONAL"
            db.execute("UPDATE shadow_signals SET state='REJECTED',signal_at=?,category=?,reason=? "
                       "WHERE strategy_id=? AND symbol=? AND setup_at=?", (signal_at,category,reason,*key))


def candles(api, symbol, interval, seconds, end, limit, start=None):
    params = dict(symbol=symbol,interval=interval,endTime=end*1000-1,limit=limit)
    if start is not None:
        params["startTime"] = start*1000
    result = []
    for row in api.call("klines", **params):
        opening = int(row[0])//1000
        b = Bar(opening+seconds, *map(D,row[2:5]), D(row[1]))
        if (int(row[0]) != opening*1000 or opening % seconds or int(row[6])+1 != b.end*1000
                or b.end > end or not 0 < b.low <= min(b.open,b.close) <= max(b.open,b.close) <= b.high
                or (result and result[-1].end+seconds != b.end)):
            raise ValueError("Invalid or discontinuous closed candles")
        result.append(b)
    if not result or result[-1].end != end or (start is not None and result[0].end != start+seconds):
        raise ValueError("Missing closed candles")
    return result


def funding(api, symbol, left, right):
    total = D(0)
    while left < right:
        rows = api.call("funding_history", symbol=symbol, startTime=left+1, endTime=right, limit=1000)
        for row in rows:
            when = int(row["fundingTime"])
            price, rate = D(row["markPrice"]), D(row["fundingRate"])
            if row["symbol"] != symbol or not left < when <= right or price <= 0 or not rate.is_finite():
                raise ValueError("Invalid funding record")
            total += price*rate
            left = when
        if len(rows) < 1000:
            break
    return total


def entry_minute(api, symbol, start, end):
    if start >= end:
        return []
    trades = api.call("agg_trades",symbol=symbol,startTime=start,endTime=end-1,limit=1000)
    prices = [D(t["p"]) for t in trades if start <= t["T"] < end]
    while len(trades)==1000 and trades[-1]["T"] < end:
        next_id = int(trades[-1]["a"])+1
        trades = api.call("agg_trades",symbol=symbol,fromId=next_id,limit=1000)
        if trades and int(trades[0]["a"]) < next_id:
            raise ValueError("Aggregate trades did not advance")
        prices.extend(D(t["p"]) for t in trades if start <= t["T"] < end)
    return prices


def advance(db, api, now):
    row = db.execute("SELECT strategy_id,strategy_version,symbol,setup_at,position,filled_at,expiry,checked,pending_exit "
                     "FROM shadow_signals WHERE state='OPEN'").fetchone()
    if not row:
        return
    strategy_id, version, symbol, stamp, raw, entered, expiry, checked, pending = row
    key = strategy_id, symbol, stamp
    data = json.loads(raw, parse_float=D)
    tick = D(data.pop("tick"))
    entry_ms = data.pop("entry_ms",entered*1000)
    p = Position(**{k: D(v) if isinstance(v,str) else v for k,v in data.items()})
    end = min(now//60*60, checked+500*60)
    if end <= checked:
        return
    cash = shadow_cash(db)
    for bar in candles(api, symbol, "1m", 60, end, (end-checked)//60, checked):
        when = bar.end-60
        expiry_ms = entry_ms+STRATEGIES[strategy_id].timeout*1000 if expiry else None
        if pending:
            reason, ref, exit_at = pending, bar.open, when
        elif expiry_ms and expiry_ms <= when*1000:
            reason, ref, exit_at = "TIMEOUT", bar.open, when
        else:
            hit = touched(p, bar)
            inside_timeout = expiry_ms and expiry_ms < bar.end*1000
            if hit and (when*1000 < entry_ms or inside_timeout):
                prices = entry_minute(api,symbol,max(when*1000,entry_ms+1),
                                      min(bar.end*1000,expiry_ms) if expiry_ms else bar.end*1000)
                hit = touched(p, Bar(bar.end,max(prices),min(prices),prices[-1],prices[0])) if prices else None
            if inside_timeout and not hit:
                prices = entry_minute(api,symbol,expiry_ms,bar.end*1000)
                if prices:
                    hit = "TIMEOUT", prices[0]
            if hit:
                reason, ref = hit
                exit_at = expiry_ms//1000 if inside_timeout else bar.end
            else:
                if not expiry and bar.end % 14400 == 0:
                    spec = STRATEGIES[strategy_id]
                    series = candles(api, symbol, spec.interval, spec.seconds, bar.end, 11)
                    if len(series) != 11:
                        raise ValueError("Missing trailing history")
                    if trailing(series, p.side):
                        pending = "TRAIL"
                with db:
                    mark = execution_price(bar.close,-p.side,BASE,tick)
                    shadow_day(db,bar.end,cash+p.qty*(p.side*(mark-p.entry)-FEE*mark))
                    db.execute("UPDATE shadow_signals SET checked=?,pending_exit=? "
                               "WHERE strategy_id=? AND symbol=? AND setup_at=?", (bar.end,pending,*key))
                continue
        price = execution_price(ref, -p.side, BASE, tick)
        carry = -p.side*p.qty*funding(api, symbol, entry_ms, exit_at*1000)
        with db:
            fill(db, key, version, reason, exit_at, p, price, carry)
            shadow_day(db,exit_at,cash+p.qty*(p.side*(price-p.entry)-FEE*price)+carry)
            db.execute("UPDATE shadow_signals SET state='CLOSED',closed_at=?,reason=? "
                       "WHERE strategy_id=? AND symbol=? AND setup_at=?", (exit_at,reason,*key))
        return


def run(path, stop, symbols):
    api = FuturesREST(Mode("paper", path, "https://fapi.binance.com"))
    rules, refresh, checked_hour = {}, 0, None
    priority = {symbol:i for i,symbol in enumerate(symbols)}
    data_errors = (BinanceError, ValueError, ArithmeticError, KeyError, TypeError)
    with closing(sqlite3.connect(path,timeout=10)) as db:
        while not stop.is_set():
            now = int(time.time())
            error = None
            try:
                try:
                    advance(db, api, now)
                except data_errors as exc:
                    error = type(exc).__name__
                active = [(sid,spec) for sid,spec in STRATEGIES.items() if mode(db,sid) == "SHADOW"]
                if active and now//3600 != checked_hour:
                    for sid, spec in active:
                        end = now//spec.seconds*spec.seconds
                        if end != now//3600*3600:
                            continue
                        for symbol in symbols:
                            if db.execute("SELECT 1 FROM shadow_signals WHERE strategy_id=? AND symbol=? AND setup_at=?",
                                          (sid,symbol,end)).fetchone():
                                continue
                            if now-end > ENTRY_WINDOW:
                                with db:
                                    db.execute("INSERT OR IGNORE INTO shadow_signals(strategy_id,strategy_version,"
                                               "symbol,setup_at,side,state,category,reason) "
                                               "VALUES (?,?,?,?,0,'NO_SETUP','market','DATA_WINDOW_MISSED')",
                                               (sid,VERSION,symbol,end))
                                continue
                            try:
                                count = 30*86400//spec.seconds+1
                                bars = candles(api,symbol,spec.interval,spec.seconds,end,count)
                                if len(bars) != count:
                                    raise ValueError("Insufficient ATR history")
                                with db:
                                    if mode(db,sid) == "SHADOW":
                                        observe(db,sid,symbol,bars)
                            except data_errors as exc:
                                error = type(exc).__name__
                    if not error or now%3600 > ENTRY_WINDOW:
                        checked_hour = now//3600
                pending = db.execute("SELECT symbol,min(strategy_id) FROM shadow_signals WHERE state='PENDING' "
                                     "GROUP BY symbol").fetchall()
                if pending and now >= refresh:
                    rules = contracts(api.call("info")["symbols"])
                    refresh = now+300
                for symbol, _ in sorted(pending,key=lambda row:(row[1],priority[row[0]])):
                    raw = None
                    try:
                        raw = api.call("book",symbol=symbol) if symbol in rules else None
                        book = parse_book(raw) if raw else None
                        enter(db,symbol,int(time.time()),book,rules.get(symbol),raw["time"] if raw else None)
                    except data_errors as exc:
                        error = type(exc).__name__
                        enter(db,symbol,int(time.time()),None,rules.get(symbol))
            except (*data_errors, sqlite3.OperationalError) as exc:
                db.rollback()
                error = type(exc).__name__
            if signal_queue.get(db,"shadow_data_error") != error:
                with db:
                    signal_queue.set_value(db,"shadow_data_error",error)
            stop.wait(2)


def results(db, strategy_id, left):
    counts = db.execute("SELECT count(signal_at),count(filled_at),sum(state='REJECTED'),sum(state='CLOSED') "
                        "FROM shadow_signals WHERE strategy_id=? AND setup_at>=?",(strategy_id,left)).fetchone()
    trades = db.execute("""SELECT s.state,s.position,f.kind,f.price,f.quantity,f.fee,f.funding,f.pnl
        FROM shadow_signals s JOIN shadow_fills f USING(strategy_id,symbol,setup_at)
        WHERE s.strategy_id=? AND s.setup_at>=? ORDER BY s.closed_at,s.symbol,s.setup_at,f.stamp,f.kind""",
                        (strategy_id,left))
    closed, fees, carry, stress_cost = [], D(0), D(0), D(0)
    entry_pnl = D(0)
    for state, raw, kind, price, qty, fee, funding_paid, pnl in trades:
        fees += D(fee)
        carry += D(funding_paid)
        if state != "CLOSED":
            continue
        stress_cost += D(price)*D(qty)*D(".0003")
        if kind == "ENTRY":
            entry_pnl = D(pnl)
        else:
            closed.append((entry_pnl+D(pnl),D(json.loads(raw)["risk"])))
    return counts, closed, fees, carry, stress_cost


def daily(db, left, right):
    lines = []
    categories = ("market","risk","sizing","delivery")
    names = {MONDAY:"MONDAY CRT", **{sid:spec.badge for sid,spec in STRATEGIES.items()}}
    for sid, name in names.items():
        grouped = {category:Counter() for category in categories}
        if sid == MONDAY:
            from display import UNHEALTHY
            for code, n in db.execute("SELECT code,count(*) FROM decisions WHERE evaluated_at>=? AND evaluated_at<? "
                                      "GROUP BY code",(left,right)):
                if code in UNHEALTHY or code.startswith("WAIT_") or code in (
                        "NO_SWEEP","MONDAY_WITA","RANGE_UNLOCKED","DATA_PENDING","LOST_BOUNDARY"):
                    grouped["market"][code] += n
            for code, n in db.execute("SELECT reason,count(*) FROM entry_rejections WHERE stamp>=? AND stamp<? "
                                      "GROUP BY reason",(left,right)):
                category = ("sizing" if code in ("MIN_NOTIONAL","LOW_DEPTH","LOW_MARGIN","SL_TOO_CLOSE_TO_LIQUIDATION")
                            else "risk" if code in ("PAUSED","MAX_POSITIONS","DAILY_LOSS","ATR_FILTERED")
                            else "market")
                grouped[category][code] += n
            deliveries = db.execute("SELECT status,count(*) FROM deliveries JOIN alert_info USING(id) "
                                      "WHERE stamp>=? AND stamp<? GROUP BY status",(left,right))
        else:
            for category,reason,n in db.execute("SELECT category,reason,count(*) FROM shadow_signals "
                                               "WHERE strategy_id=? AND setup_at>=? AND setup_at<? "
                                               "AND category IS NOT NULL GROUP BY category,reason",(sid,left,right)):
                grouped[category][reason] += n
            deliveries = db.execute("SELECT COALESCE(d.status,'QUEUED'),count(*) FROM shadow_notices n "
                                    "LEFT JOIN deliveries d USING(id) WHERE n.strategy_id=? AND n.stamp>=? "
                                    "AND n.stamp<? GROUP BY 1",(sid,left,right))
        for status,n in deliveries:
            if status != "SENT":
                grouped["delivery"][status] += n
        parts = ["{} {}".format(category, ", ".join(f"{reason} {n}" for reason,n in counts.most_common(3)) or "—")
                 for category,counts in grouped.items()]
        lines.append(f"{name} · "+" · ".join(parts))
    error = signal_queue.get(db,"shadow_data_error")
    if error:
        lines.append(f"Feed Donchian · {error}")
    return "\n".join(lines)
