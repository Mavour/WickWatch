"""Shared closed-candle rules and whole-position sizing for SHADOW and replay."""

from dataclasses import dataclass
from decimal import Decimal as D

from risk import MARGIN_FRACTION, adjusted, quantize_step

MONDAY = "MONDAY_CRT"
VERSION = "donchian-1"
FEE = D(".0005")
BASE = D(".0002")
STRESS = D(".0005")
ENTRY_WINDOW = 60
CAPITAL = D(15)
SYMBOLS = ("BTCUSDT", "SOLUSDT", "HYPEUSDT", "METUSDT")


@dataclass(frozen=True)
class Strategy:
    badge: str
    interval: str
    seconds: int
    timeout: int | None = None


STRATEGIES = {
    "DONCHIAN_1H_2R": Strategy("DONCHIAN 1H", "1h", 3600, 72 * 3600),
    "DONCHIAN_4H_TRAIL": Strategy("DONCHIAN 4H", "4h", 14400),
}


def channel(bar, prior):
    if bar.close > max(b.high for b in prior):
        return 1
    if bar.close < min(b.low for b in prior):
        return -1
    return 0


def setup(spec, bars, atr):
    current = channel(bars[-1], bars[-21:-1])
    if spec.timeout and current == channel(bars[-2], bars[-22:-2]):
        return 0
    return current if atr > 0 else 0


def trailing(bars, side):
    return channel(bars[-1], bars[-11:-1]) == -side


def execution_price(price, direction, slip, tick):
    return quantize_step(adjusted(price, direction, slip), tick, up=direction == 1)


@dataclass(frozen=True)
class Position:
    side: int
    entry: D
    stop: D
    target: D | None
    qty: D
    leverage: int
    margin: D
    risk: D


def size(spec, side, reference, atr, rules, equity, slip, depth=D("Infinity")):
    entry = execution_price(reference, side, slip, rules.tick)
    stop = quantize_step(entry - side * D("1.5") * atr, rules.tick, up=side < 0)
    if not 0 < stop or stop == entry or equity <= 0:
        return None
    target = entry + 2 * (entry - stop) if spec.timeout else None
    if target is not None and target <= 0:
        return None
    stressed = execution_price(stop, -side, max(slip, STRESS), rules.tick)
    if stressed <= 0:
        return None
    loss = side * (entry-stressed) + FEE * (entry+stressed)
    margin_cap = equity * MARGIN_FRACTION
    cap = min(equity * D(".01") / loss, rules.maximum, depth)
    qty = quantize_step(min(cap, margin_cap * 50 / entry), rules.step)
    if qty < rules.minimum or qty * min(entry, stop, target or entry) < rules.notional:
        return None
    notional = qty * entry
    leverage = next(lev for lev in range(20, 51) if notional <= margin_cap * lev)
    return Position(side, entry, stop, target, qty, leverage, notional/leverage, qty*loss)


def touched(position, bar):
    p = position
    if (p.side == 1 and bar.low <= p.stop) or (p.side == -1 and bar.high >= p.stop):
        return "SL", (min if p.side == 1 else max)(p.stop, bar.open)
    if p.target is not None and ((p.side == 1 and bar.high >= p.target)
                                 or (p.side == -1 and bar.low <= p.target)):
        return "TP", p.target
    return None
