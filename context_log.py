"""Best-effort annotations. No network calls or execution decisions in observe()."""
from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3
import time
from http.client import HTTPException

import crt_context as ctx
import order_flow
from market_data import closed_bar
import settings_store as store
from strategy import DAY, STEP

SCHEMA = """
CREATE TABLE IF NOT EXISTS crt_audit(
 signal_id TEXT, retest INTEGER, stamp INTEGER, snapshot TEXT,
 PRIMARY KEY(signal_id,retest));
"""
prices = {}


def collect(path,stop,market,mode):
    """Fetch only exact endpoints, publishing immutable snapshots to the worker."""
    global prices
    with closing(sqlite3.connect(path)) as db:
        while not stop.is_set():
            try:
                config = store.validate(store._stored(db) if mode=="paper" else {})
                end = int(time.time())//STEP*STEP
                symbols = {s for s, in db.execute("SELECT symbol FROM watchlist")}
                if config["strength_mode"]!="OFF":
                    if end not in prices.get(ctx.BTC,{}):
                        end = market("v1/time")["serverTime"]//1000//STEP*STEP
                    for symbol in sorted(symbols|{ctx.BTC}):
                        values = {}
                        for day in (0,7,30):
                            if stop.is_set():
                                return
                            t = end-day*DAY
                            if t in prices.get(symbol,{}):
                                values[t] = prices[symbol][t]
                                continue
                            rows = market("v1/klines",symbol=symbol,interval="15m",limit=1,
                                          startTime=(t-STEP)*1000,endTime=t*1000-1)
                            if rows and time.time()>=t:
                                bar = closed_bar(rows[0])
                                if bar.end==t and bar.close.is_finite() and bar.close>0:
                                    values[t] = bar.close
                        prices = {**prices,symbol:values}
                    prices = {s:p for s,p in prices.items() if s in symbols or s==ctx.BTC}
            except (OSError,HTTPException,ValueError,ArithmeticError,LookupError,TypeError,sqlite3.Error):
                pass
            stop.wait(15)


def calendar():
    try:
        from urllib.parse import urlparse
        sources = {"NFP":"www.bls.gov","CPI":"www.bls.gov","PCE":"bea.gov",
                   "FOMC":"www.federalreserve.gov","NYSE_HOLIDAY":"ir.theice.com",
                   "NYSE_EARLY_CLOSE":"ir.theice.com"}
        rows = json.loads(Path(__file__).with_name("crt_calendar.json").read_text(encoding="utf8"))
        valid = []
        for row in rows:
            if not isinstance(row,list) or len(row)!=4 or not all(isinstance(s,str) for s in row):
                continue
            kind,utc,known,source = row
            url = urlparse(source)
            if (kind in sources and url.scheme=="https" and url.hostname==sources[kind]
                    and utc.endswith("Z") and known.endswith("Z")):
                ctx.calendar_utc(utc)
                ctx.calendar_utc(known)
                valid.append(row)
        return valid
    except (OSError,ValueError,TypeError):
        return []


def snapshot(bars,now,decision,config,book,quotes,members,symbol):
    setup = decision.setup
    flow = {"flow":order_flow.snapshot(bars,now,decision)} if config["flow_mode"]=="SHADOW" else {}
    bars = [b for b in bars if b.end<=now]
    if not bars or bars[-1].end!=now//STEP*STEP or any(b.end-a.end!=STEP for a,b in zip(bars,bars[1:])):
        return flow
    period = config["atr_period"]
    windows = {name:config[name+"_window"] for name in ctx.WINDOWS}
    sources = {
        "session":lambda:ctx.sessions(bars,now,setup,windows,period),
        "reaction":lambda:ctx.reaction(bars,setup,decision.levels,period),
        "strength":lambda:ctx.strength(quotes,members,symbol,now,setup.side),
        "news":lambda:ctx.risk_context(bars,book,now,period,calendar()),
    }
    data = dict(members=sorted(members),windows=windows,period=period)
    for name,measure in sources.items():
        if config[name+"_mode"]=="SHADOW":
            try:
                data[name] = measure()
            except (ArithmeticError,ValueError,LookupError,TypeError,OSError,OverflowError):
                data[name] = None
    return data | flow


def note(data):
    lines = ["CRT VALID · 4H CONFIRMED · 15m VALID · SHADOW"]
    if "session" in data:
        s = data["session"] or {}
        active = ", ".join(s.get("active",{})).replace("_"," ").title()
        swept = [e["source"].title()+" "+e["bound"].upper()+" SWEPT"
                 for e in s.get("events",[]) if e["confluence"]]
        lines.append(f"Session {active or 'UNKNOWN'} · "+(", ".join(dict.fromkeys(swept)) or
                     ("no confluence" if len(s.get("ranges",{}))==3 else "UNKNOWN")))
    if "reaction" in data:
        r = data["reaction"] or {}
        def flag(v):
            return "UNKNOWN" if v is None else "YES" if v else "NO"
        lines.append(f"30m engulf {flag(r.get('engulf_30m'))} · 1H reclaim {flag(r.get('reclaim_1h'))}")
    if "strength" in data:
        rs = data["strength"] or {}
        lines.append("RS vs BTC · "+" / ".join(f"{k}D "+(f"{rs[k]['pp']:+.2f} pp" if k in rs else "UNKNOWN")
                                               for k in ("7","30")))
    if "flow" in data:
        flow = data["flow"]
        line = f"Order Flow SHADOW · {flow['status']}"
        if "score" in flow:
            line += " · Δ sweep / 4H / 15m " + " / ".join(
                f"{float(flow[p]['normalized']):+.0%}" for p in ("sweep","reclaim","retest"))
            flags = [name for name in ("divergence","absorption")
                     if any(flow[p][name] for p in ("sweep","reclaim","retest"))]
            if flags:
                line += " · " + ", ".join(flags)
        lines.append(line)
    if "news" in data:
        risk = data["news"] or {}
        lines.append("Calendar "+(", ".join(e["kind"] for e in risk.get("events") or []) or "UNKNOWN"))
        if risk.get("warnings"):
            lines.append("⚠ "+", ".join(risk["warnings"]))
    return "\n"+escape("\n".join(lines)) if data else "\nCRT context UNKNOWN"


def observe(db,key,symbol,now,bars,book,decision,venue=False,*,replay=None):
    config = store.validate({} if venue else store._stored(db))
    if all(config[k]=="OFF" for k in store.CONTEXT_MODES):
        return ""
    try:
        members = [s for s, in db.execute("SELECT symbol FROM watchlist")]
        data = replay if replay is not None else snapshot(bars,now,decision,config,book,prices,members,symbol)
        db.execute("INSERT OR IGNORE INTO crt_audit VALUES (?,?,?,?)",
                   (key,decision.setup.retest,now,json.dumps(data,default=str)))
        return note(data)
    except (sqlite3.Error,ArithmeticError,ValueError,LookupError,TypeError,OSError):
        return "\nCRT context UNKNOWN"
