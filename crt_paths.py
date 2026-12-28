"""Forensic paths and fixed-entry exit sensitivities. No worker integration."""
from datetime import datetime, timezone
from decimal import Decimal as D
import csv
import json

from crt_audit import CACHE, START, SPLIT, END, SYMBOLS, features, read
from risk import adjusted, quantize_step
from strategy import DAY, WEEK, STEP, monday


def utc(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat() if t else ""


def touches(bar,side,stop,target):
    adverse,favorable = (bar.low,bar.high) if side==1 else (bar.high,bar.low)
    return side*(adverse-stop)<=0,side*(favorable-target)>=0


def reprice(path,side,entry,qty,stop,tp1,tp2,tick,fee,slip,model):
    """Reprice from the next minute. Never fill at a favorable wick price."""
    remaining = qty
    pnl = -entry*qty*fee
    half = quantize_step(qty/2,D(".01"))
    for bar in path:
        mark = bar.close-side*tick
        target = tp1 if remaining==qty else tp2
        sl = side*(mark-stop)<=0
        tp = side*(mark-target)>=0
        if model=="stop_stress" and touches(bar,side,stop,target)[0]:
            sl = True
            mark = min(mark,stop-side*tick,key=lambda p:side*p)
        if not sl and not tp:
            continue
        final = sl or side*(mark-tp2)>=0
        size = remaining if final else half
        price = quantize_step(adjusted(mark,-side,slip),tick,up=side<0)
        pnl += size*(side*(price-entry)-price*fee)
        remaining -= size
        if not remaining:
            return ("SL" if sl else "TP2"),bar.end+1,pnl
    return "OPEN",None,None


def early_exit(path,side,entry,qty,edge,risk,tick,fee,slip,fills,model):
    """Paired study. A baseline exit/veto takes precedence at the same instant."""
    armed = False
    remaining = qty
    realized = -entry*qty*fee
    partials = {x[2]:x for x in fills if x[1]=="TP1"}
    for b in path[:-1]:
        now = b.end+1
        mark = b.close-side*tick
        if now in partials:
            armed |= side*(mark-entry)*qty>=risk
            remaining -= D(partials[now][4])
            realized += D(partials[now][7])
            continue
        lost = b.end%STEP==0 and side*(b.close-edge)<0
        retraced = armed and side*(mark-entry)<=0
        if (model=="boundary" and lost) or (model=="protect" and retraced):
            price = quantize_step(adjusted(mark,-side,slip),tick,up=side<0)
            return now,realized+remaining*(side*(price-entry)-price*fee)
        armed |= side*(mark-entry)*qty>=risk
    return None,None


def audit(symbol,period,bars,minutes,journal,tick):
    events = {k.split(":ENTRY_READY")[0]:json.loads(p) for k,p in journal["events"] if k.endswith(":ENTRY_READY")}
    signals = {s[0]:s for s in journal["paper_signals"]}
    fifteen = {b.end:b for b in bars}
    first = minutes[0].end
    for tr in journal["paper_trades"]:
        key,status,at,closed,entry,qty,_,risk,_,_,_,fee,slip,rate,reason = tr
        if at is None:
            continue
        assert D(rate)==0 and status in ("CLOSED","UNVERIFIED")
        _,_,side,sent,quote,stop,tp1,tp2,confirmed,_ = signals[key]
        entry,qty,risk,fee,slip,quote,stop,tp1,tp2 = map(D,(entry,qty,risk,fee,slip,quote,stop,tp1,tp2))
        e = events[key]
        edge = D(e["entry_min"] if side==1 else e["entry_max"])
        retest = e["retest_timestamp"]
        history = [b for b in bars if monday(sent)-WEEK<b.end<=sent]
        f = features(history,side,retest,quote,stop,tp1,tick)
        fills = [x for x in journal["paper_fills"] if x[0]==key]
        partial = next((x[2] for x in fills if x[1]=="TP1"),None)
        pnl = sum(D(x[7]) for x in fills)
        fees = sum(D(x[5]) for x in fills)
        # First complete 1m observation following the fill. No fill-minute wick.
        i = (at-1-first)//60+1
        j = (closed-1-first)//60+1
        path = minutes[i:j]
        assert path[0].end==at+59 and path[-1].end==closed-1
        moves = [side*(b.close-side*tick-entry)*qty/risk for b in path]
        mark = path[-1].close-side*tick
        target = tp2 if partial else tp1
        sl,tp = touches(fifteen[closed-1],side,stop,target) if closed-1 in fifteen else (False,False)
        touch,when = "",None
        if status=="UNVERIFIED":
            touch = "BOTH" if sl and tp else "SL" if sl else ("TP2" if partial else "TP1") if tp else "NONE"
            hits = [b for b in path if b.end>closed-1-STEP and any(touches(b,side,stop,target))]
            if hits:
                when = hits[0].end
            else:
                touch = "PRE_FILL_OR_MISMATCH"
        if status=="UNVERIFIED":
            diagnosis = "NO_QUOTE_"+touch
        elif pnl>=0:
            diagnosis = "NON_LOSS"
        elif partial:
            diagnosis = "TP1_THEN_SL"
        elif max(moves)>=1:
            diagnosis = "ONE_R_THEN_SL"
        elif closed-at<=STEP:
            diagnosis = "FAST_SL"
        else:
            diagnosis = "BELOW_ONE_R_SL"
        last_bar = fifteen.get(closed-1)
        row = dict(id=key,period=period,symbol=symbol,side="LONG" if side==1 else "SHORT",
            reclaim_utc=utc(confirmed),retest_utc=utc(retest),signal_utc=utc(sent),fill_utc=utc(at),
            end_utc=utc(closed),minutes=(closed-at)//60,status=status,reason=reason,diagnosis=diagnosis,
            qty=qty,entry=entry,edge=edge,sl=stop,tp1=tp1,tp2=tp2,risk=risk,fees_paid=fees,
            closed_pnl=pnl if status=="CLOSED" else None,net_r=pnl/risk if status=="CLOSED" else None,
            sl_atr=f["sl_atr"],tp1_net_r=f["tp1_net_r"],body_ok=f["body_ok"],half_ok=f["half_ok"],
            mfe_r=max(D(0),max(moves)),mae_r=max(D(0),-min(moves)),partial_utc=utc(partial),
            edge_lost_15m=any(b.end%STEP==0 and side*(b.close-edge)<0 for b in path[:-1]),
            exit_mark=mark,stop_overshoot_r=side*(stop-mark)*qty/risk if reason=="SL" else None,
            veto_high=last_bar.high if touch else None,veto_low=last_bar.low if touch else None,
            last_15m_touch=touch,first_touch_minute_end_utc=utc(when),active_target=target,
            exit_price=next((x[3] for x in fills if x[1] in ("SL","TP2")),None))
        for model in ("boundary","protect"):
            when,value = early_exit(path,side,entry,qty,edge,risk,tick,fee,slip,fills,model)
            row[model+"_utc"] = utc(when)
            row[model+"_pnl"] = value if when else row["closed_pnl"]
        for model in ("close_only","stop_stress"):
            kind,end,value = reprice(iter_minutes(minutes,i),side,entry,qty,stop,tp1,tp2,tick,fee,slip,model)
            row[model+"_exit"] = kind
            row[model+"_utc"] = utc(end)
            row[model+"_pnl"] = value
            if model=="close_only" and status=="CLOSED" and (pnl!=value or closed!=end):
                raise AssertionError((key,pnl,value,closed,end))
        yield row


def iter_minutes(minutes,start):
    for i in range(start,len(minutes)):
        yield minutes[i]


def main():
    rows = []
    for symbol in SYMBOLS:
        bars = read(CACHE,symbol,START-31*DAY,END,"15m")
        tick = D(10)**min(b.close.normalize().as_tuple().exponent for b in bars if b.end<=START)
        for period,left,right in (("calibration",START,SPLIT),("oos",SPLIT,END)):
            journal = json.loads((CACHE/f"audit-{symbol}-{period}.json").read_text())
            if journal["paper_trades"]:
                minutes = read(CACHE,symbol,left,right,"1m")
                rows.extend(audit(symbol,period,bars,minutes,journal,tick))
                del minutes
    with open("CRT_FILL_AUDIT.csv","w",encoding="utf8",newline="") as out:
        writer = csv.DictWriter(out,fieldnames=list(rows[0]),lineterminator="\n")
        writer.writeheader()
        for row in sorted(rows,key=lambda r:r["fill_utc"]):
            writer.writerow({k:round(v,10) if isinstance(v,D) else v for k,v in row.items()})


if __name__=="__main__":
    main()
