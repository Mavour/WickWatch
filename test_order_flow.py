from decimal import Decimal as D

import pytest

import bot
import order_flow
from flow_detail import reconcile
from strategy import STEP
from test_worker import sample


@pytest.mark.parametrize("short",[False,True])
def test_flow_closed_snapshot_is_symmetric(short):
    bars,book,d = sample(short)
    buy = D(30 if short else 70)
    bars = [b._replace(volume=D(100),taker_buy=buy) for b in bars]
    result = order_flow.snapshot(bars,book.time,d)
    assert result["status"]=="SUPPORT" and result["score"]==D(".4")
    assert result["retest"]["buy"]==buy and result["retest"]["sell"]==100-buy
    assert order_flow.snapshot(bars+[bars[-1]._replace(end=book.time+STEP)],book.time,d)==result
    for broken in (bars[:-1],bars+[bars[-1]],bars[:-2]+bars[-1:],
                   bars[:-1]+[bars[-1]._replace(taker_buy=D(101))]):
        assert order_flow.snapshot(broken,book.time,d)["status"]=="UNAVAILABLE"
    for buy,expected in ((50,"NEUTRAL"),(100-buy,"CONFLICT")):
        mirrored = [b._replace(taker_buy=D(buy)) for b in bars]
        assert order_flow.snapshot(mirrored,book.time,d)["status"]==expected


def test_divergence_and_absorption():
    bars,_,_ = sample()
    a = bars[-2]._replace(low=D(99),volume=D(10),taker_buy=D(0))
    b = bars[-1]._replace(low=D(98),volume=D(10),taker_buy=D(7),close=D(101))
    stats = order_flow.phase([a,b],1)
    assert stats["divergence"] and stats["absorption"] and stats["cvd"]==-6


def test_aggtrade_sides_duplicate_and_gap():
    bars,_,_ = sample()
    b = bars[-1]._replace(volume=D(5),taker_buy=D(2))
    a = ["1","1","2","1","1",str(b.end*1000-2),"False"]
    c = ["2","1","3","2","2",str(b.end*1000-1),"True"]
    assert reconcile([a,a,c],[b])==[{"end":b.end,"buy_error":"0","sell_error":"0"}]
    with pytest.raises(ValueError,match="gap"):
        reconcile([a,["3",*c[1:]]],[b])


def test_flow_menu_reads_audit_counts():
    db = bot.database(":memory:")
    with db:
        db.execute("INSERT INTO crt_audit VALUES ('test',1,2,?)",
                   ('{"flow":{"status":"SUPPORT"}}',))
    result = bot.command_reply(db,10,"setting","flow")
    assert "SHADOW" in result and "SUPPORT 1" in result and "UNAVAILABLE 0" in result
    with pytest.raises(ValueError):
        import settings_store
        settings_store.update(db,{"flow_mode":"PAPER_FILTER"},now=10)
    db.close()


def test_calibration_does_not_read_future_bars():
    bars,_,_ = sample()
    data = [b._replace(volume=D(10),taker_buy=D(8)) for b in bars]
    left,right = data[0].end,data[-3].end
    reference = order_flow.training_threshold(data,left,right)
    assert reference==D(".6")
    assert order_flow.training_threshold(data[:-2]+[b._replace(taker_buy=D(5)) for b in data[-2:]],
                                         left,right)==reference
