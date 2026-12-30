from datetime import datetime, timedelta, timezone
from decimal import Decimal as D, ROUND_FLOOR, ROUND_CEILING
from typing import NamedTuple

import config as cfg
from risk import executable_entry, net_rr

WITA = timezone(timedelta(hours=8))
STEP, DAY = 900, 86400
WEEK = DAY * 7
SL_WORKING_TYPE = "CONTRACT_PRICE"


class Bar(NamedTuple):
    end: int  # exclusive UTC, seconds
    high: D
    low: D
    close: D
    open: D | None = None
    volume: D | None = None
    taker_buy: D | None = None


class Quote(NamedTuple):
    bid: D
    ask: D
    time: int


class Levels(NamedTuple):
    low: D
    high: D
    mid: D
    previous_low: D
    previous_high: D


class Setup(NamedTuple):
    side: int
    confirmed: int
    extreme: D
    edge: D
    quote: D
    stop: D | None = None
    expires: int | None = None
    retest: int | None = None
    entry_min: D | None = None
    entry_max: D | None = None


class Decision(NamedTuple):
    code: str
    levels: Levels | None = None
    message: str = ""
    setup: Setup | None = None
    stop_evidence: dict | None = None


def pre_entry_stop(setup, now, quote, contract_bars, max_age=3):
    """Contract trades invalidate; an executable side outside SL only holds entry."""
    evidence = None
    for source, bar in contract_bars:
        if bar.end-STEP < setup.retest or bar.end-STEP > now:
            continue
        if not 0 < bar.low <= bar.high:
            continue
        trigger = bar.low if setup.side == 1 else bar.high
        if source != "CONTRACT_AGG_TRADE" or evidence is None or evidence["candle_end"] != bar.end:
            evidence = dict(candle_source=source,candle_start=bar.end-STEP,candle_end=bar.end,
                            high=bar.high,low=bar.low,contract_snapshot=bar.close)
        if setup.side*(trigger-setup.stop) <= 0:
            return "PRE_ENTRY_SL",dict(evidence,source=source,trigger=trigger)
    if (quote and 0 <= now-quote.time <= max_age and quote.time >= setup.retest
            and 0 < quote.bid <= quote.ask):
        exit_quote = quote.bid if setup.side == 1 else quote.ask
        if setup.side*(exit_quote-setup.stop) <= 0:
            return "PRE_ENTRY_SPREAD_HOLD",dict(evidence or {},source="BOOK_BID" if setup.side==1 else "BOOK_ASK",
                                                trigger=exit_quote)
    return None,None


def monday(now):
    return (now + 3 * DAY) // WEEK * WEEK - 3 * DAY


def aggregate(bars):
    return Bar(bars[-1].end, max(b.high for b in bars),
               min(b.low for b in bars), bars[-1].close)


def latest_reclaim(bars, levels):
    # Track each excursion from its first breach until a full 4H close inside.
    pending = {}
    latest = None
    reason = "NO_SWEEP"
    for b in bars:
        for side, price, edge in ((1, b.low, levels.low), (-1, b.high, levels.high)):
            if side * (price - edge) < 0:
                start, extreme = pending.get(side, (b.end, price))
                pending[side] = start, min(extreme, price, key=lambda p: side * p)
                reason = "WAIT_RECLAIM"
        if b.end % 14400 or not levels.low < b.close < levels.high or not pending:
            continue
        valid = [(side, extreme, b.end) for side, (start, extreme) in pending.items()
                 if b.end - start <= cfg.RECLAIM_SECONDS]
        latest = valid[0] if len(valid) == 1 else None
        reason = "AMBIGUOUS" if valid else "RECLAIM_LATE"
        pending.clear()
    return latest, reason


def rejected(bars, level, side):
    blocked = False
    for i in range(0, len(bars) - 15, 16):
        b = aggregate(bars[i:i + 16])
        if side * (b.close - level) > 0:
            blocked = False
        elif b.low <= level <= b.high and side * (b.close - level) < 0:
            blocked = True
    return blocked


def evaluate(symbol, now, candles, quote, tick, *, live=None, rules=None, venue_fee=None, db=None,
             daily=False, contract_bars=None):
    local = datetime.fromtimestamp(now, WITA)
    week = monday(now)
    bars = [b for b in candles if b.end <= now]
    if [b.end for b in bars] != list(range(week - WEEK + STEP, now + 1, STEP)):
        return Decision("DATA_GAP")
    if any(not 0 < b.low <= b.close <= b.high for b in bars) or tick <= 0:
        return Decision("BAD_DATA")
    if local.weekday() == 0 and not daily:
        return Decision("MONDAY_WITA")
    if now < week + DAY and not daily:
        return Decision("RANGE_UNLOCKED")
    day = now//DAY*DAY
    start = (day-(week-WEEK))//STEP if daily else 768
    previous, mon = aggregate(bars[:672]), aggregate(bars[start-96:start])
    levels = Levels(mon.low, mon.high, (mon.high + mon.low) / 2, previous.low, previous.high)

    context = None

    def skip(code):
        return Decision(code, levels, setup=context)

    if (quote and not 0 < quote.bid <= quote.ask) or mon.high <= mon.low:
        return skip("BAD_DATA")
    setup, reason = latest_reclaim(bars[start:], levels)
    if not setup:
        return skip(reason)
    side, extreme, confirmed = setup
    long = side == 1
    edge, target = (mon.low, mon.high) if long else (mon.high, mon.low)
    price = (quote.ask if long else quote.bid) if quote else edge
    context = Setup(side, confirmed, extreme, edge, price)
    width = edge * D(cfg.BAND)
    after = [b for b in bars if b.end > confirmed]
    reclaim_close = bars[len(bars) - len(after) - 1].close
    if side * (reclaim_close - levels.mid) >= 0 or any(
            b.high >= levels.mid if long else b.low <= levels.mid for b in after):
        return skip("TP1_TOUCHED")
    retest = next((b for b in after if b.low <= edge + width and b.high >= edge - width
                   and mon.low < b.close < mon.high), None)
    if (retest.end if retest else now) - confirmed > cfg.RETEST_SECONDS:
        return skip("RETEST_LATE")
    if not retest:
        return skip("WAIT_RETEST")
    if live and (live.high >= levels.mid if long else live.low <= levels.mid):
        return skip("TP1_TOUCHED")
    if any(side * (b.close - edge) < 0 for b in after if b.end > retest.end):
        return skip("LOST_BOUNDARY")
    if now - retest.end > cfg.ENTRY_SECONDS:
        return skip("RETEST_EXPIRED")
    rounding = ROUND_FLOOR if long else ROUND_CEILING
    inner = ((edge + side * width) / tick).to_integral_value(rounding=rounding) * tick
    lo, hi = sorted((inner, edge))
    wick = [b for b in after if b.end <= retest.end]
    extreme = min(extreme, min(b.low for b in wick)) if long else max(extreme, max(b.high for b in wick))
    context = context._replace(extreme=extreme)
    stop = (extreme / tick).to_integral_value(rounding=rounding) * tick - side * tick
    context = context._replace(stop=stop, expires=retest.end + cfg.ENTRY_SECONDS,
                               retest=retest.end, entry_min=lo, entry_max=hi)
    if contract_bars is None:
        contract_bars = [("CONTRACT_KLINE_CLOSED",b) for b in after if b.end > retest.end]
        if live:
            contract_bars.append(("CONTRACT_KLINE_LIVE",live))
    code,evidence = pre_entry_stop(context,now,quote,contract_bars,3 if rules else cfg.QUOTE_MAX_SECONDS)
    if code:
        return skip(code)._replace(stop_evidence=evidence)
    entry = min(hi, max(lo, price))
    risk, reward = side * (entry - stop), side * (target - entry)
    best = lo if long else hi
    if (side * (target - best) < cfg.MIN_R * side * (best - stop)
            or side * (levels.mid - inner) <= 0):
        return skip("LOW_RR")
    if quote is None:
        return skip("WAIT_EXECUTABLE")
    reference = min(hi, max(lo, price))
    for level in (previous.low, previous.high):
        if side * (level - reference) > 0 and side * (levels.mid - level) > 0:
            if rejected(bars[672:], level, side):
                return skip("WEEKLY_REJECTION")
    bankroll = None
    if db is not None and rules and venue_fee is None:
        from paper import equity
        bankroll = equity(db,now)
    checked = executable_entry(quote,now,context,target,tick,rules=rules,
                               model="limit_ioc" if venue_fee is not None else None,venue_fee=venue_fee,
                               db=db, settings_now=now,tp1=levels.mid,equity=bankroll)
    if checked.reason != "OK":
        legacy = {"PRICE_OUTSIDE_ZONE":"WAIT_ENTRY_BAND","LOW_RR":"LOW_RR_QUOTE"}
        return skip(checked.reason if rules else legacy.get(checked.reason,checked.reason))
    direction = "LONG" if long else "SHORT"
    expiry = datetime.fromtimestamp(retest.end + cfg.ENTRY_SECONDS, WITA)
    execution_line = (f"Estimasi fill: {checked.price:f} USDT\n" if rules else "")
    net = (net_rr(price,stop,target,side,db=db,now=now) if venue_fee is None else
           (reward - venue_fee*(price+target))/(risk+venue_fee*(price+stop)))
    message = (
        f"[{symbol}] {direction} | {'Daily' if daily else 'Monday'} CRT\n"
        f"{local:%d/%m/%Y %H:%M:%S} WITA\n\n"
        f"PRICE TO ENTER: {price:f} USDT ({'ask' if long else 'bid'})\n"
        f"{execution_line}"
        f"Zona valid: {lo:f} - {hi:f} USDT\n"
        f"SL: {stop:f} USDT\n"
        f"TP1: {levels.mid:f} USDT ({side*(levels.mid/price-1):+.2%})\n"
        f"TP2: {target:f} USDT ({side*(target/price-1):+.2%})\n"
        f"R:R aktual TP2: {reward / risk:.2f}R bruto · {net:.2f}R net estimasi\n"
        f"Valid sampai: {expiry:%d/%m %H:%M} WITA\n\n"
        f"Sweep {extreme:f} | Reclaim 4H di {edge:f}\n"
        f"Retest 15m: {datetime.fromtimestamp(retest.end, WITA):%d/%m %H:%M} WITA\n\n"
        f"Batal sebelum entry jika:\n"
        f"- Kontrak menyentuh TP1 atau SL. Quote keluar zona menahan fill.\n"
        f"- Close 15m {'di bawah' if long else 'di atas'} {edge:f}\n"
        f"- Lewat {expiry:%d/%m %H:%M} WITA\n\n"
        f"Quote acuan, fill tidak dijamin. Jangan kejar harga di luar zona.\n"
        f"{'Paper ' if venue_fee is None else ''}{symbol}:{week} · Menunggu quote berikutnya\n"
        f"https://www.binance.com/en/futures/{symbol}"
    )
    return Decision(direction, levels, message, context)


def cycle_id(symbol, now, decision, policy="baseline"):
    week = monday(now)
    if policy == "baseline":
        return f"{symbol}:{week}"
    cycle = now//DAY*DAY if policy == "daily" else week
    return f"{symbol}:{policy}:{cycle}:{decision.setup.confirmed}"
