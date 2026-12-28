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
        assert ("RS vs BTC" in db.execute("SELECT note FROM execution_notices").fetchone()[0])==(mode=="SHADOW")
        db.close()
    assert payloads[0]==payloads[1]
