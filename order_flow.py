"""Order flow from closed Binance USD-M klines, in base asset units."""
from decimal import Decimal as D
from statistics import median

from strategy import DAY, STEP, monday

THRESHOLD = D(".10")
STATES = ("SUPPORT","CONFLICT","NEUTRAL","UNAVAILABLE")


def delta(bar):
    v, buy = bar.volume, bar.taker_buy
    if v is None or buy is None or not v.is_finite() or not buy.is_finite() or not 0 <= buy <= v:
        raise ValueError("Invalid taker volume")
    return 2*buy-v


def phase(bars, side):
    net = sum(map(delta,bars))
    total = sum(b.volume for b in bars)
    if not total:
        raise ValueError("No trades")
    buy = sum(b.taker_buy for b in bars)
    low, high = min(b.low for b in bars),max(b.high for b in bars)
    cvd, previous, divergence = 0,None,False
    for b in bars:
        cvd += delta(b)
        extreme = b.low if side==1 else b.high
        if previous is None or side*extreme<side*previous[0]:
            divergence |= previous is not None and side*(cvd-previous[1])>0
            previous = extreme,cvd
    absorption = side*net<0 and side*(2*bars[-1].close-low-high)>0
    return dict(buy=buy,sell=total-buy,delta=net,normalized=net/total,cvd=cvd,
                divergence=divergence,absorption=absorption)


def snapshot(bars,now,decision,threshold=THRESHOLD):
    s,levels = decision.setup,decision.levels
    try:
        bars = [b for b in bars if b.end<=now]
        if not bars or bars[-1].end!=now//STEP*STEP or any(b.end-a.end!=STEP for a,b in zip(bars,bars[1:])):
            raise ValueError("Stale or noncontiguous klines")
        after_monday = monday(s.confirmed)+DAY
        reclaim = [b for b in bars if s.confirmed-14400<b.end<=s.confirmed]
        retest = [b for b in bars if b.end==s.retest]
        if len(reclaim)!=16 or len(retest)!=1 or not s.confirmed<s.retest<=now:
            raise ValueError("Incomplete phases")
        since = max((b.end for b in bars if after_monday<b.end<s.confirmed and
                     b.end%14400==0 and levels.low<b.close<levels.high),default=after_monday)
        excursion = [b for b in bars if since<b.end<=s.confirmed]
        first = next(i for i,b in enumerate(excursion) if
                     s.side*((b.low if s.side==1 else b.high)-s.edge)<0)
        sweep = excursion[first:]
        sweep_end = max(b.end for b in sweep if
                        s.side*((b.low if s.side==1 else b.high)-s.edge)<0)
        data = {"sweep":phase([b for b in sweep if b.end<=sweep_end],s.side),
                "reclaim":phase(reclaim,s.side),"retest":phase(retest,s.side)}
        path = [b for b in bars if excursion[first].end<=b.end<=s.retest]
        running, at_extreme, extreme = D(0),D(0),None
        for b in path:
            running += delta(b)
            price = b.low if s.side==1 else b.high
            if b.end<=s.confirmed and (extreme is None or s.side*(price-extreme)<0):
                at_extreme,extreme = running,price
            if b.end==sweep_end:
                data["sweep"]["setup_cvd"] = running
            if b.end==s.confirmed:
                data["reclaim"]["setup_cvd"] = running
        data["retest"]["setup_cvd"] = running
        data["retest"]["divergence"] = s.side*(price-extreme)<0 and s.side*(running-at_extreme)>0
        score = s.side*(data["reclaim"]["normalized"]+data["retest"]["normalized"])/2
        # Divergence and absorption describe trades near an extreme and do not enter the score.
        return dict(status="SUPPORT" if score>=threshold else "CONFLICT" if score<=-threshold else "NEUTRAL",
                    source="BINANCE_KLINE",score=score,threshold=threshold,**data)
    except (ArithmeticError, AttributeError, StopIteration, TypeError, ValueError):
        return dict(status="UNAVAILABLE",source="BINANCE_KLINE")


def training_threshold(bars,left,right):
    """Robust scale from nonoverlapping 4H blocks and their next closed 15m."""
    start = next(i for i,b in enumerate(bars) if b.end>left)
    scores = []
    for i in range(start+16,len(bars)):
        if bars[i].end>right:
            break
        if bars[i-1].end%14400:
            continue
        block = bars[i-16:i]
        if not bars[i].volume or not all(b.volume is not None for b in block):
            continue
        try:
            scores.append(abs((sum(map(delta,block))/sum(b.volume for b in block)
                              +delta(bars[i])/bars[i].volume)/2))
        except (ArithmeticError,ValueError):
            continue
    if not scores:
        raise ValueError("No training volume")
    return max(D(".01"),median(scores))
