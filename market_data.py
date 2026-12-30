"""Decode public Binance USDⓈ-M data independently of transport and strategy."""

from decimal import Decimal as D, InvalidOperation
from http.client import HTTPException

from binance_futures import BinanceError
from strategy import Bar, Quote, STEP


def listed_ticks(items):
    result = {}
    for item in items:
        symbol = item.get("symbol", "")
        if (item.get("contractType") != "PERPETUAL" or item.get("quoteAsset") != "USDT"
                or item.get("status") != "TRADING" or not symbol
                or not all(c.isalnum() or c in "_-" for c in symbol)):
            continue
        for rule in item.get("filters", []):
            if rule.get("filterType") == "PRICE_FILTER":
                try:
                    tick = D(str(rule.get("tickSize")))
                except InvalidOperation:
                    continue
                if tick.is_finite() and tick > 0:
                    result[symbol] = tick
    return result


def optional_value(raw):
    try:
        value = D(raw)
        return value if value.is_finite() and value>=0 else None
    except (InvalidOperation,ValueError,TypeError):
        return None


def closed_bar(row):
    if row[0] % (STEP*1000) or row[6]+1 != row[0]+STEP*1000:
        raise ValueError("Invalid kline time")
    return Bar(row[0]//1000+STEP, *map(D,row[2:5]),
               optional_value(row[1]), optional_value(row[5]),
               optional_value(row[9]) if len(row)>9 else None)


def book_quote(book):
    return Quote(D(book["bidPrice"]), D(book["askPrice"]), book["time"]//1000)


def stop_observations(fetch, symbol, last=None):
    """Best-effort diagnostics. Neither mark nor a ticker snapshot supplies stop proof."""
    data = dict(last=None,last_time_ms=None,last_source=None,mark=None,mark_time_ms=None,mark_source=None)
    if last:
        data.update(last=last[0],last_time_ms=last[1],last_source="WS_AGG_TRADE")
    for name, endpoint, field in (("last","ticker","price"),("mark","funding","markPrice")):
        if name == "last" and last:
            continue
        try:
            item = fetch(endpoint,symbol=symbol)
            price = optional_value(item[field])
            if price and int(item["time"]) > 0:
                data.update({name:price,f"{name}_time_ms":int(item["time"]),f"{name}_source":"REST"})
        except (BinanceError,OSError,HTTPException,KeyError,TypeError,ValueError):
            continue
    return data
