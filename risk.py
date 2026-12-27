"""Paper model inputs, in decimal fractions."""

import os
from decimal import Decimal as D
from decimal import ROUND_FLOOR, ROUND_CEILING
from typing import NamedTuple
import config


def setting(name, default):
    value = D(os.getenv("PAPER_" + name, default))
    if not value.is_finite():
        raise ValueError(f"Invalid PAPER_{name}")
    return value


def settings(db=None, now=None):
    if db is None:
        capital, risk = setting("CAPITAL", "100"), setting("RISK", ".01")
        maker, taker = setting("MAKER", ".0002"), setting("TAKER", ".0005")
        slip, funding = setting("SLIPPAGE", ".0002"), setting("FUNDING_8H", "0")
        if capital <= 0 or not 0 < risk <= 1 or not all(0 <= x < 1 for x in (maker, taker, slip)):
            raise ValueError("Invalid paper risk or cost settings")
        return capital, risk, maker, taker, slip, funding
    import settings_store
    return settings_store.paper_settings(db, now)


def adjusted(quote, side, slip):
    return quote * (1 + side * slip)


def limits(db=None, now=None):
    if db is None:
        values = (setting("TOTAL_RISK", ".03"), setting("DAILY_LOSS", ".03"),
                  setting("DEPTH_FRACTION", ".25"), setting("LATENCY_SECONDS", "1"))
        if not all(0 < x <= 1 for x in values[:3]) or values[3] < 0:
            raise ValueError("Invalid paper execution limits")
        return values
    import settings_store
    return settings_store.paper_limits(db, now)


def quantize_step(value, step, up=False):
    return (value/step).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)*step


def net_rr(entry, stop, target, side, *, db=None, now=None, fee=None, slip=None):
    if fee is None or slip is None:
        _, _, _, fee0, slip0, _ = settings(db, now)
        fee = fee0 if fee is None else fee
        slip = slip0 if slip is None else slip
    fill = adjusted(entry, side, slip)
    def net(exit_quote):
        exit_price = adjusted(exit_quote, -side, slip)
        return side * (exit_price - fill) - fee * (exit_price + fill)
    return net(target) / -net(stop)


class EntryCheck(NamedTuple):
    reason: str
    price: D | None = None
    quantity: D | None = None
    loss_per_unit: D | None = None


def executable_entry(quote, now, setup, target, tick, *, rules=None,
                     qty_limit=None, risk_budget=None, cash=None, model=None, venue_fee=None,
                     db=None, settings_now=None):
    """A single pricing and liquidity check for alert and fill."""
    if now > setup.expires:
        return EntryCheck("EXPIRED")
    if not quote or not 0 <= now-quote.time <= (3 if rules else config.QUOTE_MAX_SECONDS):
        return EntryCheck("STALE_QUOTE")
    if rules and quote.time <= setup.retest:
        return EntryCheck("QUOTE_BEFORE_RETEST")
    if not 0 < quote.bid <= quote.ask or quote.bid % tick or quote.ask % tick:
        return EntryCheck("BAD_DATA")
    side = setup.side
    reference = quote.ask if side == 1 else quote.bid
    if not setup.entry_min <= reference <= setup.entry_max:
        return EntryCheck("PRICE_OUTSIDE_ZONE")
    if 2*(quote.ask-quote.bid) > D(config.MAX_SPREAD)*(quote.ask+quote.bid):
        return EntryCheck("WIDE_SPREAD")
    if venue_fee is None:
        _, _, _, fee, slip, _ = settings(db, settings_now)
    else:
        fee, slip = venue_fee, D(0)
    if model is None:
        if venue_fee is not None:
            model = "limit_ioc"
        elif db is None:
            model = os.getenv("PAPER_ENTRY_MODEL","market")
        else:
            import settings_store
            model = settings_store.entry_model(db, settings_now)
    if model not in ("market","limit_ioc"):
        raise ValueError("PAPER_ENTRY_MODEL must be market or limit_ioc")
    entry = reference
    if rules and model == "market":
        entry = quantize_step(adjusted(reference,side,slip),tick,up=side==1)
    if not setup.entry_min <= entry <= setup.entry_max:
        return EntryCheck("SLIPPAGE_OUTSIDE_ZONE",entry)
    risk = side*(entry-setup.stop)
    reward = side*(target-entry)
    stop_fill = quantize_step(adjusted(setup.stop,-side,slip),tick,up=side==-1)
    loss = side*(entry-stop_fill)+fee*(entry+stop_fill)
    net_target = adjusted(target,-side,slip)
    if risk <= 0 or reward < config.MIN_R*risk or (
            rules and side*(net_target-entry)-fee*(net_target+entry) <= 0):
        return EntryCheck("LOW_RR",entry)
    if not rules:
        return EntryCheck("OK",entry,loss_per_unit=loss)
    depth_frac = limits(db, settings_now)[2] if venue_fee is None else D(1)
    depth = (quote.ask_qty if side == 1 else quote.bid_qty)*depth_frac
    if risk_budget is not None:
        qty_limit = min(risk_budget/loss,cash/(entry*(1+fee)))
    qty = quantize_step(min(depth,qty_limit) if qty_limit is not None else depth,rules.step)
    half = quantize_step(qty/2,rules.step)
    if half < rules.minimum or half*entry < rules.notional:
        return EntryCheck("LOW_DEPTH",entry,qty,loss)
    return EntryCheck("OK",entry,qty,loss)
