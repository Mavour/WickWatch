from decimal import Decimal as D
from unittest.mock import Mock

import pytest

import bot
import paper_worker
from paper import PaperExecution
from realtime import Book, PublicFeed, Rules, contracts
import signal_queue
from strategy import DAY, STEP, evaluate
from test_bot import MON, add, setup


RULES = Rules(D(".01"),D(".01"),D(".01"),D("5"))


def sample(short=False):
    original = setup(short)
    # Synthetic MET scenario at 16.15 WITA, one 4H slot after the base fixture.
    bars = original[:768]
    add(bars,16,104,101,102)
    for b in original[768:]:
        bars.append(b._replace(end=b.end+16*STEP))
    now = bars[-1].end
    assert now == MON+DAY+8*3600+15*60
    prices = ("109.90","109.91") if short else ("100.09","100.10")
    bid,ask = map(D,prices)
    book = Book(bid,ask,now,D(5),D(5),1)
    decision = evaluate("METUSDT",now,bars,book,RULES.tick)
    assert decision.code == ("SHORT" if short else "LONG")
    return bars,book,decision


def queue(db, book, decision):
    with db:
        for _ in range(2):
            signal_queue.SignalPublisher().accept(db,"METUSDT:test","METUSDT",book.time,decision)
    signal_queue.consume(db,book.time)


def evaluate_worker(db,bars,book,now=None):
    return paper_worker.process(db,"METUSDT",RULES,now or book.time,bars,None,book,PaperExecution())


@pytest.mark.parametrize("short",[False,True])
def test_queue_restart_depth_and_exits(tmp_path,short,monkeypatch):
    path = tmp_path/"split.sqlite"
    bars,book,decision = sample(short)
    monkeypatch.setattr(bot.time,"time",lambda: book.time)
    db = bot.database(path)
    bot.record(db,"METUSDT",book.time,decision,str(bars[-1].close),Mock(return_value=7),
               execution=signal_queue.SignalPublisher())
    assert db.execute("SELECT COUNT(*) FROM paper_trades").fetchone() == (0,)
    db.close()
    db = bot.database(path)
    signal_queue.consume(db,book.time)
    assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert evaluate_worker(db,bars,book) == []
    at = book.time+3
    small = Book(book.bid,book.ask,at,D(2),D(2),2)
    event = evaluate_worker(db,bars,small)[0]
    assert event[1] == "FILLED" and "parsial" in event[2]
    assert evaluate_worker(db,bars,small) == []
    assert db.execute("SELECT qty FROM paper_trades").fetchone() == ("0.50",)
    tp = Book(D("104.99"), D("105"), at+3,D(5),D(5),3) if short else Book(
        D("105"),D("105.01"),at+3,D(5),D(5),3)
    assert evaluate_worker(db,bars,tp)[0][1].startswith("TP1")
    assert db.execute("SELECT status,remaining FROM paper_trades").fetchone() == ("TP1_PARTIAL","0.25")
    db.close()
    db = bot.database(path)
    final = Book(D("111.00"),D("111.01"),at+6,D(5),D(5),4) if short else Book(
        D("110"),D("110.01"),at+6,D(5),D(5),4)
    assert evaluate_worker(db,bars,final)[0][1] == ("SL" if short else "TP2")
    assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone() == (3,)
    sent = Mock(return_value=55)
    paper_worker.flush_notices(db,sent)
    paper_worker.flush_notices(db,sent)
    assert sent.call_count == 4 and "PAPER MODE" in sent.call_args.args[0]


def test_hype_dec23_market_slippage_and_limit_ioc(monkeypatch):
    from risk import executable_entry
    from strategy import Setup
    now = MON + 9*DAY + 9*3600
    rules = Rules(D(".001"),D(".01"),D(".01"),D("5"))
    setup = Setup(1,now-900,D("63.380"),D("64.100"),D("64.291"),D("63.379"),
                  now+4500,now-1,D("64.100"),D("64.292"))
    book = Book(D("64.290"),D("64.291"),now,D(10),D(10),91)
    monkeypatch.setenv("PAPER_SLIPPAGE",".0002")
    raw = executable_entry(book,now,setup,D("68.369"),rules.tick,rules=rules,model="market")
    assert raw.reason == "SLIPPAGE_OUTSIDE_ZONE" and raw.price == D("64.304")
    ioc = executable_entry(book,now,setup,D("68.369"),rules.tick,rules=rules,model="limit_ioc")
    assert ioc.reason == "OK" and ioc.price == D("64.291") and ioc.quantity == D("2.50")
    for quote,reason in (
        (Book(book.bid,book.ask,now,D(10),D(".01"),92),"LOW_DEPTH"),
        (Book(book.bid,D("64.293"),now,D(10),D(10),93),"PRICE_OUTSIDE_ZONE"),
        (Book(book.bid,book.ask,setup.retest,D(10),D(10),94),"QUOTE_BEFORE_RETEST"),
    ):
        assert executable_entry(quote,now,setup,D("68.369"),rules.tick,
                                rules=rules,model="limit_ioc").reason == reason
    short = setup._replace(side=-1,stop=D("65"),entry_min=D("64.290"),entry_max=D("64.48"))
    assert executable_entry(book,now,short,D(60),rules.tick,rules=rules).reason == "SLIPPAGE_OUTSIDE_ZONE"
    assert executable_entry(book,now,short,D(60),rules.tick,rules=rules,model="limit_ioc").price == book.bid


def test_prealert_subscription_and_telegram_failure():
    db = bot.database(":memory:")
    bars,book,decision = sample()
    key = f"METUSDT:{bot.monday(book.time)}"
    with db:
        signal_queue.candidate(db,key,"METUSDT",book.time,decision,bot.INVALID_ENTRY)
    assert db.execute("SELECT symbol FROM entry_candidates").fetchone() == ("METUSDT",)
    assert db.execute("SELECT COUNT(*) FROM execution_events").fetchone() == (0,)
    evaluate_worker(db,bars,book)
    assert "QUOTE_BEFORE_RETEST" in bot.reporting.trade_detail(db,key)
    ready = Book(book.bid,book.ask,book.time+2,D(5),D(5),2)
    evaluate_worker(db,bars,ready)
    evaluate_worker(db,bars,ready)
    assert db.execute("SELECT COUNT(*) FROM execution_events WHERE kind='ENTRY_READY'").fetchone() == (1,)
    assert db.execute("SELECT COUNT(*) FROM deliveries").fetchone() == (0,)
    notifier = Mock(side_effect=TimeoutError())
    paper_worker.flush_notices(db,notifier)
    assert db.execute("SELECT status FROM deliveries").fetchone() == ("UNKNOWN",)
    eligible = Book(book.bid,book.ask,book.time+4,D(5),D(5),3)
    assert evaluate_worker(db,bars,eligible)[0][1] == "FILLED"
    assert not evaluate_worker(db,bars,eligible)
    assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone() == (1,)


def test_split_worker_registers_retest_without_requesting_quote(monkeypatch):
    db = bot.database(":memory:")
    bars,book,_ = sample()
    monkeypatch.setattr(bot.time,"time",lambda:book.time)
    market = Mock(return_value={"serverTime":book.time*1000})
    monkeypatch.setattr(bot,"market",market)
    generation = db.execute("SELECT generation FROM watchlist WHERE symbol='METUSDT'").fetchone()[0]
    send = Mock()
    result = bot.run_symbol(db,send,"METUSDT",generation,{"METUSDT":bars},
                           lambda: {"METUSDT":RULES.tick},split=True)
    assert result == "WAIT_EXECUTABLE"
    market.assert_called_once_with("v1/time")
    send.assert_not_called()
    assert db.execute("SELECT symbol,retest FROM entry_candidates").fetchone() == ("METUSDT",book.time)


def test_stale_wide_pause_and_expiry():
    db = bot.database(":memory:")
    bars,book,decision = sample()
    queue(db,book,decision)
    assert evaluate_worker(db,bars,book,book.time+61) == []
    wide = Book(D(99),book.ask,book.time+62,D(5),D(5),2)
    assert evaluate_worker(db,bars,wide) == []
    assert "dijeda" in bot.command_reply(db,book.time,"pause")
    valid = Book(book.bid,book.ask,book.time+63,D(5),D(5),3)
    assert evaluate_worker(db,bars,valid) == []
    signal_queue.consume(db,decision.setup.expires+1)
    assert db.execute("SELECT status FROM paper_trades").fetchone() == ("EXPIRED",)
    assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone() == (0,)
    assert "dilanjutkan" in bot.command_reply(db,book.time,"resume")


def test_daily_kill_and_invalidation():
    db = bot.database(":memory:")
    bars,book,decision = sample()
    queue(db,book,decision)
    with db:
        from datetime import datetime
        signal_queue.set_value(db,"equity:"+datetime.fromtimestamp(book.time,bot.WITA).date().isoformat(),"110")
    valid = Book(book.bid,book.ask,book.time+3,D(5),D(5),3)
    assert evaluate_worker(db,bars,valid)[0][1] == "REJECTED"
    assert signal_queue.get(db,"daily_kill")
    db = bot.database(":memory:")
    queue(db,book,decision)
    with db:
        signal_queue.validation_event(db,"METUSDT",valid.time,bot.Decision("PRE_ENTRY_SL"),bot.INVALID_ENTRY)
    signal_queue.consume(db,valid.time)
    assert db.execute("SELECT status FROM paper_trades").fetchone() == ("CANCELLED",)


def test_stream_freshness_and_rest_fallback(monkeypatch):
    feed = PublicFeed()
    bars,book,_ = sample()
    feed.subscribe(["METUSDT"])
    feed.connected["public"] = True
    feed.ingest(dict(e="bookTicker",s="METUSDT",b="100.09",a="100.10",B="5",A="5",
                     u=1,T=book.time*1000))
    feed.ingest(dict(e="aggTrade",s="METUSDT",p="100.10",T=book.time*1000))
    assert feed.quote("METUSDT",book.time) == book
    assert feed.quote("METUSDT",book.time+4) is None
    feed.connected["public"] = False
    market = Mock(return_value=dict(bidPrice="100.09",askPrice="100.10",bidQty="5",askQty="5",
                                    time=book.time*1000))
    monkeypatch.setattr(bot,"market",market)
    monkeypatch.setattr(bot,"live_bar",lambda *_: bars[-1]._replace(end=book.time+STEP))
    assert paper_worker.snapshot("METUSDT",RULES,feed,book.time,{"METUSDT":bars})[-1] == "REST"
    feed.connected["public"] = True
    assert paper_worker.snapshot("METUSDT",RULES,feed,book.time,{"METUSDT":bars})[-1] == "WS"
    market.assert_called_once_with("v1/ticker/bookTicker",symbol="METUSDT")


def test_contract_constraints_and_depth_floor():
    filters = [
        dict(filterType="PRICE_FILTER",tickSize=".01"),
        dict(filterType="LOT_SIZE",stepSize=".03",minQty=".03"),
        dict(filterType="MARKET_LOT_SIZE",stepSize=".02",minQty=".02"),
        dict(filterType="MIN_NOTIONAL",notional="5"),
    ]
    item = dict(symbol="METUSDT",status="TRADING",contractType="PERPETUAL",
                quoteAsset="USDT",filters=filters)
    assert contracts([item])["METUSDT"] == Rules(D(".01"),D(".06"),D(".03"),D("5"))
    db = bot.database(":memory:")
    bars,book,decision = sample()
    queue(db,book,decision)
    tiny = Book(book.bid,book.ask,book.time+3,D(".01"),D(".01"),2)
    assert evaluate_worker(db,bars,tiny) == []
    assert db.execute("SELECT status FROM paper_trades").fetchone() == ("WAIT_FILL",)


def test_worker_suspends_trade_on_gap():
    db = bot.database(":memory:")
    bars,book,decision = sample()
    queue(db,book,decision)
    entry = Book(book.bid,book.ask,book.time+3,D(5),D(5),2)
    assert evaluate_worker(db,bars,entry)[0][1] == "FILLED"
    after_gap = Book(D(110),D("110.01"),book.time+2*STEP,D(5),D(5),3)
    assert evaluate_worker(db,bars,after_gap)[0][1] == "UNVERIFIED"
    assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone() == (1,)
