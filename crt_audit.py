"""Offline-only 12-month Monday CRT forensics on the frozen annual cohort."""
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal as D
import json
from pathlib import Path

from atr_replay import simulate
from context_replay import Experiment, SYMBOLS, epoch, read
from realtime import Rules
from strategy import DAY, STEP
from paper import PaperExecution, fill
from atr_guard import wilder
from risk import adjusted, quantize_step
import settings_store

POLICIES = ("baseline","retest","atr","tp1","atr+retest","atr+retest+tp1",
            "boundary","protect","retest+boundary","atr+retest+boundary")


def features(bars,side,retest,quote,stop,target,tick):
    candle = next(b for b in reversed(bars) if b.end==retest)
    atr = wilder(bars,14)[-1]
    profile = settings_store.DEFAULTS
    fee,slip = D(profile["taker_fee"]),D(profile["slippage"])
    entry = quantize_step(adjusted(quote,side,slip),tick,up=side==1)
    loss = quantize_step(adjusted(stop,-side,slip),tick,up=side==-1)
    take = quantize_step(adjusted(target,-side,slip),tick,up=side==-1)
    risk = side*(entry-loss)+fee*(entry+loss)
    reward = side*(take-entry)-fee*(entry+take)
    return dict(atr=atr,sl_atr=abs(quote-stop)/atr,tp1_net_r=reward/risk,
                body_ok=side*(candle.close-candle.open)>0,
                half_ok=side*(2*candle.close-candle.low-candle.high)>0)


class ExitTrial(PaperExecution):
    """Replay only. Normal fills and ambiguity vetoes take precedence."""
    def __init__(self,model):
        self.model = model
        self.armed = set()

    def _advance(self,db,row,now,decision,bars,quote,live,rules,emit):
        super()._advance(db,row,now,decision,bars,quote,live,rules,emit)
        if row[10] not in ("OPEN","TP1_PARTIAL"):
            return
        key,side = row[0],row[2]
        status,entry,qty,left,risk,fee,slip,checked = db.execute(
            "SELECT status,entry,qty,remaining,risk,taker,slip,checked FROM paper_trades WHERE id=?",
            (key,)).fetchone()
        if status not in ("OPEN","TP1_PARTIAL") or checked!=now:
            return
        mark = quote.bid if side==1 else quote.ask
        if self.model=="protect":
            if side*(mark-D(entry))*D(qty)>=D(risk):
                self.armed.add(key)
            if key not in self.armed or side*(mark-D(entry))>0:
                return
        else:
            if not bars or bars[-1].end!=now-1 or bars[-1].end%STEP:
                return
            raw, = db.execute("SELECT payload FROM execution_events WHERE event_id=?",
                              (key+":ENTRY_READY",)).fetchone()
            edge = D(json.loads(raw)["entry_min" if side==1 else "entry_max"])
            if side*(bars[-1].close-edge)>=0:
                return
        if status!=row[10]:
            return
        price = quantize_step(adjusted(mark,-side,D(slip)),rules.tick,up=side<0)
        cost = price*D(left)*D(fee)
        fill(db,key,self.model,now,price,D(left),cost,0,side*(price-D(entry))*D(left)-cost)
        db.execute("UPDATE paper_trades SET status='CLOSED',remaining='0',closed_at=?,reason=? WHERE id=?",
                   (now,self.model,key))


class Trial(Experiment):
    def __init__(self,policy,tick,decisions):
        super().__init__(policy,{},[(0,SYMBOLS)])
        self.tick = tick
        self.decisions = decisions

    def accept(self,key,symbol,now,bars,d):
        if self.policy=="baseline":
            return True
        s = d.setup
        f = features(bars,s.side,s.retest,s.quote,s.stop,d.levels.mid,self.tick)
        passed = {"boundary":True,"protect":True,"atr":f["sl_atr"]>=1,"tp1":f["tp1_net_r"]>=1,
                  "retest":f["body_ok"] and f["half_ok"]}
        return all(passed[name] for name in self.policy.split("+"))


START, SPLIT, END = map(epoch, ("2025-12-27","2026-06-29","2026-12-27"))
CACHE = Path(".venv")


def run(symbol):
    reference = {r["period"]:r for r in map(json.loads,Path("CRT_ABLATION_12M.jsonl").read_text().splitlines())
                 if r["symbol"]==symbol and r["policy"]=="baseline"}
    bars = read(CACHE,symbol,START-31*DAY,END,"15m")
    tick = D(10)**min(b.close.normalize().as_tuple().exponent for b in bars if b.end<=START)
    rules = Rules(tick,D(".01"),D(".01"),D(5))
    results = []
    for period,left,right in (("calibration",START,SPLIT),("oos",SPLIT,END)):
        obs = read(CACHE,symbol,left,right,"1m")
        if left==SPLIT:
            obs.insert(0,last)
        last = obs[-1]
        decisions = {}
        exp = Trial("baseline",tick,decisions)
        metrics,_,_ = simulate(symbol,bars,left,right,rules,observations=obs,experiment=exp)
        ref = reference[period]
        if any(ref[k]!=v for k,v in metrics.items()) or ref["trades"]!=exp.outcomes:
            raise AssertionError((symbol,period,"baseline changed"))
        (CACHE/f"audit-{symbol}-{period}.json").write_text(json.dumps(exp.journal))
        for policy in POLICIES:
            trial = exp
            if policy!="baseline":
                trial = Trial(policy,tick,decisions)
                model = policy.split("+")[-1]
                adapter = ExitTrial(model) if model in ("boundary","protect") else None
                simulate(symbol,bars,left,right,rules,observations=obs,experiment=trial,execution=adapter)
            results.append(dict(symbol=symbol,period=period,policy=policy,trades=trial.outcomes,
                signals=len(trial.journal["paper_signals"]),
                fills=[r[0] for r in trial.journal["paper_trades"] if r[2]],
                unknown=[r[0] for r in trial.journal["paper_trades"] if r[1]=="UNVERIFIED"]))
        del obs,decisions
    return results


if __name__=="__main__":
    with ProcessPoolExecutor(4) as pool:
        results = [r for group in pool.map(run,SYMBOLS) for r in group]
    Path("CRT_AUDIT_TRIALS.jsonl").write_text("".join(json.dumps(r)+"\n" for r in results))
