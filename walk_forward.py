"""Frozen 13-week rolling calibration / 13-week forward tests. Offline only."""
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal as D
from hashlib import sha256
import csv
import json
from pathlib import Path
from zipfile import ZipFile

from context_replay import read, epoch, simulate
from crt_audit import Trial, ExitTrial, CACHE
from fetch_walk import UNIVERSE, tasks
from paper import PaperExecution, fill
from realtime import Rules
from strategy import WEEK

FIRST = epoch("2023-12-25")
SPAN = 13*WEEK
COMBO = "atr+retest+boundary"


def folds():
    for i in range(8):
        left = FIRST+i*SPAN
        yield left-SPAN,left,left+SPAN


def date(t):
    return datetime.fromtimestamp(t,timezone.utc).date().isoformat()


def funding(symbol):
    rates = {}
    for name,kind,month in tasks():
        if name!=symbol or kind!="fundingRate":
            continue
        prefix = f"{name}-{kind}-{month}"
        with ZipFile(CACHE/(prefix+".zip")) as z, z.open(prefix+".csv") as f:
            for line in f:
                stamp,hours,rate = line.strip().split(b",")
                if stamp==b"calc_time":
                    continue
                t = int(stamp)//1000
                if t in rates or t%28800 or int(hours)!=8 or not D(rate.decode()).is_finite():
                    raise ValueError((symbol,stamp,hours))
                rates[t] = D(rate.decode())
    for t in range(FIRST,FIRST+8*SPAN,28800):
        if t not in rates:
            raise ValueError(f"Missing funding {symbol} {t}")
    return rates


class Carry:
    """Use settlement rates only once their timestamps have passed."""
    def __init__(self,engine,rates):
        self.engine,self.rates = engine,rates

    def advance(self,db,symbol,now,decision,bars,book,live,rules):
        t = now-1
        if t in self.rates:
            price = (book.bid+book.ask)/2
            with db:
                for key,side,left in db.execute(
                    "SELECT id,side,remaining FROM paper_trades JOIN paper_signals USING(id) "
                    "WHERE status IN ('OPEN','TP1_PARTIAL') AND filled_at<?",(t,)).fetchall():
                    amount = side*D(left)*price*self.rates[t]
                    fill(db,key,"CARRY",t,price,D(left),0,amount,-amount)
        return self.engine.advance(db,symbol,now,decision,bars,book,live,rules)


def tick_from(bars,start,left):
    return D(10)**min(b.close.normalize().as_tuple().exponent for b in bars if start<b.end<=left)


def run(symbol,*,policies=("baseline",COMBO), make_trial=Trial, prefix="walk"):
    manifest = {name:digest for digest,name in
                (line.split() for line in (CACHE/"walk.sha256").read_text().splitlines())}
    for s,kind,month in tasks():
        if s==symbol:
            filename = f"{s}-{kind}-{month}.zip"
            if manifest.get(filename)!=sha256((CACHE/filename).read_bytes()).hexdigest():
                raise ValueError(f"Missing checksum or changed file {filename}")
    rates = funding(symbol)
    bars = read(CACHE,symbol,FIRST-SPAN,FIRST+8*SPAN,"15m")
    path = CACHE/f"{prefix}-{symbol}.jsonl"
    with path.open("w",encoding="utf8") as output:
        for start,left,right in folds():
            obs = read(CACHE,symbol,left,right,"1m")
            tick = tick_from(bars,start,left)
            rules = Rules(tick,D(".01"),D(".01"),D(5))
            decisions = {}
            for policy in policies:
                trial = make_trial(policy,tick,decisions)
                if hasattr(trial,"calibrate"):
                    trial.calibrate(bars,start,left)
                trial.history = [(start,UNIVERSE)]
                engine = ExitTrial("boundary") if policy==COMBO else PaperExecution()
                metrics,_,_ = simulate(symbol,bars,left,right,rules,observations=obs,
                    experiment=trial,execution=Carry(engine,rates))
                journal = trial.journal
                for trade in trial.outcomes:
                    fills = [f for f in journal["paper_fills"] if f[0]==trade["id"]]
                    if any(f[1]=="FUNDING" and D(f[6])!=0 for f in fills):
                        raise ValueError("Duplicate funding model")
                    trade.update(fee=str(sum(D(f[5]) for f in fills)),
                                 carry=str(sum(D(f[6]) for f in fills)))
                result = dict(symbol=symbol,train=date(start),test=date(left),end_exclusive=date(right),
                              policy=policy,tick=str(tick),signals=metrics["signals"],
                              filled=[r[0] for r in journal["paper_trades"] if r[2]],
                              unverified=[r[0] for r in journal["paper_trades"] if r[1]=="UNVERIFIED"],
                              open_end=[r[0] for r in journal["paper_trades"] if r[1] in ("OPEN","TP1_PARTIAL")],
                              trades=trial.outcomes)
                if hasattr(trial,"threshold"):
                    result.update(threshold=str(trial.threshold),blocked=sorted(trial.blocked))
                print(json.dumps(result),file=output,flush=True)
            del obs,decisions
    return symbol


def summarize(rows,policy):
    selected = [r for r in rows if r["policy"]==policy]
    winners = {t["id"] for r in rows if r["policy"]=="baseline" for t in r["trades"] if D(t["pnl"])>0}
    fills = {k for r in selected for k in r["filled"]}
    trades = sorted((t for r in selected for t in r["trades"]),key=lambda t:(t["closed_at"],t["id"]))
    net = peak = dd = gain = loss = rr = fees = carry = D(0)
    for trade in trades:
        pnl = D(trade["pnl"])
        net += pnl
        peak = max(peak,net)
        dd = max(dd,peak-net)
        gain += max(pnl,0)
        loss -= min(pnl,0)
        rr += pnl/D(trade["risk"])
        fees += D(trade["fee"])
        carry += D(trade["carry"])
    stopped = {t["id"] for r in rows if r["policy"]=="baseline" for t in r["trades"] if t["reason"]=="SL"}
    blocked = {key for r in selected for key in r.get("blocked",[])}
    summary = dict(policy=policy,signals=sum(r["signals"] for r in selected),fills=len(fills),
                unverified=sum(len(r["unverified"]) for r in selected),
                open_end=sum(len(r["open_end"]) for r in selected),closed=len(trades),
                wins=sum(D(t["pnl"])>0 for t in trades),stops=sum(t["reason"]=="SL" for t in trades),
                boundary=sum(t["reason"]=="boundary" for t in trades),
                missed_winners=len(winners-fills),fees=round(fees,6),funding_paid=round(carry,6),
                net=round(net,6),expectancy_r=round(rr/len(trades),4) if trades else None,
                profit_factor=round(gain/loss,4) if loss else ("inf" if gain else None),
                drawdown=round(dd,6))
    if any("blocked" in r for r in selected):
        summary["baseline_sl_blocked"] = len(stopped&blocked)
    return summary


def report(*,policies=("baseline",COMBO), prefix="walk", output="CRT_WALK"):
    raw = []
    for symbol in UNIVERSE:
        records = list(map(json.loads,(CACHE/f"{prefix}-{symbol}.jsonl").read_text().splitlines()))
        expected = [(date(a),date(b),date(c),policy) for a,b,c in folds() for policy in policies]
        actual = [(r["train"],r["test"],r["end_exclusive"],r["policy"]) for r in records]
        if actual!=expected or any(r["symbol"]!=symbol for r in records):
            raise ValueError(f"Incomplete study: {symbol}")
        for r in records:
            ids = [t["id"] for t in r["trades"]]+r["unverified"]+r["open_end"]
            if sorted(ids)!=sorted(r["filled"]):
                raise ValueError(f"Unreconciled fills {symbol}")
            for t in r["trades"]:
                if not epoch(r["test"])<=t["closed_at"]<epoch(r["end_exclusive"]):
                    raise ValueError("Exit outside test fold")
        raw.extend(records)
    groups = [("all",raw),("new_assets",[r for r in raw if r["symbol"]!="SOLUSDT"])]
    for key in ("test","symbol"):
        groups.extend((label,[r for r in raw if r[key]==label]) for label in sorted({r[key] for r in raw}))
    results = [dict(group=label,**summarize(rows,policy)) for label,rows in groups for policy in policies]
    Path(output+".jsonl").write_text("".join(json.dumps(r)+"\n" for r in raw),encoding="utf8")
    with open(output+".csv","w",encoding="utf8",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=list(results[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)


if __name__=="__main__":
    with ProcessPoolExecutor(4) as pool:
        for s in pool.map(run,UNIVERSE):
            print(s,flush=True)
    report()
