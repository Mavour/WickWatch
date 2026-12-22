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
CREATE TRIGGER IF NOT EXISTS execution_event_immutable BEFORE UPDATE OF
 event_id,signal_id,symbol,kind,payload,recorded_at ON execution_events
 BEGIN SELECT RAISE(ABORT,'immutable execution event'); END;
"""


def put(db, signal_id, symbol, kind, data, now):
    db.execute("INSERT OR IGNORE INTO execution_events VALUES (?,?,?,?,?,?,NULL)",
               (f"{signal_id}:{kind}", signal_id, symbol, kind,
                json.dumps(data, sort_keys=True, default=str), now))


def get(db, key, default=None):
    row = db.execute("SELECT value FROM execution_kv WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_value(db, key, value):
    db.execute("INSERT INTO execution_kv VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value, default=str)))


class SignalPublisher:
    def accept(self, db, key, symbol, now, decision, *, evaluated_at=None):
        s = decision.setup
        target = decision.levels.high if s.side == 1 else decision.levels.low
        gross = s.side * (target-s.quote) / (s.side*(s.quote-s.stop))
        event = dict(signal_id=key, strategy_version=VERSION, symbol=symbol, direction=decision.code,
                     signal_timestamp=evaluated_at if evaluated_at is not None else now,
                     valid_until=s.expires, entry_reference=s.quote, entry_min=s.entry_min,
                     entry_max=s.entry_max, stop_loss=s.stop, tp1=decision.levels.mid, tp2=target,
                     rr_gross=gross, rr_net=net_rr(s.quote,s.stop,target,s.side),
                     reclaim_timestamp=s.confirmed, retest_timestamp=s.retest)
        put(db, key, symbol, "ENTRY_READY", event, now)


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


def terminate_pending(db,key,status,now,reason):
    if db.execute("UPDATE paper_trades SET status=?,closed_at=?,reason=? WHERE id=? "
                  "AND status IN ('WAIT_FILL','PENDING')",(status,now,reason,key)).rowcount:
        db.execute("INSERT OR IGNORE INTO execution_notices(id,trade_id,event,note) VALUES (?,?,?,?)",
                   (f"paper:{key}:{status}",key,status,reason))
