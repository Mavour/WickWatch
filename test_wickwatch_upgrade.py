from dataclasses import replace
from decimal import Decimal as D
import binance_execution as venue
from binance_futures import BinanceError
import bot
from execution_mode import load
from paper import daily_blocked, daily_equity_key
from risk import executable_entry
import settings_store
import signal_queue
from strategy import DAY, STEP, cycle_id, evaluate
from test_bot import add, setup
from test_venue import scenario
from test_venue_recovery import open_scenario
from test_worker import RULES, sample


def test_restart_odd_quantity_restores_exact_exits(tmp_path):
    db,key,book,_,api,adapter,mode = open_scenario()
    api.qty = D(".51")
    with db:
        db.execute("UPDATE paper_trades SET qty='0.51',remaining='0.51' WHERE id=?",(key,))
    path = tmp_path/"demo.sqlite"
    persisted = bot.database(path)
    db.backup(persisted)
    db.close()
    persisted.close()
    for delay in (2,5):
        db = bot.database(path)
        venue.BinanceExecution(mode,api).recover(db,"METUSDT",book.time+delay,RULES)
        assert signal_queue.get(db,"venue_block") is None
        db.close()
    writes = [p for method,p in api.requests if method=="protect"]
    assert [p.get("quantity") for p in writes] == [None,"0.25","0.26"]
    assert writes[0]["closePosition"] == "true"


def test_emergency_partial_and_lost_ack_are_reconciled_before_retry():
    db,key,book,_,api,adapter,mode = open_scenario(reject_sl=True)
    original = api.call
    attempts = []
    lost = True

    def call(method, **p):
        nonlocal lost
        if method=="order" and p.get("reduceOnly"):
            cid = p["newClientOrderId"]
            attempts.append(D(p["quantity"]))
            done = D(".20") if len(attempts)==1 else api.qty
            api.qty -= done
            api.orders[cid] = dict(orderId=50+len(attempts),
                status="EXPIRED" if api.qty else "FILLED",executedQty=str(done),avgPrice="99")
            if len(attempts)==1:
                raise BinanceError("TRANSPORT",unknown=True)
            return api.orders[cid]
        if method=="query" and attempts and p.get("origClientOrderId")==venue.client_id("demo",key,"EMERGENCY") and lost:
            raise BinanceError("TRANSPORT",unknown=True)
        return original(method,**p)

    api.call = call
    adapter.recover(db,"METUSDT",book.time+1,RULES)
    venue.BinanceExecution(mode,api).recover(db,"METUSDT",book.time+2,RULES)
    assert attempts == [D(".50")]
    lost = False
    venue.BinanceExecution(mode,api).recover(db,"METUSDT",book.time+3,RULES)
    assert attempts == [D(".50"),D(".30")]
    assert api.qty == 0
    assert signal_queue.get(db,"venue_block")


def test_partial_entry_gets_close_all_stop_before_terminal_ack():
    db,key,bars,book,d,api,adapter = scenario()
    original = api.call

    def call(method, **p):
        answer = original(method,**p)
        if method=="order" and not p.get("reduceOnly"):
            answer["status"] = "PARTIALLY_FILLED"
        return answer

    api.call = call
    adapter.advance(db,"METUSDT",book.time,d,bars,book,rules=RULES)
    assert db.execute("SELECT status FROM paper_trades").fetchone()==("WAIT_FILL",)
    writes = [p for method,p in api.requests if method=="protect"]
    assert len(writes)==1 and writes[0]["closePosition"]=="true"
    api.orders[venue.client_id("demo",key,"ENTRY")]["status"] = "EXPIRED"
    venue.BinanceExecution(adapter.mode,api).recover(db,"METUSDT",book.time+1,RULES)
    assert db.execute("SELECT status FROM paper_trades").fetchone()==("OPEN",)
    assert sum(m=="order" for m,_ in api.requests)==1


def test_demo_cashflow_and_paper_capital_changes_preserve_daily_lock():
    db,_,_,book,_,api,adapter = scenario()
    adapter = venue.BinanceExecution(replace(adapter.mode,managed=True,exposure=D(".0267"),daily_loss=D(".02")),api)
    flows = []
    api.call = lambda method,**params: flows

    def account(value):
        return {"assets":[dict(asset="USDT",marginBalance=str(value),availableBalance=str(value))]}

    assert adapter.budget(db,account(15),book.time)==(D(".15"),D(".4005"))
    flows.append(dict(asset="USDT",income="35",incomeType="TRANSFER"))
    assert adapter.budget(db,account(50),book.time+1)==(D(".50"),D("1.335"))
    adapter.budget(db,account("49.69"),book.time+2,enforce=False)
    flows.append(dict(asset="USDT",income="50",incomeType="TRANSFER"))
    venue.BinanceExecution(adapter.mode,api).budget(db,account("99.69"),book.time+3,enforce=False)
    assert signal_queue.get(db,"venue_daily_kill")

    paper = bot.database(":memory:")
    settings_store.init_runtime(paper,book.time)
    with paper:
        signal_queue.set_value(paper,daily_equity_key(paper,book.time),"16")
        assert daily_blocked(paper,book.time)
    settings_store.update(paper,{"capital":"50","daily_loss":".03"},actor="owner",now=book.time+1)
    assert daily_blocked(paper,book.time+2)
    assert signal_queue.get(paper,daily_equity_key(paper,book.time+2))=="51"


def test_shadow_uses_distinct_cycle_ids_and_does_not_create_entry():
    bars,book,decision = sample()
    db = bot.database(":memory:")
    with db:
        signal_queue.observe_crt(db,"METUSDT",book.time,bars,book,RULES.tick,rules=RULES,baseline=decision)
        signal_queue.observe_crt(db,"METUSDT",book.time,bars,book,RULES.tick,rules=RULES,baseline=decision)
    ids = {key for key, in db.execute("SELECT id FROM crt_shadow")}
    assert cycle_id("METUSDT",book.time,decision,"multi") in ids
    new_setup = decision._replace(setup=decision.setup._replace(confirmed=decision.setup.confirmed+14400))
    assert cycle_id("METUSDT",book.time,new_setup,"multi") not in ids
    assert cycle_id("METUSDT",book.time,new_setup)==cycle_id("METUSDT",book.time,decision)
    assert not db.execute("SELECT 1 FROM execution_events").fetchone()


def test_live_stays_locked_with_legacy_flags(monkeypatch):
    import pytest
    for key,value in dict(EXECUTION_MODE="live",LIVE_TRADING_ENABLED="true",LIVE_DEMO_VERIFIED="true",
                          LIVE_OWNER_APPROVAL="42:123:1").items():
        monkeypatch.setenv(key,value)
    with pytest.raises(ValueError,match="LIVE locked"):
        load(now=2)


def test_cancel_ack_is_verified_before_closing_journal():
    db,key,book,_,api,adapter,mode = open_scenario()
    adapter.recover(db,"METUSDT",book.time+1,RULES)
    api.qty = D(0)
    stop = venue.client_id("demo",key,"SL")
    api.protects[stop]["algoStatus"] = "FINISHED"
    api.fills = [
        dict(id=i,orderId=order,price="100",qty=".5",commission="0.01",commissionAsset="USDT",
             realizedPnl="0",time=(book.time+i)*1000)
        for i,order in enumerate((1,int(api.protects[stop]["actualOrderId"])),1)
    ]
    original = api.call

    def call(method, **p):
        data = original(method,**p)
        if method=="cancel_algo":
            return dict(algoId=data["algoId"],clientAlgoId=p["clientAlgoId"],code="200",msg="success")
        return data

    api.call = call
    adapter.recover(db,"METUSDT",book.time+3,RULES)
    assert signal_queue.get(db,"venue_block") is None
    assert db.execute("SELECT status FROM paper_trades").fetchone()==("CLOSED",)
    assert all(row==("CANCELED",) for row in db.execute("SELECT status FROM venue_orders WHERE role LIKE 'TP%'"))


def test_demo_confirms_adaptive_leverage_before_submitting_ioc():
    db,key,bars,book,d,api,adapter = scenario()
    original = api.call
    leverage = 10
    submissions = []

    def call(method, **p):
        nonlocal leverage
        if method=="symbol":
            return [dict(leverage=leverage,marginType="CROSSED",maxNotionalValue="50000")]
        if method=="brackets":
            return dict(symbol="METUSDT",brackets=[dict(notionalFloor=0,notionalCap=50000,
                        initialLeverage=50,maintMarginRatio=.005,cum=0)])
        if method=="funding":
            return {"lastFundingRate":"0.0001"}
        if method=="leverage":
            leverage = p["leverage"]
            submissions.append("LEVERAGE")
            return {"leverage":leverage}
        if method=="order":
            submissions.append("ENTRY")
            return dict(orderId=1,status="EXPIRED",executedQty="0")
        return original(method,**p)

    api.call = call
    adapter = venue.BinanceExecution(replace(adapter.mode,managed=True,exposure=D(".0267"),
                                       daily_loss=D(".02"),leverage=50),api,clock=lambda:book.time)
    adapter.advance(db,"METUSDT",book.time,d,bars,book,rules=RULES)
    assert submissions == ["LEVERAGE"] and 20 <= leverage <= 50
    adapter.advance(db,"METUSDT",book.time,d,bars,book,rules=RULES)
    assert submissions == ["LEVERAGE","ENTRY"]
    sizing = signal_queue.get(db,f"venue_sizing:{key}")
    assert D(sizing["margin"]) <= D("2.67")
    assert sizing["leverage"] == leverage


def test_paper_risk_cap_tracks_equity_and_rejects_min_notional():
    db = bot.database(":memory:")
    _,book,d = sample()
    book = replace(book,time=book.time+2)
    settings_store.init_runtime(db,book.time)
    for capital in map(D,("15","50","100")):
        check = executable_entry(book,book.time,d.setup,d.levels.high,RULES.tick,rules=RULES,
                                 db=db,equity=capital,risk_budget=capital*D(".01"),cash=capital,tp1=d.levels.mid)
        assert check.reason=="OK"
        assert check.margin<=capital*D(".0267") and check.quantity*check.loss_per_unit<=capital*D(".01")
    expensive = replace(RULES,notional=D(50))
    check = executable_entry(book,book.time,d.setup,d.levels.high,RULES.tick,rules=expensive,
                             db=db,equity=D(15),risk_budget=D(".15"),cash=D(15),tp1=d.levels.mid)
    assert check.reason=="MIN_NOTIONAL"


def test_new_retests_are_scanned_tuesday_through_friday():
    bars,book,_ = sample()
    keys = set()
    for delay in range(4):
        sequence = add(bars[:768],delay*DAY//STEP,104,101,102)
        sequence.extend(b._replace(end=b.end+delay*DAY) for b in bars[768:])
        fresh = replace(book,time=book.time+delay*DAY+1)
        decision = evaluate("METUSDT",fresh.time,sequence,fresh,RULES.tick,rules=RULES)
        assert decision.code=="LONG"
        keys.add(cycle_id("METUSDT",fresh.time,decision))
        stale = replace(fresh,time=fresh.time-4)
        assert evaluate("METUSDT",fresh.time,sequence,stale,RULES.tick,rules=RULES).code=="STALE_QUOTE"
    assert len(keys)==1


def test_daily_crt_reclaims_the_previous_day_range_independently():
    bars = setup()[:768]
    bars[-1] = bars[-1]._replace(low=D(95),high=D(120))
    add(bars,96,110,100,105)
    add(bars,16,102,99,101)
    add(bars,1,101,100,"100.1")
    _,book,_ = sample()
    book = replace(book,time=bars[-1].end+1)
    weekly = evaluate("METUSDT",book.time,bars,book,RULES.tick,rules=RULES)
    daily = evaluate("METUSDT",book.time,bars,book,RULES.tick,rules=RULES,daily=True)
    assert weekly.code=="NO_SWEEP"
    assert daily.code=="LONG" and daily.levels.low==D(100)
