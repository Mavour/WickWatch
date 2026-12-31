"""Compare PAPER ATR policies on official futures candles, with explicit quote proxies."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
import json
import re

from audit_backtest import archive_day, epoch
import bot
import config
from paper import PaperExecution, entry_budget, ledger
from realtime import Book, Rules
from risk import executable_entry
import paper_worker
import settings_store
import signal_queue
from strategy import DAY, STEP, WEEK, evaluate, monday


def simulate(symbol,bars,left,right,rules,threshold=None,observations=None,*,experiment=None,execution=None):
    db = bot.database(":memory:")
    execution = execution or PaperExecution()
    profile = dict(settings_store.DEFAULTS)
    profile.update(atr_mode="OFF" if threshold is None else "PAPER_FILTER",
                   atr_threshold=threshold if threshold is not None else "1")
    if experiment:
        experiment.configure(profile)
    with db:
        signal_queue.set_value(db,settings_store.SETTINGS_KEY,settings_store.validate(profile))
    start = bars[0].end-STEP
    eligible = set()
    completed = set()
    veto = set()
    active = False
    watch_until = 0
    index = -1
    intrabar = None
    for seq,bar in enumerate(observations if observations is not None else bars):
        if not left <= bar.end < right:
            continue
        now = bar.end+1
        week = monday(now)
        key = f"{symbol}:{week}"
        slot_end = (bar.end//STEP+1)*STEP
        if bar.end%STEP:
            if intrabar and intrabar.end == slot_end:
                intrabar = intrabar._replace(high=max(intrabar.high,bar.high),
                                             low=min(intrabar.low,bar.low),close=bar.close)
            else:
                intrabar = bar._replace(end=slot_end)
        else:
            intrabar = None
        if not active and (key in completed or now<week+DAY or (bar.end%STEP and now>watch_until)):
            continue
        while index+1<len(bars) and bars[index+1].end<=bar.end:
            index += 1
        history = bars[max(0,(week-WEEK-start)//STEP):index+1]
        book = Book(bar.close-rules.tick,bar.close+rules.tick,now,D(10**6),D(10**6),seq)
        cache = experiment.decisions if experiment else None
        if cache is not None and now in cache:
            decision = cache[now]
        else:
            decision = evaluate(symbol,now,history,book,rules.tick,rules=rules,db=db,live=intrabar)
            if cache is not None:
                cache[now] = decision
        if experiment and decision.setup:
            if decision.code=="PRE_ENTRY_SL":
                veto.add(decision.setup.confirmed)
            if decision.setup.confirmed in veto:
                decision = decision._replace(code="PRE_ENTRY_SL",message="")
        if decision.setup and decision.setup.expires and decision.code not in bot.INVALID_ENTRY:
            watch_until = decision.setup.expires
        elif decision.code in bot.INVALID_ENTRY:
            watch_until = 0
        if active:
            with db:
                signal_queue.validation_event(db,symbol,now,decision,bot.INVALID_ENTRY)
            signal_queue.consume(db,now)
            execution.advance(db,symbol,now,decision,history,book,live=intrabar,rules=rules)
            active = bool(db.execute("SELECT 1 FROM paper_trades WHERE status IN "
                                     "('OPEN','TP1_PARTIAL','WAIT_FILL')").fetchone())
        if experiment and not experiment.member(symbol,now):
            continue
        if decision.message:
            eligible.add(key)
        if decision.message and key not in completed:
            setup = decision.setup
            budget,cash = entry_budget(db,now)
            target = decision.levels.high if setup.side==1 else decision.levels.low
            check = executable_entry(book,now,setup,target,rules.tick,rules=rules,db=db,
                                     risk_budget=budget,cash=cash)
            if check.reason != "OK":
                continue
            if experiment and not experiment.accept(key,symbol,now,history,decision):
                completed.add(key)
                continue
            with db:
                paper_worker.promote(db,key,symbol,now,book,rules,decision,
                                     (setup.confirmed,setup.retest,setup.expires),bars=history,
                                     replay_context=experiment.data if experiment else None)
            completed.add(key)
            signal_queue.consume(db,now)
            active = bool(db.execute("SELECT 1 FROM paper_trades WHERE status IN "
                                     "('OPEN','TP1_PARTIAL','WAIT_FILL')").fetchone())
    trades = db.execute("SELECT id,status,risk,filled_at,reason FROM paper_trades ORDER BY closed_at,id").fetchall()
    outcomes = [(key,ledger(db,key),D(risk),reason) for key,state,risk,_,reason in trades if state=="CLOSED"]
    wins = {key for key,pnl,_,_ in outcomes if pnl>0}
    gain = sum((pnl for _,pnl,_,_ in outcomes if pnl>0),D(0))
    loss = -sum((pnl for _,pnl,_,_ in outcomes if pnl<0),D(0))
    net = equity = peak = drawdown = D(0)
    for _,pnl,_,_ in outcomes:
        equity += pnl
        peak = max(peak,equity)
        drawdown = max(drawdown,peak-equity)
        net += pnl
    n = len(outcomes)
    result = dict(setups=len(eligible),signals=len(trades),fills=sum(fill is not None for _,_,_,fill,_ in trades),
                  closed=n,stops=sum(reason=="SL" for _,_,_,reason in outcomes),
                  unverified=sum(state=="UNVERIFIED" for _,state,*_ in trades),
                  filtered=db.execute("SELECT COALESCE(SUM(filtered),0) FROM atr_audit").fetchone()[0],
                  win_rate=f"{len(wins)/n:.1%}" if n else None,net=f"{net:.4f}",
                  expectancy=f"{sum(pnl/risk for _,pnl,risk,_ in outcomes)/n:.3f}" if n else None,
                  profit_factor=f"{gain/loss:.3f}" if loss else ("inf" if gain else None),
                  max_closed_drawdown=f"{drawdown:.4f}")
    filtered = {key for key, in db.execute("SELECT signal_id FROM atr_audit WHERE filtered=1")}
    if experiment:
        closes = dict(db.execute("SELECT id,closed_at FROM paper_trades"))
        experiment.outcomes = [dict(id=key,closed_at=closes[key],pnl=str(pnl),risk=str(risk),reason=reason)
                               for key,pnl,risk,reason in outcomes]
        experiment.journal = {}
        for table in ("paper_signals","paper_trades","paper_fills","paper_margin"):
            columns = ",".join(row[1] for row in db.execute(f"PRAGMA table_info({table})"))
            experiment.journal[table] = db.execute(f"SELECT {columns} FROM {table} ORDER BY rowid").fetchall()
        experiment.journal["events"] = db.execute("SELECT event_id,payload FROM execution_events ORDER BY rowid").fetchall()
    db.close()
    return result,wins,filtered


def download(symbol,start,end,interval="15m"):
    with ThreadPoolExecutor(max_workers=6) as pool:
        bars = [b for batch in pool.map(lambda at: archive_day(symbol,at,interval),range(start,end,DAY)) for b in batch]
    step = 60 if interval=="1m" else STEP
    if [b.end for b in bars] != list(range(start+step,end+1,step)):
        raise ValueError(f"{symbol}: candle gap")
    return bars


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols",nargs="+",default=list(config.SYMBOLS))
    parser.add_argument("--train",default="2026-12-01")
    parser.add_argument("--test",default="2026-12-14")
    parser.add_argument("--end",default="2026-12-26")
    parser.add_argument("--quote-interval",choices=("1m","15m"),default="1m")
    args = parser.parse_args()
    train,test,end = map(epoch,(args.train,args.test,args.end))
    if not train < test < end or any(stamp%DAY for stamp in (train,test,end)):
        parser.error("Use increasing UTC dates at midnight")
    if any(not re.fullmatch(r"[A-Za-z0-9]+USDT",s) for s in args.symbols):
        parser.error("Use Binance USD-M USDT symbols")
    for symbol in args.symbols:
        bars = download(symbol,monday(train)-WEEK,end)
        observations = download(symbol,train,end,"1m") if args.quote_interval=="1m" else None
        tick = D(10)**min(b.close.normalize().as_tuple().exponent for b in bars if b.end<=train)
        # Proxy filters: fixed simulated minimum and conservative quantity precision.
        rules = Rules(tick,D(".01"),D(".01"),D("5"))
        for name,left,right in (("calibration",train,test),("out_of_sample",test,end)):
            before,winners,_ = simulate(symbol,bars,left,right,rules,observations=observations)
            print(json.dumps({"symbol":symbol,"period":name,"filter":"OFF",**before,"missed_winners":0}),flush=True)
            for threshold in (".5",".75","1","1.5"):
                after,_,blocked = simulate(symbol,bars,left,right,rules,threshold,observations)
                print(json.dumps({"symbol":symbol,"period":name,"filter":threshold,**after,
                                  "missed_winners":len(winners&blocked)}),flush=True)


if __name__ == "__main__":
    main()
