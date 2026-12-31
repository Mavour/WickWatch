"""Durable strategy-to-executor outbox, on the existing paper journal database."""

import json

from risk import net_rr

VERSION = "monday-crt-1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS execution_events(
 event_id TEXT PRIMARY KEY, signal_id TEXT NOT NULL, symbol TEXT NOT NULL,
 kind TEXT NOT NULL, payload TEXT NOT NULL, recorded_at INTEGER NOT NULL, consumed_at INTEGER);
CREATE INDEX IF NOT EXISTS execution_pending ON execution_events(consumed_at,recorded_at);
CREATE TABLE IF NOT EXISTS execution_kv(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS execution_notices(
 id TEXT PRIMARY KEY, trade_id TEXT, event TEXT, note TEXT, done INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS venue_orders(
 client_id TEXT PRIMARY KEY, signal_id TEXT, symbol TEXT, role TEXT, request TEXT,
 status TEXT, exchange_id TEXT, response TEXT, stamp INTEGER, UNIQUE(signal_id,role));
CREATE TABLE IF NOT EXISTS entry_candidates(
 id TEXT PRIMARY KEY, symbol TEXT NOT NULL, reclaim INTEGER NOT NULL,
 retest INTEGER NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS entry_rejections(
 seq INTEGER PRIMARY KEY, id TEXT NOT NULL, stamp INTEGER NOT NULL,
 quote_id INTEGER NOT NULL, reason TEXT NOT NULL, UNIQUE(id,stamp,quote_id,reason));
CREATE INDEX IF NOT EXISTS entry_rejections_id ON entry_rejections(id,seq DESC);
CREATE TABLE IF NOT EXISTS pre_entry_stop_audit(
 symbol TEXT NOT NULL, reclaim INTEGER NOT NULL, code TEXT NOT NULL, stamp INTEGER NOT NULL,
 payload TEXT NOT NULL, PRIMARY KEY(symbol,reclaim,code));
CREATE TABLE IF NOT EXISTS crt_shadow(
 id TEXT PRIMARY KEY, symbol TEXT NOT NULL, policy TEXT NOT NULL, reclaim INTEGER NOT NULL,
 first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, code TEXT NOT NULL, executable_at INTEGER,
 expires INTEGER);
CREATE TRIGGER IF NOT EXISTS execution_event_immutable BEFORE UPDATE OF
 event_id,signal_id,symbol,kind,payload,recorded_at ON execution_events
 BEGIN SELECT RAISE(ABORT,'immutable execution event'); END;
"""


def put(db, signal_id, symbol, kind, data, now):
    return db.execute("INSERT OR IGNORE INTO execution_events VALUES (?,?,?,?,?,?,NULL)",
               (f"{signal_id}:{kind}", signal_id, symbol, kind,
                json.dumps(data, sort_keys=True, default=str), now)).rowcount


def reject(db, key, now, reason, quote=None):
    db.execute("INSERT OR IGNORE INTO entry_rejections(id,stamp,quote_id,reason) VALUES (?,?,?,?)",
               (key,now,getattr(quote,"sequence",0) or getattr(quote,"time",0),reason))


def notice(db, ident, trade, event, note, **data):
    body = json.dumps(dict(note=note,**data),default=str) if data else note
    db.execute("INSERT OR IGNORE INTO execution_notices(id,trade_id,event,note) VALUES (?,?,?,?)",
               (ident,trade,event,body))


def entry_stop_audit(db, symbol, now, decision, quote, *, market_data=None, quotes_source=None):
    from strategy import Decision, SL_WORKING_TYPE
    setup = decision.setup
    if not setup:
        return decision
    if decision.stop_evidence and db.execute(
            "SELECT 1 FROM paper_signals JOIN paper_trades USING(id) WHERE symbol=? AND confirmed=? "
            "AND status IN ('OPEN','TP1_PARTIAL')",(symbol,setup.confirmed)).fetchone():
        return decision
    if decision.stop_evidence:
        data = dict(decision.stop_evidence,working_type=SL_WORKING_TYPE,side=setup.side,stop=setup.stop,
                    retest=setup.retest,bid=quote.bid if quote else None,ask=quote.ask if quote else None,
                    book_time=quote.time if quote else None,book_source=quotes_source,
                    last=None,last_time_ms=None,last_source=None,mark=None,mark_time_ms=None,mark_source=None)
        data.update(market_data or {})
        if data["source"]=="CONTRACT_AGG_TRADE" and data["candle_start"]==data.get("agg_candle_start"):
            data["trigger_time_ms"] = data.get("agg_low_time_ms" if setup.side==1 else "agg_high_time_ms")
        db.execute("INSERT OR IGNORE INTO pre_entry_stop_audit VALUES (?,?,?,?,?)",
                   (symbol,setup.confirmed,decision.code,now,json.dumps(data,default=str)))
    if decision.code != "PRE_ENTRY_SL" and db.execute(
            "SELECT 1 FROM pre_entry_stop_audit WHERE symbol=? AND reclaim=? AND code='PRE_ENTRY_SL'",
            (symbol,setup.confirmed)).fetchone():
        return Decision("PRE_ENTRY_SL",decision.levels,setup=setup)
    return decision


def observe_crt(db, symbol, now, bars, book, tick, *, live=None, rules=None, baseline=None):
    from strategy import cycle_id, evaluate
    for policy, decision in (
        ("multi",baseline if baseline is not None else evaluate(symbol,now,bars,book,tick,live=live,rules=rules)),
        ("daily",evaluate(symbol,now,bars,book,tick,live=live,rules=rules,daily=True))
    ):
        if decision.setup is None:
            continue
        key = cycle_id(symbol,now,decision,policy)
        db.execute("INSERT INTO crt_shadow VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                   "last_seen=excluded.last_seen,code=excluded.code,expires=excluded.expires,"
                   "executable_at=COALESCE(crt_shadow.executable_at,excluded.executable_at)",
                   (key,symbol,policy,decision.setup.confirmed,now,now,decision.code,
                    now if decision.message else None,decision.setup.expires))


def candidate(db, key, symbol, now, decision, invalid):
    setup = decision.setup
    if decision.code in invalid:
        if db.execute("DELETE FROM entry_candidates WHERE id=?",(key,)).rowcount:
            reject(db,key,now,"EXPIRED" if decision.code=="RETEST_EXPIRED" else decision.code)
        return
    if setup and setup.retest is not None and now <= setup.expires and decision.code != "LOW_RR":
        if db.execute("SELECT 1 FROM execution_events WHERE event_id=? UNION ALL "
                      "SELECT 1 FROM paper_signals WHERE id=?",(key+":ENTRY_READY",key)).fetchone():
            reject(db,key,setup.retest,"WEEKLY_ID_USED")
            return
        db.execute("INSERT INTO entry_candidates VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE "
                   "SET reclaim=excluded.reclaim,retest=excluded.retest,expires=excluded.expires "
                   "WHERE excluded.reclaim>entry_candidates.reclaim",
                   (key,symbol,setup.confirmed,setup.retest,setup.expires))


def get(db, key, default=None):
    row = db.execute("SELECT value FROM execution_kv WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_value(db, key, value):
    db.execute("INSERT INTO execution_kv VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value, default=str)))


def monday_enabled(db):
    return get(db,"strategy:MONDAY_CRT","PAPER") == "PAPER"


class SignalPublisher:
    def accept(self, db, key, symbol, now, decision, *, evaluated_at=None, venue_fee=None):
        s = decision.setup
        target = decision.levels.high if s.side == 1 else decision.levels.low
        reward, risk = s.side*(target-s.quote), s.side*(s.quote-s.stop)
        gross = reward/risk
        net = (net_rr(s.quote,s.stop,target,s.side,db=db,now=now) if venue_fee is None else
               (reward-venue_fee*(s.quote+target))/(risk+venue_fee*(s.quote+s.stop)))
        event = dict(signal_id=key, strategy_id="MONDAY_CRT", strategy_version=VERSION, symbol=symbol, direction=decision.code,
                     signal_timestamp=evaluated_at if evaluated_at is not None else now,
                     valid_until=s.expires, entry_reference=s.quote, entry_min=s.entry_min,
                     entry_max=s.entry_max, stop_loss=s.stop, tp1=decision.levels.mid, tp2=target,
                     rr_gross=gross, rr_net=net,
                     reclaim_timestamp=s.confirmed, retest_timestamp=s.retest)
        return put(db, key, symbol, "ENTRY_READY", event, now)


def publish(db, key, symbol, now, decision, venue_fee=None, *, notify=True, sizing=None):
    if not monday_enabled(db):
        return False
    if db.execute("SELECT 1 FROM paper_signals WHERE id=? UNION ALL "
                  "SELECT 1 FROM deliveries WHERE id=?",(key,key)).fetchone():
        return False
    if not SignalPublisher().accept(db,key,symbol,now,decision,venue_fee=venue_fee):
        return False
    db.execute("INSERT OR IGNORE INTO alert_info VALUES (?,?,?,?,?,1,0)",
               (key,symbol,now,decision.code,decision.setup.confirmed))
    db.execute("INSERT INTO execution_notices(id,trade_id,event,note,done) VALUES (?,?,'ENTRY_READY',?,?)",
               (key,key,decision.message,int(not notify)))
    if sizing:
        set_value(db,f"signal_sizing:{key}",sizing)
    db.execute("DELETE FROM entry_candidates WHERE id=?",(key,))
    return True


def validation_event(db, symbol, now, decision, invalid_codes):
    for key, payload in db.execute(
        "SELECT e.signal_id,e.payload FROM execution_events e LEFT JOIN paper_trades t ON t.id=e.signal_id "
        "WHERE e.symbol=? AND e.kind='ENTRY_READY' AND "
        "(t.id IS NULL OR t.status IN ('PENDING','WAIT_FILL'))", (symbol,)).fetchall():
        data = json.loads(payload)
        if now > data["valid_until"]:
            put(db, key, symbol, "EXPIRED", {"reason":"Entry window ended"}, now)
        elif decision.code in invalid_codes or (decision.setup and
                decision.setup.confirmed != data["reclaim_timestamp"]):
            put(db, key, symbol, "INVALIDATED", {"reason":decision.code}, now)


def consume(db, now):
    with db:
        db.execute("BEGIN IMMEDIATE")
        for key, in db.execute("SELECT id FROM entry_candidates WHERE expires<?",(now,)).fetchall():
            reject(db,key,now,"EXPIRED")
            db.execute("DELETE FROM entry_candidates WHERE id=?",(key,))
        rows = db.execute("SELECT event_id,kind,payload,recorded_at,signal_id FROM execution_events "
                          "WHERE consumed_at IS NULL ORDER BY recorded_at,rowid").fetchall()
        for event_id, kind, payload, at, key in rows:
            data = json.loads(payload)
            if kind == "ENTRY_READY":
                db.execute("INSERT OR IGNORE INTO paper_signals VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (key,data["symbol"],1 if data["direction"]=="LONG" else -1,at,
                            data["entry_reference"],data["stop_loss"],data["tp1"],data["tp2"],
                            data["reclaim_timestamp"],data["valid_until"]))
                db.execute("INSERT OR IGNORE INTO paper_trades(id,status,closed_at,reason) VALUES (?,?,?,?)",
                           (key,"WAIT_FILL",None,None))
            else:
                terminate_pending(db,key,"EXPIRED" if kind=="EXPIRED" else "CANCELLED",at,data["reason"])
            db.execute("UPDATE execution_events SET consumed_at=? WHERE event_id=?", (now,event_id))
        for key, in db.execute("SELECT id FROM paper_trades JOIN paper_signals USING(id) "
                               "WHERE status IN ('PENDING','WAIT_FILL') AND expires<?",(now,)).fetchall():
            terminate_pending(db,key,"EXPIRED",now,"Batas entry lewat sebelum fill")
        if not monday_enabled(db):
            for key, in db.execute("SELECT id FROM paper_trades WHERE status IN ('PENDING','WAIT_FILL')").fetchall():
                terminate_pending(db,key,"CANCELLED",now,"STRATEGY_DISABLED")


def terminate_pending(db,key,status,now,reason):
    if db.execute("UPDATE paper_trades SET status=?,closed_at=?,reason=? WHERE id=? "
                  "AND status IN ('WAIT_FILL','PENDING') AND NOT EXISTS "
                  "(SELECT 1 FROM venue_orders WHERE signal_id=? AND role='ENTRY' "
                  "AND status NOT IN ('REJECTED','NO_FILL','MISSING'))",
                  (status,now,reason,key,key)).rowcount:
        reject(db,key,now,"EXPIRED" if status == "EXPIRED" else reason)
        db.execute("INSERT OR IGNORE INTO execution_notices(id,trade_id,event,note) VALUES (?,?,?,?)",
                   (f"paper:{key}:{status}",key,status,reason))
