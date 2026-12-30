"""Chronological shared-wallet CRT replay against the verified walk-forward archives."""
import argparse
from collections import Counter
from decimal import Decimal as D
from hashlib import sha256
import json

import bot
from context_replay import read
from crt_audit import CACHE
from fetch_walk import tasks
from paper import PaperExecution, entry_budget, equity, ledger
from realtime import Book, Rules
from risk import executable_entry, quantize_step
import settings_store
import signal_queue
from strategy import STEP, WEEK, cycle_id, evaluate, monday
from walk_forward import Carry, date, folds, funding, summarize, tick_from


POLICIES = ("baseline","multi","daily")


def portfolio(capital):
    db = bot.database(":memory:")
    profile = dict(settings_store.DEFAULTS,capital=str(capital),entry_model="limit_ioc")
    with db:
        signal_queue.set_value(db,settings_store.SETTINGS_KEY,settings_store.validate(profile))
    return db


def summary(db, label, skips):
    rows = db.execute("SELECT id,status,filled_at,closed_at,risk,reason FROM paper_trades").fetchall()
    closed = [dict(id=key,closed_at=at,pnl=str(ledger(db,key)),risk=risk,reason=reason,fee="0",carry="0")
              for key,status,_,at,risk,reason in rows if status=="CLOSED"]
    result = summarize([dict(policy=label,signals=len(rows),trades=closed,
                             filled=[r[0] for r in rows if r[2]],
                             unverified=[r[0] for r in rows if r[1]=="UNVERIFIED"],
                             open_end=[r[0] for r in rows if r[1] in ("OPEN","TP1_PARTIAL")])],label)
    result.update(win_rate=result["wins"]/len(closed) if closed else None,
                  skips=dict(skips), marked_equity=str(equity(db)))
    for kind,column,target in (("FUNDING","funding","funding_paid"),("CARRY","funding","funding_paid"),
                               (None,"fee","fees")):
        amounts = db.execute(f"SELECT {column} FROM paper_fills WHERE (? IS NULL OR kind=?)",(kind,kind))
        result[target] += sum((D(value) for value, in amounts),D(0))
    return result


def run(symbols, windows):
    manifest = dict(reversed(line.split()) for line in (CACHE/"walk.sha256").read_text().splitlines())
    for symbol,kind,month in tasks():
        if symbol in symbols:
            name = f"{symbol}-{kind}-{month}.zip"
            if manifest.get(name) != sha256((CACHE/name).read_bytes()).hexdigest():
                raise ValueError(f"Bad archive {name}")
    leftmost,rightmost = windows[0][0],windows[-1][-1]
    history = {s:read(CACHE,s,leftmost,rightmost,"15m") for s in symbols}
    rates = {s:funding(s) for s in symbols}
    wallets = {(p,c):portfolio(c) for p in POLICIES for c in (15,50)}
    skips = {k:Counter() for k in wallets}
    seen_skips = {k:set() for k in wallets}
    sessions = {}
    engines = {s:Carry(PaperExecution(),rates[s]) for s in symbols}
    for train,left,right in windows:
        minutes = {s:read(CACHE,s,left,right,"1m") for s in symbols}
        filters = {s:Rules(tick_from(history[s],train,left),D(".01"),D(".01"),D(5)) for s in symbols}
        watching, intrabar, recent, structures = {}, {}, {}, {}
        for offset, end in enumerate(range(left+60,right+1,60)):
            now = end+1
            for symbol in symbols:
                bar = minutes[symbol][offset]
                slot = end//STEP*STEP
                floor = monday(now)-WEEK
                if symbol not in recent or end%STEP==0:
                    recent[symbol] = history[symbol][(floor-leftmost)//STEP:(slot-leftmost)//STEP]
                bars = recent[symbol]
                if end%STEP:
                    prior = intrabar.get(symbol)
                    live = (bar if prior is None else
                            bar._replace(low=min(bar.low,prior.low),high=max(bar.high,prior.high)))
                else:
                    live = None
                intrabar[symbol] = live
                active = any(s == symbol for s, _ in sessions.values())
                if not (active or end%STEP==0 or now<=watching.get(symbol,0)):
                    continue
                rules = filters[symbol]
                mark = quantize_step(bar.close,rules.tick)
                # Candle close, one tick each side, and 1% of observed minute volume as depth proxies.
                depth = bar.volume*D(".01")
                book = Book(mark-rules.tick,mark+rules.tick,now,depth,depth,offset)
                decisions = {}
                for family in ("weekly","daily"):
                    index = symbol,family
                    if index not in structures or end%STEP==0:
                        structures[index] = evaluate(symbol,now,bars,None,rules.tick,daily=family=="daily")
                    decision = structures[index]
                    if decision.code=="WAIT_EXECUTABLE":
                        if now>decision.setup.expires:
                            decision = decision._replace(code="RETEST_EXPIRED")
                        else:
                            decision = evaluate(symbol,now,bars,book,rules.tick,live=live,rules=rules,
                                                daily=family=="daily")
                    decisions[family] = decision
                    if decision.setup and decision.setup.expires and decision.code not in bot.INVALID_ENTRY:
                        watching[symbol] = max(watching.get(symbol,0),decision.setup.expires)
                for wallet,db in wallets.items():
                    policy,_ = wallet
                    decision = decisions["daily" if policy=="daily" else "weekly"]
                    setup = decision.setup
                    current = sessions.get(wallet)
                    if current and current[0]==symbol:
                        signal_queue.consume(db,now)
                        engines[symbol].advance(db,symbol,now,decision,bars[-2:],book,live,rules)
                        state, = db.execute("SELECT status FROM paper_trades WHERE id=?",(current[1],)).fetchone()
                        if state not in ("WAIT_FILL","OPEN","TP1_PARTIAL"):
                            sessions.pop(wallet)
                    if not setup:
                        continue
                    key = cycle_id(symbol,now,decision,policy)
                    reason = decision.code
                    if decision.message:
                        if wallet in sessions:
                            reason = "MAX_POSITIONS"
                        else:
                            budget,cash = entry_budget(db,now)
                            target = decision.levels.high if setup.side==1 else decision.levels.low
                            checked = executable_entry(book,now,setup,target,rules.tick,rules=rules,
                                risk_budget=budget,cash=cash,db=db,settings_now=now,equity=equity(db,now),
                                tp1=decision.levels.mid)
                            reason = checked.reason
                            if reason=="OK":
                                with db:
                                    published = signal_queue.publish(db,key,symbol,now,decision)
                                if published:
                                    signal_queue.consume(db,now)
                                    sessions[wallet] = symbol,key
                                else:
                                    reason = "DUPLICATE"
                    tag = symbol,setup.confirmed,reason
                    if reason!="OK" and tag not in seen_skips[wallet]:
                        skips[wallet][reason] += 1
                        seen_skips[wallet].add(tag)
        print(json.dumps(dict(test=date(left),end=date(right), cumulative=[
            dict(capital=c,**summary(db,p,skips[p,c])) for (p,c),db in wallets.items()]),default=str),flush=True)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--months",type=int,choices=(12,24),default=12)
    args = parser.parse_args()
    run(("SOLUSDT","XRPUSDT","DOGEUSDT","ADAUSDT"),list(folds())[-(args.months//3):])
