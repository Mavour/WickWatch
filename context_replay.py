"""Offline, chronological CRT ablations using monthly or daily Binance USD-M ZIPs."""
import argparse
import csv
from calendar import monthrange
from collections import Counter
from statistics import median
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal as D
from io import TextIOWrapper
import json
import sys
from pathlib import Path
from zipfile import ZipFile

import atr_guard
from atr_replay import simulate
from audit_backtest import epoch
import context_log
from realtime import Rules
import settings_store
from strategy import Bar, DAY, STEP

SYMBOLS = ("SOLUSDT","HYPEUSDT","METUSDT","BTCUSDT")
POLICIES = ("baseline","shadow","atr","session","reaction","strength","session+reaction","atr+session+reaction+strength")


def read(folder,symbol,start,end,interval):
    step = STEP if interval=="15m" else 60
    bars = []
    day = start
    while day<end:
        date = datetime.fromtimestamp(day,timezone.utc).date()
        prefix = f"{symbol}-{interval}"
        month = f"{prefix}-{date:%Y-%m}"
        if (folder/(month+".zip")).exists():
            name = month
            day += (monthrange(date.year,date.month)[1]-date.day+1)*DAY
        else:
            name = f"{prefix}-{date}"
            day += DAY
        with ZipFile(folder/(name+".zip")) as z, z.open(name+".csv") as stream:
            for row in csv.reader(TextIOWrapper(stream)):
                if row[0].isdigit():
                    t = int(row[6])//1000+1
                    if not start<t<=end:
                        continue
                    if t!=start+(len(bars)+1)*step or int(row[0])!=(t-step)*1000:
                        raise ValueError(f"Gap in {name} at {t}")
                    bars.append(Bar(t,*map(D,row[2:5]),D(row[1]),D(row[5]),
                                    D(row[9]) if len(row)>9 else None))
    if len(bars)*step!=end-start:
        raise ValueError(f"Incomplete {symbol}")
    return bars


def members_at(history,now):
    return next((members for t,members in reversed(history) if t<=now),())


class Experiment:
    def __init__(self,policy,quotes,history):
        self.policy,self.quotes,self.history = policy,quotes,history
        self.decisions = None
        self.data = None
        self.regimes = {}
        self.blocked = set()

    def configure(self,profile):
        if self.policy=="shadow":
            profile["atr_mode"] = "SHADOW"
        else:
            profile.update(dict.fromkeys(settings_store.CONTEXT_MODES,"OFF"))

    def member(self,symbol,now):
        return symbol in members_at(self.history,now)

    def accept(self,key,symbol,now,bars,d):
        members = members_at(self.history,now)
        if self.policy=="baseline":
            return True
        data = context_log.snapshot(bars,now,d,settings_store.validate({}),None,self.quotes,members,symbol)
        if not data.get("session") or not data.get("reaction") or not data.get("news"):
            raise ValueError("Incomplete replay context. Check IANA tzdata and closed candles.")
        self.data = data
        ratio = data["news"]["relative_atr"]
        self.regimes[key] = "high" if ratio>=D("1.5") else "low" if ratio<D(".75") else "normal"
        reaction = data["reaction"]
        passed = {"shadow":True,
                  "atr":atr_guard.snapshot(bars,now,d.setup,14,"15m",D(1))["reason"]=="OK",
                  "session":any(e["confluence"] for e in data["session"]["events"]),
                  "reaction":bool(reaction["engulf_30m"] or reaction["reclaim_1h"]),
                  "strength":data["strength"].get("7",{}).get("supports") if symbol!="BTCUSDT" else True}
        if all(passed[k] for k in self.policy.split("+")):
            return True
        self.blocked.add(key)
        return False


def run(args):
    folder,symbol,train,test,end,history = args
    start = train-31*DAY
    universe = {s for _,names in history for s in names}|{"BTCUSDT"}
    prices = {}
    for name in sorted(universe):
        series = read(folder,name,start,end,"15m")
        prices[name] = {b.end:b.close for b in series}
        if name==symbol:
            bars = series

    tick = D(10)**min(b.close.normalize().as_tuple().exponent for b in bars if b.end<=train)
    rules = Rules(tick,D(".01"),D(".01"),D(5))
    rows = []
    for period,left,right in (("calibration",train,test),("oos",test,end)):
        observations = read(folder,symbol,left,right,"1m")
        if left!=train:
            # Preserve the close at the split available to the original continuous feed.
            observations.insert(0,last_observation)
        last_observation = observations[-1]
        decisions = {}
        values = atr_guard.wilder(bars,14)
        relative = [v/b.close for v,b in zip(values,bars[14:])]
        coverage = Counter()
        for i,b in enumerate(bars[14:]):
            if left<=b.end<right and symbol in members_at(history,b.end):
                r = relative[i]/median(relative[i-50:i])
                coverage["high" if r>=D("1.5") else "low" if r<D(".75") else "normal"] += 1
        for policy in POLICIES:
            print(symbol,period,policy,file=sys.stderr,flush=True)
            exp = Experiment(policy,prices,history)
            # Only reuse the price-based CRT evaluation for offline ablations.
            # Baseline and SHADOW run independently. Sizing/execution always run afresh.
            exp.decisions = None if policy=="baseline" else decisions
            metrics,wins,_ = simulate(symbol,bars,left,right,rules,observations=observations,experiment=exp)
            if policy=="baseline":
                reference,winners = exp.journal,wins
            if policy=="shadow" and reference!=exp.journal:
                raise AssertionError(f"SHADOW divergence {symbol} {period}")
            metrics["filtered"] = len(exp.blocked)
            filled = {r[0] for r in exp.journal["paper_trades"] if r[2] is not None}
            rows.append(dict(symbol=symbol,period=period,policy=policy,**metrics,
                             missed_winners=len(winners-filled),
                             bars_by_atr=coverage if policy=="shadow" else None,
                             regimes=exp.regimes if policy=="shadow" else None,
                             trades=exp.outcomes,tick=str(tick)))
        del observations,decisions
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--membership",type=Path,help="JSON list of [effective epoch, symbols]")
    parser.add_argument("--train",default="2026-11-02")
    parser.add_argument("--test",default="2026-11-30")
    parser.add_argument("--end",default="2026-12-26")
    args = parser.parse_args()
    train,test,end = map(epoch,(args.train,args.test,args.end))
    if not train<test<end or any(t%DAY for t in (train,test,end)):
        parser.error("Expected increasing UTC midnights")
    history = json.loads(args.membership.read_text()) if args.membership else [(0,SYMBOLS)]
    symbols = sorted({s for _,names in history for s in names})
    if (not symbols or any(len(names)!=len(set(names)) for _,names in history)
            or any(not s.isalnum() or not s.endswith("USDT") for s in symbols)
            or any(a[0]>=b[0] for a,b in zip(history,history[1:]))):
        parser.error("Invalid membership snapshots")
    with ProcessPoolExecutor(max_workers=4) as pool:
        for rows in pool.map(run,[(args.folder,s,train,test,end,history) for s in symbols]):
            for row in rows:
                print(json.dumps(row),flush=True)


if __name__=="__main__":
    main()
