"""ATR shadow observations. Closed bars can describe volatility, never direction."""

from decimal import Decimal as D
from statistics import median
import json

from strategy import STEP, aggregate
import settings_store


SCHEMA = """
CREATE TABLE IF NOT EXISTS atr_audit(
 signal_id TEXT NOT NULL,retest INTEGER NOT NULL,policy TEXT NOT NULL,
 stamp INTEGER NOT NULL,snapshot TEXT NOT NULL,filtered INTEGER NOT NULL,
 PRIMARY KEY(signal_id,retest,policy));
"""


def wilder(bars, period):
    changes = [max(b.high-b.low,abs(b.high-a.close),abs(b.low-a.close))
               for a,b in zip(bars,bars[1:])]
    if len(changes) < period:
        return []
    values = [sum(changes[:period])/period]
    for change in changes[period:]:
        values.append((values[-1]*(period-1)+change)/period)
    return values


def snapshot(bars, now, setup, period, timeframe, threshold):
    bars = [bar for bar in bars if bar.end <= now]
    latest = now//STEP*STEP
    result = {"entry":str(setup.quote),"stop_distance":str(abs(setup.quote-setup.stop)),
              "reason":"INSUFFICIENT_HISTORY","timeframe":timeframe,"threshold":str(threshold)}
    if not bars or bars[-1].end != latest:
        return result | {"reason":"STALE_ATR_DATA"}
    if any(b.end-a.end != STEP for a,b in zip(bars,bars[1:])):
        return result | {"reason":"ATR_DATA_GAP"}
    size = 16
    first = (-((bars[0].end-STEP)//STEP))%size
    candles = { "15m":bars, "4h":[aggregate(bars[i:i+size])
                for i in range(first,len(bars)-size+1,size)] }
    for name, series in candles.items():
        # At least three periods past the first close to reduce seed effects.
        if len(series) < 3*period+1:
            continue
        values = wilder(series,period)
        current = values[-1]
        if current <= 0:
            continue
        closes = [b.close for b in series[-len(values):]]
        recent = [v/c for v,c in zip(values[:-1],closes[:-1]) if v>0 and c>0][-50:]
        percent = current/setup.quote
        # Relative volatility compares ATR/close on both sides of this ratio.
        relative = (current/closes[-1])/median(recent) if recent else None
        result[name] = {"atr":str(current),"atr_percent":str(100*percent),
                        "sl_atr":str(abs(setup.quote-setup.stop)/current),
                        "relative":str(relative) if relative is not None else None}
    selected = result.get(timeframe)
    if selected:
        result["reason"] = "SL_NARROW" if D(selected["sl_atr"]) < threshold else "OK"
    return result


def observe(db, key, now, bars, setup, *, paper):
    stored = settings_store._stored(db) if paper else None
    config = settings_store.validate(stored) if stored else settings_store.validate({})
    mode = config["atr_mode"]
    if mode == "OFF":
        return False,""
    if not paper:
        mode = "SHADOW"
    timeframe,period,threshold = (config["atr_timeframe"], config["atr_period"], D(config["atr_threshold"]))
    policy = f"{mode}:{timeframe}:{period}:{threshold}"
    row = db.execute("SELECT snapshot,filtered FROM atr_audit WHERE signal_id=? AND retest=? AND policy=?",
                     (key,setup.retest,policy)).fetchone()
    if row:
        info, filtered = json.loads(row[0]), bool(row[1])
    else:
        info = snapshot(bars,now,setup,period,timeframe,threshold)
        filtered = mode=="PAPER_FILTER" and info["reason"]!="OK"
        db.execute("INSERT INTO atr_audit VALUES (?,?,?,?,?,?)",
                   (key,setup.retest,policy,now,json.dumps(info),int(filtered)))
    selected = info.get(timeframe)
    if not selected:
        return filtered,f"ATR {mode} · {info['reason']}"
    relative = D(selected["relative"]) if selected["relative"] else None
    level = ("HIGH" if relative >= D("1.5") else "LOW" if relative < D(".75") else "NORMAL") if relative is not None else "—"
    note = f"SL distance {D(selected['sl_atr']):.2f} ATR ({timeframe}) · Volatility {level}"
    if info["reason"]=="SL_NARROW":
        note += " · ATR warning: SL sempit"
    return filtered,note
