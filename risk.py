"""Paper model inputs, in decimal fractions."""

import os
from decimal import Decimal as D
from decimal import ROUND_FLOOR, ROUND_CEILING


def setting(name, default):
    value = D(os.getenv("PAPER_" + name, default))
    if not value.is_finite():
        raise ValueError(f"Invalid PAPER_{name}")
    return value


def settings():
    capital, risk = setting("CAPITAL", "100"), setting("RISK", ".01")
    maker, taker = setting("MAKER", ".0002"), setting("TAKER", ".0005")
    slip, funding = setting("SLIPPAGE", ".0002"), setting("FUNDING_8H", "0")
    if capital <= 0 or not 0 < risk <= 1 or not all(0 <= x < 1 for x in (maker, taker, slip)):
        raise ValueError("Invalid paper risk or cost settings")
    return capital, risk, maker, taker, slip, funding


def adjusted(quote, side, slip):
    return quote * (1 + side * slip)


def limits():
    values = (setting("TOTAL_RISK", ".03"), setting("DAILY_LOSS", ".03"),
              setting("DEPTH_FRACTION", ".25"), setting("LATENCY_SECONDS", "1"))
    if not all(0 < x <= 1 for x in values[:3]) or values[3] < 0:
        raise ValueError("Invalid paper execution limits")
    return values


def quantize_step(value, step, up=False):
    return (value/step).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)*step


def net_rr(entry, stop, target, side):
    _, _, _, fee, slip, _ = settings()
    fill = adjusted(entry, side, slip)
    def net(exit_quote):
        exit_price = adjusted(exit_quote, -side, slip)
        return side * (exit_price - fill) - fee * (exit_price + fill)
    return net(target) / -net(stop)
