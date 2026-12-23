import json
from decimal import Decimal as D
from test_worker import RULES, sample
import bot, binance_execution as venue, signal_queue
from execution_mode import Mode, bind
from binance_futures import BinanceError

class RecoverExchange:
    """Configurable mock for recovery scenarios."""
    def __init__(self, book, **kw):
        self.requests = []
        self.book = book
        self.qty = D(kw.get("qty", 0))
        self.reject_sl = kw.get("reject_sl", False)
        self.sl_status = kw.get("sl_status", "NEW")
        self.sl_query = kw.get("sl_query", None)  # exception or dict
        self.tp2_query = kw.get("tp2_query", None)
        self.cancel_ok = kw.get("cancel_ok", True)
        self.orders = {}
        self.protects = {}
        self.fills = kw.get("fills", [])
        self.income = kw.get("income", [])

    def call(self, method, **p):
        self.requests.append((method, p))
        if method == "config":
            return dict(canTrade=True, dualSidePosition=False, multiAssetsMargin=False, uid=123)
        if method == "account":
            return {"assets":[dict(asset="USDT", marginBalance="100", availableBalance="100")]}
        if method == "positions":
            return [dict(symbol="METUSDT", positionAmt=str(self.qty), markPrice="100.1")] if self.qty else []
        if method in ("open", "algos"):
            return []
        if method == "symbol":
            return [{"leverage": 1}]
        if method == "commission":
            return {"takerCommissionRate": ".0005"}
        if method == "book":
            return dict(bidPrice=str(self.book.bid), askPrice=str(self.book.ask), bidQty="20", askQty="20", time=self.book.time*1000)
        if method == "klines":
            return [[p["startTime"], "0", "101", "100"]]
        if method == "order":
            if p.get("reduceOnly"):
                self.qty = D(0)
                return dict(orderId=99, status="FILLED", executedQty=str(abs(D(p["quantity"]))), avgPrice="100")
            self.qty = D(".5") if p["side"] == "BUY" else D("-.5")
            data = dict(orderId=1, status="FILLED", executedQty="0.5", avgPrice=p.get("price", "100"))
            self.orders[p["newClientOrderId"]] = data
            return data
        if method == "query":
            cid = p["origClientOrderId"]
            if cid in self.orders:
                return self.orders[cid]
            raise BinanceError(-2013)
        if method == "protect":
            if p["type"] == "STOP_MARKET" and self.reject_sl:
                raise BinanceError(-2021)
            cid = p["clientAlgoId"]
            algo_id = len(self.protects) + 10
            data = dict(algoId=algo_id, algoStatus=self.sl_status if p["type"] == "STOP_MARKET" else "NEW",
                        actualOrderId=str(algo_id))
            self.protects[cid] = data
            return data
        if method == "query_algo":
            cid = p["clientAlgoId"]
            # allow tests to target by role name contained in client id? not possible; use explicit map
            q = self.sl_query
            if q is not None and getattr(self, "_sl_cid", None) == cid:
                if isinstance(q, Exception):
                    raise q
                return q
            q2 = self.tp2_query
            if q2 is not None and getattr(self, "_tp2_cid", None) == cid:
                if isinstance(q2, Exception):
                    raise q2
                return q2
            if cid in self.protects:
                return self.protects[cid]
            raise BinanceError(-2013)
        if method == "cancel_algo":
            if not self.cancel_ok:
                raise BinanceError("TRANSPORT", unknown=True)
            cid = p["clientAlgoId"]
            data = dict(algoId=self.protects.get(cid, {}).get("algoId", 1), algoStatus="CANCELED", actualOrderId="")
            self.protects[cid] = data
            return data
        if method == "trades":
            return self.fills
        if method == "income":
            return self.income
        raise AssertionError((method, p))


def open_scenario(**kw):
    bars, book, d = sample(False)
    mode = Mode("demo", "telegram-demo.sqlite", "https://demo-fapi.binance.com",
                "wss://demo-fstream.binance.com", "key", "secret", "123",
                book.time-1000, D(".01"), D(".8"), D(".03"), 2, D(".0005"))
    db = bot.database(":memory:")
    bind(db, mode)
    db.executescript(venue.SCHEMA)
    key = f"METUSDT:{bot.monday(book.time)}"
    with db:
        assert signal_queue.publish(db, key, "METUSDT", book.time, d, venue_fee=mode.fee)
    signal_queue.consume(db, book.time)
    api = RecoverExchange(book, qty=D("0.5"), **kw)
    adapter = venue.BinanceExecution(mode, api, clock=lambda: book.time)
    result = api.call("order", newClientOrderId=venue.client_id(mode.name, key, "ENTRY"),
                      symbol="METUSDT", side="BUY", type="LIMIT", timeInForce="IOC",
                      price="100.10", quantity="0.5", newOrderRespType="RESULT")
    with db:
        db.execute("INSERT OR REPLACE INTO venue_orders VALUES (?,?,?,?,?,'FILLED','1',?,?)",
                   (venue.client_id(mode.name,key,"ENTRY"), key, "METUSDT", "ENTRY",
                    "{}", json.dumps(result), book.time))
        db.execute("UPDATE paper_trades SET status='OPEN',entry='100.10',qty='0.5',remaining='0.5',"
                   "filled_at=?,risk='1',mark='100.1',checked=?,taker='.0005',slip='0',rate='0' WHERE id=?",
                   (book.time, book.time, key))
    return db, key, book, d, api, adapter, mode


def test_recover_missing_sl_intent_places_protection():
    """Priority 1A: SL intent exists but exchange says -2013 => must protect, not just block."""
    db, key, book, d, api, adapter, mode = open_scenario()
    with db:
        db.execute("INSERT OR REPLACE INTO venue_orders VALUES (?,?,?,?,?,'INTENT',NULL,NULL,?)",
                   (venue.client_id(mode.name,key,"SL"), key, "METUSDT", "SL", "{}", book.time))
    adapter.recover(db, "METUSDT", book.time+2, RULES)
    assert signal_queue.get(db, "venue_block") is None
    protects = [(m, p) for m, p in api.requests if m == "protect"]
    assert any(p["type"] == "STOP_MARKET" for _, p in protects)
    sl = db.execute("SELECT status FROM venue_orders WHERE signal_id=? AND role='SL'", (key,)).fetchone()[0]
    assert sl == "NEW"


def test_recover_missing_sl_unknown_status_fails_closed():
    """Priority 1A: unknown SL status must not place duplicate / must fail closed."""
    db, key, book, d, api, adapter, mode = open_scenario()
    sl_cid = venue.client_id(mode.name,key,"SL")
    api._sl_cid = sl_cid
    api.sl_query = BinanceError("TRANSPORT", unknown=True)
    with db:
        db.execute("INSERT OR REPLACE INTO venue_orders VALUES (?,?,?,?,?,'INTENT',NULL,NULL,?)",
                   (sl_cid, key, "METUSDT", "SL", "{}", book.time))
    adapter.recover(db, "METUSDT", book.time+2, RULES)
    assert signal_queue.get(db, "venue_block") is not None
    # must not have placed a new protective order because status is unknown
    assert not any(m == "protect" for m, _ in api.requests)
    # position still exists on exchange in this scenario => no emergency close attempted except maybe none
    assert not any(m == "order" and p.get("reduceOnly") for m,p in api.requests)


def test_recover_tp2_missing_after_tp1_fill():
    """Priority 1B: TP1 filled 0.25 of 0.5, TP2 missing => place TP2 only for remaining."""
    db, key, book, d, api, adapter, mode = open_scenario()
    sl_id = venue.client_id(mode.name, key, "SL")
    tp1_id = venue.client_id(mode.name, key, "TP1")
    with db:
        db.execute("INSERT OR REPLACE INTO venue_orders VALUES (?,?,?,?,?,'NEW','10',?,?)",
                   (sl_id, key, "METUSDT", "SL", "{}", json.dumps({"algoId":10,"algoStatus":"NEW","actualOrderId":"10"}), book.time))
        db.execute("INSERT OR REPLACE INTO venue_orders VALUES (?,?,?,?,?,'FINISHED','11',?,?)",
                   (tp1_id, key, "METUSDT", "TP1", "{}", json.dumps({"algoId":11,"algoStatus":"FINISHED","actualOrderId":"11"}), book.time))
        db.execute("UPDATE paper_trades SET status='TP1_PARTIAL',remaining='0.25' WHERE id=?", (key,))
    api.qty = D("0.25")
    api.protects[sl_id] = {"algoId":10,"algoStatus":"NEW","actualOrderId":"10"}
    api.protects[tp1_id] = {"algoId":11,"algoStatus":"FINISHED","actualOrderId":"11"}
    adapter.recover(db, "METUSDT", book.time+2, RULES)
    assert signal_queue.get(db, "venue_block") is None
    protects = [(m,p) for m,p in api.requests if m == "protect"]
    assert len(protects) == 1
    assert protects[0][1]["type"] == "TAKE_PROFIT_MARKET"
    assert protects[0][1]["quantity"] == "0.25"
    assert protects[0][1]["clientAlgoId"] == venue.client_id(mode.name,key,"TP2")


def test_recover_sl_cancelled_triggers_emergency():
    db, key, book, d, api, adapter, mode = open_scenario()
    sl_id = venue.client_id(mode.name, key, "SL")
    with db:
        db.execute("INSERT OR REPLACE INTO venue_orders VALUES (?,?,?,?,?,'NEW','10',?,?)",
                   (sl_id, key, "METUSDT", "SL", "{}", json.dumps({"algoId":10,"algoStatus":"NEW","actualOrderId":"10"}), book.time))
    api.protects[sl_id] = {"algoId":10,"algoStatus":"CANCELED","actualOrderId":"10"}
    adapter.recover(db, "METUSDT", book.time+2, RULES)
    assert signal_queue.get(db, "venue_block") == "SL_NO_LONGER_ACTIVE"
    orders = [(m,p) for m,p in api.requests if m == "order" and p.get("reduceOnly")]
    assert len(orders) == 1
    assert orders[0][1]["quantity"] == "0.5"


def test_recover_manual_position_mismatch_blocks():
    db, key, book, d, api, adapter, mode = open_scenario()
    sl_id = venue.client_id(mode.name, key, "SL")
    with db:
        db.execute("INSERT OR REPLACE INTO venue_orders VALUES (?,?,?,?,?,'NEW','10',?,?)",
                   (sl_id, key, "METUSDT", "SL", "{}", json.dumps({"algoId":10,"algoStatus":"NEW","actualOrderId":"10"}), book.time))
    api.protects[sl_id] = {"algoId":10,"algoStatus":"NEW","actualOrderId":"10"}
    api.qty = D("1.0")
    adapter.recover(db, "METUSDT", book.time+2, RULES)
    assert signal_queue.get(db, "venue_block") == "MANUAL_POSITION_CHANGE"
