from decimal import Decimal as D
from unittest.mock import Mock

import pytest

import bot
from context_replay import epoch
from realtime import Book
from strategy import Bar, WEEK
from walk_forward import Carry, COMBO, folds, summarize, tick_from


def test_rolling_windows_are_disjoint_and_precede_old_study():
    windows = list(folds())
    assert len(windows)==8
    assert windows[-1][-1]==epoch("2025-12-22")<epoch("2025-12-27")
    for start,left,right in windows:
        assert left-start==right-left==13*WEEK
        assert all((t+3*86400)%WEEK==0 for t in (start,left,right))
    for a,b in zip(windows,windows[1:]):
        assert a[1:]==b[:2]


def test_tick_does_not_use_future_or_expired_training_data():
    candles = [Bar(t,D(2),D(1),D(price)) for t,price in
               [(0,"1.0001"),(1,"1.1"),(2,"1.01"),(3,"1.00001")]]
    assert tick_from(candles,0,2)==D(".01")


@pytest.mark.parametrize("side,rate,expected",[(1,".001","-.05"),(-1,".001",".05"),(1,"-.001",".05")])
def test_funding_only_on_remaining_preexisting_exposure(side,rate,expected):
    db = bot.database(":memory:")
    with db:
        for key,status,at in [("partial","TP1_PARTIAL",10),("new","OPEN",28801),("waiting","WAIT_FILL",None)]:
            db.execute("INSERT INTO paper_signals(id,symbol,side) VALUES (?,?,?)",(key,"X",side))
            db.execute("INSERT INTO paper_trades(id,status,filled_at,remaining) VALUES (?,?,?,?)",
                       (key,status,at,"0.5"))
    carry = Carry(Mock(),{28800:D(rate)})
    for t in (28741,28801,28861):
        book = Book(D(99),D(101),t,D(2),D(2))
        carry.advance(db,"X",t,None,[],book,None,None)
    assert [(key,D(amount)) for key,amount in db.execute(
        "SELECT trade_id,pnl FROM paper_fills")]==[("partial",D(expected))]
    db.close()


def test_report_uses_net_fills_without_charging_twice():
    trades = [dict(id=k,closed_at=i,pnl=p,risk="1",fee="0.2",carry="0.1",reason="SL")
              for i,(k,p) in enumerate([("a","2"),("b","-1")])]
    ref = dict(policy="baseline",signals=3,filled=["a","b","c"],trades=trades,
               unverified=["c"],open_end=[])
    rows = [ref,dict(ref,policy=COMBO,signals=1,filled=["b"],trades=trades[1:],unverified=[])]
    base = summarize(rows,"baseline")
    assert base["net"]==1 and base["drawdown"]==1 and base["profit_factor"]==2
    assert base["closed"]==2 and base["unverified"]==1 and base["expectancy_r"]==D(".5")
    assert summarize(rows,COMBO)["missed_winners"]==1
