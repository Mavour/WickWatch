"""Read-only context for a CRT decision. Timestamps are exclusive UTC closes."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from atr_guard import wilder
from strategy import DAY, STEP, aggregate, monday


WINDOWS = {"asia":"Asia/Tokyo,09:00,17:00", "london":"Europe/London,08:00,16:30",
           "new_york":"America/New_York,09:30,16:00"}


def window(spec, now):
    name, start, end = spec.split(",")
    zone = ZoneInfo(name)
    day = datetime.fromtimestamp(now,zone).date()
    a,b = [datetime.strptime(t,"%H:%M").time() for t in (start,end)]
    if a == b or a.minute%15 or b.minute%15:
        raise ValueError("Use distinct 15m boundaries")
    for offset in range(3):
        date = day-timedelta(days=offset)
        left = datetime.combine(date,a,zone)
        right = datetime.combine(date+timedelta(days=b<a),b,zone)
        if left.timestamp() <= now:
            yield int(left.timestamp()),int(right.timestamp())


def sessions(bars, now, setup, specs, period):
    ranges,active,events = {},{},[]
    for name,spec in specs.items():
        for start,end in window(spec,now):
            if end > now:
                active[name] = start
                continue
            part = [b for b in bars if start < b.end <= end]
            if [b.end for b in part] == list(range(start+STEP,end+1,STEP)):
                bar = aggregate(part)
                ranges[name] = dict(start=start,end=end,high=bar.high,low=bar.low)
            break
    for name,r in ranges.items():
        for side,bound in ((1,"low"),(-1,"high")):
            edge = r[bound]
            breach = depth = None
            for i,b in enumerate(bars):
                if b.end <= r["end"]:
                    continue
                distance = side*(edge-getattr(b,bound))
                if distance > 0:
                    if breach is None:
                        breach = b.end
                        atr = wilder(bars[:i],period)
                        depth = distance
                    depth = max(depth,distance)
                if breach is None:
                    continue
                confirmed = side*(b.close-edge)>0
                if confirmed or i == len(bars)-1:
                    offsets = {}
                    for other,spec in specs.items():
                        start,end = next(window(spec,breach-1))
                        if breach <= end:
                            offsets[other] = (breach-start)//60
                    events.append(dict(source=name,bound=bound,side=side,sweep=breach,
                        minutes_from_open=offsets,depth_atr=depth/atr[-1] if atr and atr[-1] else None,
                        reclaim=b.end if confirmed else None,
                        confluence=confirmed and side==setup.side and
                        setup.confirmed-14400 < breach <= b.end <= setup.retest))
                    breach = None
    return dict(active=active,ranges=ranges,events=events)


def candle(part):
    volumes = [b.volume for b in part]
    return aggregate(part)._replace(open=part[0].open,
            volume=sum(volumes) if None not in volumes else None)


def relative_volume(bars):
    history = [b.volume for b in bars[-21:-1]]
    current = bars[-1].volume
    if len(history)==20 and None not in history and sum(history) and current is not None:
        return current*20/sum(history)


def reaction(bars, setup, levels, period):
    side,edge = setup.side,setup.edge
    series = {n:[candle(bars[i-n:i]) for i in range(n,len(bars)+1)
                 if bars[i-1].end%(n*STEP)==0] for n in (2,4,16)}
    four = [b for b in series[16] if b.end<=setup.confirmed]
    c = four[-1]
    atr = wilder(four[:-1],period)
    body = abs(c.close-c.open) if c.open is not None else None
    wick = (min(c.open,c.close)-c.low if side==1 else c.high-max(c.open,c.close)) if body else None
    start = setup.confirmed-14400
    engulf, reclaim = [],[]
    for a,b in zip(series[2],series[2][1:]):
        if b.end <= start or a.open is None or b.open is None:
            continue
        engulf.append(side*(a.close-a.open)<0<side*(b.close-b.open) and
                      side*(b.open-a.close)<=0 and side*(b.close-a.open)>=0)
    breached = False
    for b in series[4]:
        if b.end <= start:
            continue
        breached |= (b.low<edge if side==1 else b.high>edge)
        if breached and levels.low<b.close<levels.high:
            reclaim.append(b.end)
            breached = False
    breaks = []
    for direction,level in ((1,levels.high),(-1,levels.low)):
        outside = False
        for b in bars:
            if b.end <= monday(setup.confirmed)+DAY:
                continue
            beyond = direction*(b.close-level)>0
            if outside and "touch" not in pending and b.low<=level<=b.high:
                pending.update(touch=b.end,held=beyond)
            if beyond and not outside:
                pending = dict(side=direction,at=b.end)
                breaks.append(pending)
            outside = beyond
    return dict(engulf_30m=any(engulf) if engulf else None,reclaim_1h=reclaim,
                wick_body=wick/body if body else None,reclaim_depth=side*(c.close-edge),
                displacement_atr=side*(c.close-c.open)/atr[-1] if atr and atr[-1] and body is not None else None,
                close_location=(c.close-c.low)/(c.high-c.low) if c.high>c.low else None,
                relative_volume=relative_volume(four),breakouts=breaks)
