"""Offline context only. Never imported by live evaluation."""

from strategy import DAY, STEP, aggregate


def sessions(end):
    hour = ((end - 1) % DAY) // 3600
    return "+".join(name for name, start, stop in
                    (("Asia", 0, 9), ("London", 7, 16), ("NY", 13, 22))
                    if start <= hour < stop) or "off"


def sweep(previous, day):
    if previous.low < day.close < previous.high:
        low, high = day.low < previous.low, day.high > previous.high
        if low and high:
            return "BOTH"
        if low or high:
            return "LONG" if low else "SHORT"
    return "NONE"


def daily(bars):
    count = DAY // STEP
    for i in range(count, len(bars) + 1, count):
        group = bars[i-count:i]
        if group[-1].end % DAY or any(b.end != group[0].end + j*STEP for j, b in enumerate(group)):
            raise ValueError("Replay memerlukan hari UTC lengkap dan berurutan")
        yield aggregate(group)


def context(bars):
    days = list(daily(bars))
    if len(days) < 2:
        return "Riwayat harian belum cukup"
    last = days[-1]
    name, level = min((("Low", last.low), ("High", last.high)),
                      key=lambda pair: abs(pair[1] - bars[-1].close))
    return (f"Daily sweep {sweep(days[-2], last)} | Level D-1 terdekat {name} {level:f} "
            f"| Sesi {sessions(bars[-1].end)}")


def walk_forward(bars):
    days = list(daily(bars))
    hits = total = 0
    for prior, current, following in zip(days, days[1:], days[2:]):
        direction = sweep(prior, current)
        if direction in ("LONG", "SHORT"):
            total += 1
            hits += (following.close > current.close if direction == "LONG"
                     else following.close < current.close)
    return f"Uji arah daily sweep D+1: {hits}/{total}" if total else "Uji D+1: belum ada sampel"
