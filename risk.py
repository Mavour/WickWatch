"""Paper model inputs, in decimal fractions."""

import os
from decimal import Decimal as D
from decimal import ROUND_FLOOR, ROUND_CEILING
from typing import NamedTuple
import config

MARGIN_FRACTION = D(".0267")
STOP_STRESS = D(".001")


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
    leverage: int | None = None
    margin: D | None = None
    notional: D | None = None
    liq_price: D | None = None
    liq_source: str | None = None
    margin_mode: str | None = None


def _paper_runtime(db, now):
    import settings_store
    if db is None:
        # legacy/env view only; no dynamic cross margin enforcement
        s = settings_store.runtime_config(None, now)
        s['_dynamic_margin'] = False
        return s
    s = settings_store._stored(db)
    if s is None:
        # legacy compatibility for old tests/dbs without settings row
        s = settings_store.runtime_config(None, now)
        cap,risk,maker,taker,slip,funding = settings_store.legacy_settings()
        total,daily,depth,latency = settings_store.legacy_limits()
        s.update({
            'capital': format(cap.normalize(),'f'),
            'risk_fraction': format(risk.normalize(),'f'),
            'maker_fee': format(maker.normalize(),'f'),
            'taker_fee': format(taker.normalize(),'f'),
            'slippage': format(slip.normalize(),'f'),
            'funding_8h': format(funding.normalize(),'f'),
            'total_risk': format(total.normalize(),'f'),
            'daily_loss': format(daily.normalize(),'f'),
            'depth_fraction': format(depth.normalize(),'f'),
            'latency_seconds': format(latency.normalize(),'f'),
            'max_margin_per_trade': format(cap.normalize(),'f'),
            'min_leverage': 1,
            'max_leverage': 1,
            'margin_mode': 'CROSS',
            'max_positions': 1,
            'liquidation_buffer': '0',
            'maintenance_margin_rate': '0',
            'maintenance_amount': '0',
            'entry_model': settings_store.entry_model(None, now),
            '_dynamic_margin': False,
        })
        return s
    s = settings_store.validate(s)
    s['_dynamic_margin'] = True
    return s


def _estimated_liq_price(entry, side, qty, margin, mmr, maint_amount):
    # Conservative stress estimate using this position's allocated margin only.
    # It gives no credit for unused CROSS collateral or other positions' P&L.
    denom = qty*(D(side) - D(mmr))
    if denom == 0:
        return None
    return max(D(0),(D(side)*qty*entry-margin-maint_amount)/denom)


def _buffer_ok(entry, stop, side, liq, buffer_frac):
    if liq is None:
        return False
    if side == 1:
        # liquidation should be below stop by buffer
        if stop <= 0:
            return False
        return liq <= stop * (D(1) - D(buffer_frac))
    # short liquidation should be above stop by buffer
    return liq >= stop * (D(1) + D(buffer_frac))


def executable_entry(quote, now, setup, target, tick, *, rules=None,
                     qty_limit=None, risk_budget=None, cash=None, model=None, venue_fee=None,
                     db=None, settings_now=None, equity=None, venue_risk=None, tp1=None):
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
    cfg = _paper_runtime(db, settings_now) if venue_fee is None else venue_risk or {}
    if venue_fee is None:
        _, _, _, fee, slip, funding = settings(db, settings_now)
    else:
        fee, slip, funding = venue_fee, D(0), D(cfg.get("funding_8h",0))
    if model is None:
        model = ("limit_ioc" if venue_fee is not None else
                 cfg.get("entry_model", os.getenv("PAPER_ENTRY_MODEL","market")))
    if model not in ("market","limit_ioc"):
        raise ValueError("PAPER_ENTRY_MODEL must be market or limit_ioc")
    entry = reference
    if rules and model == "market":
        entry = quantize_step(adjusted(reference,side,slip),tick,up=side==1)
    if not setup.entry_min <= entry <= setup.entry_max:
        return EntryCheck("SLIPPAGE_OUTSIDE_ZONE",entry)
    risk = side*(entry-setup.stop)
    reward = side*(target-entry)
    dynamic = bool(cfg.get('_dynamic_margin'))
    stop_fill = quantize_step(adjusted(setup.stop,-side,max(slip,STOP_STRESS) if dynamic else slip),
                              tick,up=side==-1)
    carry = entry*max(D(0),side*funding)*3 if dynamic else D(0)
    loss = side*(entry-stop_fill)+fee*(entry+stop_fill)+carry
    net_target = adjusted(target,-side,slip)
    if risk <= 0 or reward < config.MIN_R*risk or (
            rules and side*(net_target-entry)-fee*(net_target+entry) <= 0):
        return EntryCheck("LOW_RR",entry)
    if not rules:
        return EntryCheck("OK",entry,loss_per_unit=loss)
    depth_frac = D(str(cfg["depth_fraction"])) if venue_fee is None else D(1)
    depth = (quote.ask_qty if side == 1 else quote.bid_qty)*depth_frac
    max_margin = D(str(cfg.get('max_margin_per_trade', '999999')))
    if dynamic and equity is not None:
        max_margin = max(D(0),equity)*MARGIN_FRACTION
    min_lev = int(cfg.get('min_leverage', 1))
    max_lev = int(cfg.get('max_leverage', 1))
    liq_buffer = D(str(cfg.get('liquidation_buffer', '0.01')))
    mmr = D(str(cfg.get('maintenance_margin_rate', '0.005')))
    maint_amount = D(str(cfg.get('maintenance_amount', '0')))
    margin_mode = str(cfg.get('margin_mode', 'CROSS')).upper()

    if not dynamic:
        # Legacy sizing path (exact previous behavior) for old tests/dbs without settings row.
        if risk_budget is not None:
            qty_limit = min(risk_budget/loss,cash/(entry*(1+fee)))
        qty = quantize_step(min(depth,qty_limit) if qty_limit is not None else depth,rules.step)
        half = quantize_step(qty/2,rules.step)
        if half < rules.minimum or half*entry < rules.notional:
            return EntryCheck("LOW_DEPTH",entry,qty,loss)
        return EntryCheck("OK",entry,qty,loss,1,qty*entry,qty*entry,None,"LEGACY",margin_mode)

    # Choose the largest feasible quantity, then the lowest leverage at that size.
    maximum = min(depth, risk_budget/loss) if risk_budget is not None else depth
    maximum = min(maximum,rules.maximum,D(cfg.get("notional_cap","Infinity"))/entry)
    if qty_limit is not None:
        maximum = min(maximum,qty_limit)
    best = None
    reason = "LOW_DEPTH"
    for lev in range(min_lev,max_lev+1):
        affordable = max_margin*lev
        if cash is not None:
            affordable = min(affordable,cash/(D(1)/lev+fee))
        qty = quantize_step(max(D(0),min(maximum,affordable/entry)),rules.step)
        half = quantize_step(qty/2,rules.step)
        first_price = min(tp1,entry) if tp1 is not None else entry
        if half < rules.minimum or half*first_price < rules.notional or (qty-half)*min(target,entry) < rules.notional:
            if half >= rules.minimum and tp1 is not None:
                reason = "MIN_NOTIONAL"
            continue
        notional = qty*entry
        margin = notional/lev
        liq = _estimated_liq_price(entry,side,qty,margin,mmr,maint_amount)
        if liq_buffer and not _buffer_ok(entry,stop_fill,side,liq,liq_buffer):
            reason = "SL_TOO_CLOSE_TO_LIQUIDATION"
            continue
        if best is None or qty > best.quantity:
            best = EntryCheck("OK",entry,qty,loss,lev,margin,notional,liq,"ESTIMATED",margin_mode)
    return best if best is not None else EntryCheck(reason,entry,loss_per_unit=loss)
