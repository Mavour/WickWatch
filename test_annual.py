"""Regression tests for annual archive slicing and offline decision reuse."""
from zipfile import ZipFile

import pytest

from audit_backtest import epoch
from atr_replay import simulate
from context_replay import Experiment, read
from strategy import DAY, STEP
from test_worker import RULES, sample


def archive(folder,date,start,count,missing=None):
    name = "SOLUSDT-15m-"+date
    with ZipFile(folder/(name+".zip"),"w") as z:
        z.writestr(name+".csv","open_time,open,high,low,close,volume,close_time\n"+"".join(
            f"{t*1000},5,7,4,6,1,{(t+STEP)*1000-1}\n"
            for t in range(start,start+count*STEP,STEP) if t!=missing))


def test_monthly_slice_daily_fallback_and_gap(tmp_path):
    start = epoch("2026-02-28")
    archive(tmp_path,"2026-02",start-DAY,192)
    archive(tmp_path,"2026-03-01",start+DAY,96)
    bars = read(tmp_path,"SOLUSDT",start,start+2*DAY,"15m")
    assert len(bars)==192 and bars[0].end==start+STEP and bars[-1].end==start+2*DAY
    archive(tmp_path,"2026-02",start-DAY,192,missing=start+STEP)
    with pytest.raises(ValueError,match="Gap"):
        read(tmp_path,"SOLUSDT",start,start+2*DAY,"15m")


def test_cached_ablation_matches_independent_simulation():
    bars,book,_ = sample()
    t = book.time
    observations = [bars[-1]._replace(end=t+n) for n in (0,60,120)]
    cache = {}
    def run(policy,decisions):
        exp = Experiment(policy,{},[(t,["METUSDT"])])
        exp.decisions = decisions
        metrics,_,_ = simulate("METUSDT",bars,t,t+180,RULES,observations=observations,experiment=exp)
        return metrics,exp.journal,exp.outcomes
    assert run("shadow",cache)[0]["fills"]==1 and cache
    for policy in ("atr","reaction","strength"):
        assert run(policy,cache)==run(policy,None)
