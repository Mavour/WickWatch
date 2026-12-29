from datetime import datetime
from decimal import Decimal as D

from crt_context import WINDOWS, reaction, sessions, window
from strategy import STEP
from test_worker import sample


def stamp(date):
    return int(datetime.fromisoformat(date+"T18:00:00+00:00").timestamp())


def test_independent_dst():
    for date,hours in [("2026-01-10",[8,14]),("2026-03-15",[8,13]),("2026-07-01",[7,13])]:
        assert [next(window(WINDOWS[k],stamp(date)))[0]//3600%24 for k in ("london","new_york")] == hours


def test_prior_sweep_requires_close_and_complete_session():
    bars,book,d = sample()
    t = book.time
    spec = {"prior":"UTC,07:00,08:00"}
    bars[-5:-1] = [b._replace(low=D(100)) for b in bars[-5:-1]]
    bars[-1] = bars[-1]._replace(low=D(99),close=D(100))
    assert sessions(bars,t,d.setup,spec,14)["events"][-1]["reclaim"] is None
    bars[-1] = bars[-1]._replace(close=D(101))
    event = next(e for e in sessions(bars,t,d.setup,spec,14)["events"] if e["side"]==1)
    assert event["confluence"] and event["depth_atr"]>0
    assert not sessions(bars[:-3]+bars[-2:],t,d.setup,spec,14)["ranges"]


def test_reaction_closed_groups():
    bars,_,d = sample()
    bars = [b._replace(open=D(101),volume=D(10)) for b in bars]
    bars[-5] = bars[-5]._replace(open=D(102))
    bars[-4] = bars[-4]._replace(close=D(101))
    bars[-3] = bars[-3]._replace(open=D(100))
    bars[-2] = bars[-2]._replace(close=D(103))
    info = reaction(bars,d.setup,d.levels,14)
    assert info["engulf_30m"] and info["relative_volume"]==1
    assert info["reclaim_depth"]==3 and info["wick_body"] is not None
    assert reaction(bars[:-1],d.setup,d.levels,14)["engulf_30m"]


def test_strength_exact_closes_membership_and_missing():
    from crt_context import strength, BTC, DAY
    t = 40*DAY
    prices = {s:{t:D(n),t-7*DAY:D(100),t+STEP:D(500)} for s,n in [(BTC,104),("X",109),("Y",110)]}
    r = strength(prices,["X",BTC],"X",t+5,1)
    assert r["7"]["pp"]==5 and r["7"]["percentile"]==100 and "30" not in r
    assert not strength(prices,["X","Y"],"X",t,-1)["7"]["supports"]
    assert not strength(prices,["X"],"X",t+2*STEP,1)


def test_news_asof_and_unknown_book():
    from crt_context import risk_context
    bars,_,_ = sample()
    t = stamp("2026-11-27")
    event = ["NYSE_EARLY_CLOSE","2026-11-27T18:00:00Z","2026-11-27T17:59:00Z","https://www.nyse.com/"]
    assert not risk_context(bars,None,t-120,14,[event])["events"]
    info = risk_context(bars,None,t,14,[event])
    assert info["spread_bps"] is None and info["events"][0]["kind"]=="NYSE_EARLY_CLOSE"


def test_menu_and_shadow_payload(tmp_path):
    import bot, settings_store, paper_worker
    from test_worker import RULES
    from dataclasses import replace
    bars,book,d = sample()
    now = book.time+2
    book = replace(book,time=now)
    bars = [b._replace(volume=D(10),taker_buy=D(8)) for b in bars]
    payloads = []
    for mode in ("OFF","SHADOW"):
        path = tmp_path/(mode+".sqlite")
        db = bot.database(path)
        settings_store.init_runtime(db,now)
        settings_store.update(db,{"capital":"100","max_margin_per_trade":"4",
                                   **dict.fromkeys(settings_store.CONTEXT_MODES,mode)},now=now)
        assert "ditolak" in bot.command_reply(db,now,"setting","asia_window UTC,10:01,12:00")
        bot.command_reply(db,now,"setting","asia_window UTC,10:00,12:00")
        db.close()
        db = bot.database(path)
        assert settings_store.load(db)["asia_window"]=="UTC,10:00,12:00"
        s = d.setup
        with db:
            paper_worker.promote(db,"same","METUSDT",now,book,RULES,d,(s.confirmed,s.retest,s.expires),bars=bars)
        payloads.append(db.execute("SELECT payload FROM execution_events").fetchone()[0])
        assert bool(db.execute("SELECT 1 FROM crt_audit").fetchone())==(mode=="SHADOW")
        note, = db.execute("SELECT note FROM execution_notices").fetchone()
        assert ("RS vs BTC" in note)==(mode=="SHADOW")
        assert ("Order Flow SHADOW · SUPPORT" in note)==(mode=="SHADOW")
        db.close()
    assert payloads[0]==payloads[1]


def test_membership_asof_and_30d_short():
    from context_replay import members_at
    from crt_context import strength, BTC, DAY
    t = DAY*40
    history = [(t,["X","Y"]),(t+1,["Y"])]
    assert not members_at(history,t-1) and "X" not in members_at(history,t+1)
    prices = {s:{t:D(n),t-30*DAY:D(100)} for s,n in [(BTC,104),("X",98),("Y",98)]}
    result = strength(prices,members_at(history,t),"X",t,-1)["30"]
    assert result["pp"]==-6 and result["supports"] and result["percentile"]==50


def test_future_ohlcv_never_enters_context():
    import context_log, settings_store
    bars,book,d = sample(True)
    config = settings_store.validate({})
    args = book.time,d,config,book,{},["METUSDT"],"METUSDT"
    baseline = context_log.snapshot(bars,*args)
    future = bars[-1]._replace(end=book.time+STEP,high=D(10000),volume=D(99999))
    assert baseline==context_log.snapshot(bars+[future],*args)
    assert baseline["reaction"]["engulf_30m"] is None
    assert baseline["news"]["bbo_usdt"]==[book.bid*5,book.ask*5]
    assert context_log.snapshot(bars[:-1],*args)=={
        "flow":{"status":"UNAVAILABLE","source":"BINANCE_KLINE"}}


def test_missing_optional_fields_cannot_break_price_feed():
    from market_data import closed_bar
    bar = closed_bar([0,"bad","10","5","8","NaN",899999])
    assert bar.close==8 and bar.volume is None and bar.open is None


def test_collector_uses_server_closed_endpoints(tmp_path,monkeypatch):
    import bot, context_log
    from strategy import DAY
    import threading
    path = tmp_path/"collector.sqlite"
    db = bot.database(path)
    db.close()
    t = 100*DAY
    stop = threading.Event()
    monkeypatch.setattr(stop,"wait",lambda _:stop.set())
    monkeypatch.setattr(context_log,"prices",{})
    def market(route,**args):
        if route=="v1/time":
            return {"serverTime":t*1000-1}
        return [[args["startTime"],"5","7","4","6","0",args["endTime"]]]
    context_log.collect(path,stop,market,"paper")
    assert set(context_log.prices["BTCUSDT"])=={t-STEP-i*DAY for i in (0,7,30)}


def test_offline_policy_not_available_to_worker():
    import settings_store, pytest
    for key in settings_store.CONTEXT_MODES:
        with pytest.raises(ValueError):
            settings_store.validate({key:"PAPER_FILTER"})


def test_replay_parity_and_membership():
    from context_replay import Experiment, simulate
    from test_worker import RULES
    bars,book,_ = sample()
    t = book.time
    observations = [bars[-1]._replace(end=t+n) for n in (0,60,120)]
    journals = []
    for policy in ("baseline","shadow","strength"):
        exp = Experiment(policy,{},[(t,["METUSDT"])])
        result,_,_ = simulate("METUSDT",bars,t,t+180,RULES,observations=observations,experiment=exp)
        assert result["fills"]==int(policy!="strength")
        journals.append(exp.journal)
    assert journals[0]==journals[1] and journals[0]["paper_fills"]
    exp = Experiment("baseline",{},[(t+180,["METUSDT"])])
    result,_,_ = simulate("METUSDT",bars,t,t+180,RULES,observations=observations,experiment=exp)
    assert result["setups"]==0


def test_bundled_calendar_loads_and_preserves_asof():
    import context_log
    from crt_context import calendar_utc, risk_context

    row = next(row for row in context_log.calendar() if row[0] == "FOMC")
    event_at = int(calendar_utc(row[1]).timestamp())
    bars, _, _ = sample()
    assert calendar_utc(row[1]).isoformat() == row[1][:-1] + "+00:00"
    assert not risk_context(bars, None, event_at-3601, 14, [row])["events"]
    assert risk_context(bars, None, event_at, 14, [row])["events"][0]["kind"] == "FOMC"
