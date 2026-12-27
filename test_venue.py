from decimal import Decimal as D
from unittest.mock import MagicMock

import pytest

import binance_execution as venue
from binance_futures import BinanceError, FuturesREST
import bot
from execution_mode import Mode, bind, load
import signal_queue
from test_worker import RULES, sample


class Exchange:
    def __init__(self, book, reject_sl=False, timeout=False):
        self.requests = []
        self.book, self.reject_sl, self.timeout = book, reject_sl, timeout
        self.qty = D(0)
        self.orders = {}

    def call(self, method, **p):
        self.requests.append((method,p))
        if method == "config":
            return dict(canTrade=True,dualSidePosition=False,multiAssetsMargin=False,uid=123)
        if method == "account":
            return {"assets":[dict(asset="USDT",marginBalance="100",availableBalance="100")]}
        if method == "positions":
            return ([dict(symbol="METUSDT",positionAmt=str(self.qty),markPrice="100.1")]
                    if self.qty else [])
        if method in ("open","algos"):
            return []
        if method == "symbol":
            return [{"leverage":1}]
        if method == "commission":
            return {"takerCommissionRate":".0005"}
        if method == "book":
            return dict(bidPrice=str(self.book.bid),askPrice=str(self.book.ask),bidQty="20",askQty="20",
                        time=self.book.time*1000)
        if method == "klines":
            return [[p["startTime"],"0","110","108"]] if self.book.ask>D(105) else [
                [p["startTime"],"0","101","100"]]
        if method == "order":
            if p.get("reduceOnly"):
                self.qty = D(0)
                return dict(orderId=2,status="FILLED",executedQty=".5",avgPrice="100")
            self.qty = D(".5") if p["side"]=="BUY" else D("-.5")
            data = dict(orderId=1,status="EXPIRED",executedQty=".5",avgPrice=p["price"])
            self.orders[p["newClientOrderId"]] = data
            if self.timeout:
                raise BinanceError("TRANSPORT",unknown=True)
            return data
        if method == "query":
            return self.orders[p["origClientOrderId"]]
        if method == "protect":
            if p["type"] == "STOP_MARKET" and self.reject_sl:
                raise BinanceError(-2021)
            data = dict(algoId=len(self.orders)+1,algoStatus="NEW",actualOrderId="")
            self.orders[p["clientAlgoId"]] = data
            return data
        if method == "query_algo":
            return self.orders[p["clientAlgoId"]]
        if method in ("trades","income"):
            return []
        raise AssertionError(method)


def scenario(short=False, *, activation_after=False, **opts):
    bars,book,d = sample(short)
    mode = Mode("demo","telegram-demo.sqlite","https://demo-fapi.binance.com",
                "wss://demo-fstream.binance.com","key","secret","123",
                book.time if activation_after else book.time-1000,D(".01"),D(".8"),D(".03"),2,D(".0005"))
    db = bot.database(":memory:")
    bind(db,mode)
    db.executescript(venue.SCHEMA)
    key = f"METUSDT:{bot.monday(book.time)}"
    with db:
        assert signal_queue.publish(db,key,"METUSDT",book.time,d,venue_fee=mode.fee)
        assert not signal_queue.publish(db,key,"METUSDT",book.time,d,venue_fee=mode.fee)
    signal_queue.consume(db,book.time)
    book = book._replace(time=book.time+3) if hasattr(book,"_replace") else type(book)(
        book.bid,book.ask,book.time+3,book.bid_qty,book.ask_qty,book.sequence+1)
    api = Exchange(book,**opts)
    adapter = venue.BinanceExecution(mode,api,clock=lambda:book.time)
    return db,key,bars,book,d,api,adapter


@pytest.mark.parametrize("short",[False,True])
def test_ioc_partial_protection_and_restart(short):
    db,key,bars,book,d,api,adapter = scenario(short,timeout=True)
    adapter.advance(db,"METUSDT",book.time,d,bars,book,rules=RULES)
    writes = [(n,p) for n,p in api.requests if n in ("order","protect")]
    assert [n for n,_ in writes] == ["order","protect","protect","protect"]
    assert writes[0][1]["timeInForce"] == "IOC"
    assert writes[1][1]["closePosition"] == "true" and "quantity" not in writes[1][1]
    assert [p["quantity"] for _,p in writes[2:]] == ["0.25","0.25"]
    assert all(p["reduceOnly"]=="true" for _,p in writes[2:])
    assert db.execute("SELECT status,qty FROM paper_trades").fetchone() == ("OPEN","0.5")
    venue.BinanceExecution(adapter.mode,api).recover(db,"METUSDT",book.time+2,RULES)
    assert len([(n,p) for n,p in api.requests if n in ("order","protect")]) == 4


def test_failed_stop_blocks_and_closes_only_owned_position():
    db,key,bars,book,d,api,adapter = scenario(reject_sl=True)
    adapter.advance(db,"METUSDT",book.time,d,bars,book,rules=RULES)
    orders = [p for n,p in api.requests if n=="order"]
    assert len(orders)==2 and orders[1]["type"]=="MARKET"
    assert orders[1]["reduceOnly"]=="true" and orders[1]["quantity"]=="0.5"
    assert signal_queue.get(db,"venue_block") == "SL_UNCONFIRMED"


@pytest.mark.parametrize("reason",["paused","old","stale","unknown"])
def test_entry_guards(reason):
    db,key,bars,book,d,api,adapter = scenario(activation_after=reason=="old")
    if reason=="paused":
        with db:
            signal_queue.set_value(db,"paused",True)
    if reason=="stale":
        adapter.clock = lambda: book.time+61
    if reason=="unknown":
        api.qty = D("5")
    adapter.advance(db,"METUSDT",book.time,d,bars,book,rules=RULES)
    assert not any(n=="order" for n,_ in api.requests)


def test_mode_binding_and_live_gate(monkeypatch):
    db,key,bars,book,d,api,adapter = scenario()
    with pytest.raises(ValueError,match="another venue"):
        bind(db,Mode("paper","telegram.sqlite"))
    monkeypatch.setenv("EXECUTION_MODE","live")
    monkeypatch.setenv("TELEGRAM_CHAT_ID","42")
    for k,v in dict(API_KEY="key",API_SECRET="secret",ACCOUNT_UID="123",ACTIVATED_AT="100").items():
        monkeypatch.setenv("BINANCE_LIVE_"+k,v)
    with pytest.raises(ValueError,match="LIVE locked"):
        load(now=101)


def test_signed_request_stays_on_demo():
    mode = Mode("demo","ignored","https://demo-fapi.binance.com",key="test-key",secret="fake-secret")
    opener = MagicMock()
    opener.return_value.__enter__.return_value.read.side_effect = [b'{"serverTime":100}',b'{}']
    api = FuturesREST(mode,opener)
    api.call("query",symbol="METUSDT",origClientOrderId="known")
    req = opener.call_args.args[0]
    assert req.full_url.startswith("https://demo-fapi.binance.com/fapi/v1/order?")
    assert "signature=" in req.full_url and "fake-secret" not in req.full_url
    assert req.get_header("X-mbx-apikey") == "test-key"
    with pytest.raises(BinanceError,match="VENUE_MISMATCH"):
        api.call("permissions")


def test_venue_validator_does_not_read_paper_runtime(monkeypatch):
    import risk

    def unexpected(*args, **kwargs):
        raise AssertionError("Venue execution must not use PAPER settings")

    _, book, decision = sample()
    db = bot.database(":memory:")
    monkeypatch.setattr(risk, "settings", unexpected)
    monkeypatch.setattr(risk, "limits", unexpected)
    book = type(book)(book.bid,book.ask,book.time+1,book.bid_qty,book.ask_qty,book.sequence)
    result = risk.executable_entry(book,book.time,decision.setup,decision.levels.high,RULES.tick,
                                   rules=RULES,venue_fee=D(".0005"),db=db)
    assert result.reason == "OK"
    assert result.price == book.ask
