from decimal import Decimal as D
import sqlite3
from unittest.mock import Mock

import pytest

import bot
from donchian import BASE, STRATEGIES, VERSION, setup, size, touched, trailing
from donchian_replay import START, first_quotes, simulate
from realtime import Book, Rules
import shadow_signals as shadow
import signal_queue
from strategy import Bar

ONE, FOUR = STRATEGIES
RULES = Rules(D(".01"),D(".01"),D(".01"),D(5))


def series(side=1, continuing=False, end=14400, step=3600):
    bars = [Bar(end+(i-42)*step,D("100.5"),D("99.5"),D(100),D(100)) for i in range(43)]
    for i in ([-2,-1] if continuing else [-1]):
        close = D(100)+side*(3+i)
        bars[i] = bars[i]._replace(high=max(D("100.5"),close),low=min(D("99.5"),close),close=close)
    return bars


@pytest.mark.parametrize("side",(-1,1))
def test_first_breakout_and_stop_priority(side):
    spec = STRATEGIES[ONE]
    assert setup(spec,series(side),D(1)) == side
    assert setup(spec,series(side,True),D(1)) == 0
    p = size(spec,side,D(100),D(1),RULES,D(15),BASE)
    assert abs(p.target-p.entry) == 2*abs(p.stop-p.entry)
    assert abs(p.stop-p.entry) == D("1.50")
    assert p.qty*p.entry >= RULES.notional and p.margin <= D(15)*D(".0267")
    assert p.risk <= D(".15") and 20 <= p.leverage <= 50
    assert touched(p,Bar(60,D(120),D(80),D(100),D(100))) == ("SL",p.stop)


@pytest.mark.parametrize("side",(-1,1))
def test_four_hour_continuation_and_closed_opposite_channel(side):
    spec = STRATEGIES[FOUR]
    assert setup(spec,series(side,True),D(1)) == side
    bars = series(-side,step=14400)
    assert trailing(bars,side) and not trailing(bars,-side)
    bars[-1] = bars[-1]._replace(close=D(100))
    assert not trailing(bars,side)
    position = size(spec,side,D(100),D(1),RULES,D(15),BASE)
    assert position.target is None and spec.timeout is None
    high, low = (D(149),D(99)) if side == 1 else (D(101),D(51))
    assert touched(position,Bar(60,high,low,D(100),D(100))) is None
    assert size(spec,side,D(100),D(1),RULES,D(15),BASE,D(".01")) is None


def test_dedup_metadata_and_one_shadow_position_after_restart(tmp_path):
    path = tmp_path/"journal.sqlite"
    db = bot.database(path)
    now = 14400
    with db:
        shadow.observe(db,ONE,"SOLUSDT",series(end=now))
        shadow.observe(db,ONE,"SOLUSDT",series(-1,end=now))
        shadow.observe(db,FOUR,"SOLUSDT",series(-1,end=now,step=14400))
    same = Book(D("99.99"),D(100),now,D(1),D(1))
    shadow.enter(db,"SOLUSDT",now,same,RULES)
    assert db.execute("SELECT count(*) FROM shadow_signals WHERE state='PENDING'").fetchone() == (2,)
    db.close()
    db = bot.database(path)
    book = Book(same.bid,same.ask,now+1,D(1),D(1))
    shadow.enter(db,"SOLUSDT",now+1,book,RULES)
    shadow.enter(db,"SOLUSDT",now+2,book,RULES)
    assert db.execute("SELECT strategy_id,strategy_version,side,state,reason FROM shadow_signals "
                      "ORDER BY strategy_id").fetchall() == [
        (ONE,VERSION,1,"OPEN",None),(FOUR,VERSION,-1,"REJECTED","MAX_POSITIONS")]
    assert db.execute("SELECT strategy_id,strategy_version,kind FROM shadow_fills").fetchall() == [(ONE,VERSION,"ENTRY")]
    assert db.execute("SELECT count(*) FROM execution_events").fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM paper_signals").fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM venue_orders").fetchone() == (0,)
    send = Mock(return_value=20)
    shadow.flush(db,send,bot.deliver)
    shadow.flush(db,send,bot.deliver)
    send.assert_called_once()
    for piece in ("DONCHIAN 1H · SHADOW","LONG","2R bruto","Expiry","Tidak mengirim order"):
        assert piece in send.call_args.args[0]
    assert db.execute("SELECT strategy_id,strategy_version FROM shadow_notices").fetchall() == [(ONE,VERSION)]
    assert db.execute("SELECT strategy_id,strategy_version,status FROM deliveries").fetchall() == [
        (ONE,VERSION,"SENT")]
    assert "DONCHIAN 4H" in bot.command_reply(db,now+2,"stats")
    assert "MAX_POSITIONS" in shadow.daily(db,now,now+60)
    db.close()


def test_mode_lock_and_existing_journal_migration(tmp_path):
    with sqlite3.connect(tmp_path/"old.sqlite") as db:
        db.execute("CREATE TABLE decisions(symbol,evaluated_at,code,last_price)")
        db.execute("INSERT INTO decisions VALUES('SOLUSDT',1,'NO_SWEEP','100')")
    db = bot.database(tmp_path/"old.sqlite")
    assert db.execute("SELECT symbol,code,strategy_id,strategy_version FROM decisions").fetchall() == [
        ("SOLUSDT","NO_SWEEP","MONDAY_CRT",signal_queue.VERSION)]
    assert bot.command_reply(db,2,"setting","strategies").buttons
    assert "terkunci" in bot.command_reply(db,2,"setting",f"strategies {ONE} PAPER")
    assert shadow.mode(db,ONE) == "SHADOW"
    bot.command_reply(db,2,"setting",f"strategies {ONE} OFF")
    assert shadow.mode(db,ONE) == "OFF"
    assert shadow.mode(db,FOUR) == "SHADOW"
    assert signal_queue.monday_enabled(db)
    bot.command_reply(db,2,"setting","strategies MONDAY_CRT SHADOW")
    assert not signal_queue.monday_enabled(db)
    assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    db.close()


def kline(end, seconds, high="101", low="99", close="100", opening="100"):
    return [(end-seconds)*1000,opening,high,low,close,"10",end*1000-1]


@pytest.mark.parametrize("sid,expected",[(ONE,"TIMEOUT"),(FOUR,"TRAIL")])
def test_shadow_exit_survives_restart(tmp_path,sid,expected):
    db = bot.database(tmp_path/"resume.sqlite")
    stamp = 14400
    with db:
        shadow.observe(db,sid,"SOLUSDT",series(end=stamp))
    quote = Book(D("99.99"),D(100),stamp+1,D(1),D(1))
    shadow.enter(db,"SOLUSDT",stamp+1,quote,RULES)
    expiry,target = db.execute("SELECT expiry,json_extract(position,'$.target') FROM shadow_signals").fetchone()
    api = Mock()
    if sid == ONE:
        assert expiry == stamp+1+72*3600 and target is not None
        # Choose a minute exactly at expiry after advancing past the last checked minute.
        when = (expiry+59)//60*60
        with db:
            db.execute("UPDATE shadow_signals SET checked=?", (when,))
    else:
        assert expiry is None and target is None
        when = stamp+14400
        with db:
            db.execute("UPDATE shadow_signals SET checked=?", (when-60,))
        api.call.side_effect = [[kline(when,60)], [
            *[kline(when-i*14400,14400,low="99.5") for i in range(10,0,-1)],
            kline(when,14400,low="99.3",close="99.3")]]
        shadow.advance(db,api,when)
        assert db.execute("SELECT pending_exit FROM shadow_signals").fetchone() == ("TRAIL",)
    db.close()
    db = bot.database(tmp_path/"resume.sqlite")
    api.call.side_effect = [[kline(when+60,60)],[]]
    shadow.advance(db,api,when+60)
    assert db.execute("SELECT state,reason FROM shadow_signals").fetchone() == ("CLOSED",expected)
    assert db.execute("SELECT kind FROM shadow_fills ORDER BY stamp").fetchall() == [("ENTRY",),(expected,)]
    db.close()


def test_replay_competing_symbols_and_same_minute_stop():
    bars = [Bar(START+60,D(110),D(95),D(100),D(100)),
            Bar(START+120,D(101),D(100),D(100),D(100))]
    entries = {START:[(ONE,"SOLUSDT",1,D(1)),(FOUR,"METUSDT",-1,D(1))]}
    markets = {s:bars for s in ("SOLUSDT","METUSDT")}
    rules = {s:RULES for s in markets}
    result = simulate(markets,entries,set(),rules,{},START,START+120,BASE,(ONE,FOUR))
    assert result["closed"] == 1 and result["net"] < 0
    assert result["breakdown"][f"{FOUR}:METUSDT"]["rejected"]["MAX_POSITIONS"] == 1


def test_first_valid_quote_strictly_after_close(tmp_path):
    path = tmp_path/"bbo.csv"
    start = START*1000
    path.write_text("symbol,quote_ms,bid,ask,bid_qty,ask_qty\n"
                    f"SOLUSDT,{start},99.99,100,1,1\n"
                    f"SOLUSDT,{start+1},101,100,1,1\n"
                    f"SOLUSDT,{start+2},99.99,100,1,1\n"
                    f"SOLUSDT,{start+3},99.99,100.01,2,2\n"
                    f"METUSDT,{start+60000},99.99,100,1,1\n")
    entries = {START:[(ONE,"SOLUSDT",1,D(1)),(ONE,"METUSDT",1,D(1))]}
    quotes = first_quotes(path,entries,{"SOLUSDT":RULES,"METUSDT":RULES})
    assert quotes == {(START,"SOLUSDT"):(start+2,D("99.99"),D(100),D(1),D(1))}
