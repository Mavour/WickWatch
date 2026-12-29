"""Decode public Binance USDⓈ-M data independently of transport and strategy."""

from decimal import Decimal as D, InvalidOperation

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
