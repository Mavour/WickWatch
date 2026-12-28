"""Replay-only invariants for loss classification, exit priority and sensitivity."""
from decimal import Decimal as D

import pytest

from atr_replay import simulate
from crt_audit import ExitTrial, Trial
from crt_paths import reprice, touches
from strategy import Bar, STEP
from test_worker import RULES, sample


@pytest.mark.parametrize("short",[False,True])
@pytest.mark.parametrize("wick",[False,True])
def test_boundary_exit_is_closed_only_and_never_overrides_veto(short,wick):
    bars,book,d = sample(short)
    t = book.time
    s = d.setup
    if short:
        # Keep the short fixture within the unchanged CROSS liquidation buffer.
        bars[-17:-1] = [b._replace(high=D("110.55")) for b in bars[-17:-1]]
        s = s._replace(stop=D("110.56"))
    close = s.edge-s.side*D(".2")
    low,high = sorted((close,s.edge))
    if wick:
        if short:
            high = s.stop
        else:
            low = s.stop
    last = Bar(t+STEP,high,low,close)
    obs = [bars[-1],bars[-1]._replace(end=t+60),last._replace(end=t+120),last]
    trial = Trial("baseline",RULES.tick,{})
    simulate("METUSDT",bars+[last],t,t+STEP+60,RULES,observations=obs,
             experiment=trial,execution=ExitTrial("boundary"))
    tr, = trial.journal["paper_trades"]
    assert tr[3]==t+STEP+1
    if wick:
        assert tr[1]=="UNVERIFIED" and not trial.outcomes
    else:
        assert tr[1]=="CLOSED" and tr[-1]=="boundary"
        assert D(trial.outcomes[0]["pnl"])<0


def test_wick_cannot_create_favorable_fill():
    bar = Bar(60,D(110),D(99),D(100))
    args = 1,D(100),D(1),D(95),D(105),D(110),D(".01"),D(".0005"),D(".0002")
    for model in ("close_only","stop_stress"):
        assert reprice([bar],*args,model)==("OPEN",None,None)
    both = bar._replace(low=D(94))
    assert touches(both,1,D(95),D(105))==(True,True)
    assert reprice([both],*args,"close_only")[0]=="OPEN"
    kind,when,pnl = reprice([both],*args,"stop_stress")
    assert (kind,when)==("SL",61) and pnl<-5


def test_protect_requires_prior_one_r():
    bars,book,d = sample()
    t = book.time
    for high in (D("100.5"),D(102)):
        obs = [bars[-1]._replace(end=t+i*60,close=p,high=max(p,D(101)))
               for i,p in enumerate(map(D,("100.1","100.1",high,"100.1")))]
        trial = Trial("baseline",RULES.tick,{})
        simulate("METUSDT",bars,t,t+240,RULES,observations=obs,experiment=trial,execution=ExitTrial("protect"))
        assert bool(trial.outcomes)==(high==102)
        if trial.outcomes:
            assert trial.outcomes[0]["reason"]=="protect" and D(trial.outcomes[0]["pnl"])<0


def test_frozen_audit_reconciles_to_annual_baseline():
    import csv
    import json
    from pathlib import Path
    from collections import Counter
    with Path("CRT_FILL_AUDIT.csv").open(encoding="utf8") as src:
        rows = list(csv.DictReader(src))
    assert len(rows)==len({x["id"] for x in rows})==74
    closed = {x["id"]:D(x["closed_pnl"]) for x in rows if x["status"]=="CLOSED"}
    annual = [json.loads(line) for line in Path("CRT_ABLATION_12M.jsonl").read_text().splitlines()]
    assert closed=={t["id"]:D(t["pnl"]) for r in annual if r["policy"]=="baseline" for t in r["trades"]}
    assert sum(p<0 for p in closed.values())==55
    unresolved = [x for x in rows if x["status"]=="UNVERIFIED"]
    assert Counter(x["last_15m_touch"] for x in unresolved)=={"SL":6,"TP1":5,"TP2":2}
    for x in unresolved:
        side = 1 if x["side"]=="LONG" else -1
        stop,target,mark = map(D,(x["sl"],x["active_target"],x["exit_mark"]))
        assert side*(mark-stop)>0 and side*(mark-target)<0
        assert x["first_touch_minute_end_utc"] and not x["closed_pnl"]
