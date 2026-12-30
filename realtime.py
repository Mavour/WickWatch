"""Routed Binance public streams. REST is the executor's reconciliation source."""

import json
import re
import threading
import time
from dataclasses import dataclass
from decimal import Decimal as D

from market_data import listed_ticks


@dataclass(frozen=True)
class Book:
    bid: D
    ask: D
    time: int
    bid_qty: D
    ask_qty: D
    sequence: int = 0


@dataclass(frozen=True)
class Rules:
    tick: D
    step: D
    minimum: D
    notional: D
    maximum: D = D("Infinity")


def contracts(items):
    ticks = listed_ticks(items)
    result = {}
    for item in items:
        symbol = item["symbol"]
        if symbol not in ticks:
            continue
        filters = {f["filterType"]: f for f in item.get("filters", ())}
        # Observe both exchange lot grids for market simulation.
        lot = [filters[name] for name in ("LOT_SIZE","MARKET_LOT_SIZE") if name in filters]
        raw_notional = filters.get("MIN_NOTIONAL", {}).get("notional")
        if not lot or raw_notional is None:
            continue
        from math import lcm
        steps = [D(f["stepSize"]) for f in lot]
        scale = D(10)**max(0, *(-s.as_tuple().exponent for s in steps))
        units = [int(s*scale) for s in steps if s > 0]
        minimum = max(D(f["minQty"]) for f in lot)
        notional = D(raw_notional)
        if units and minimum > 0 and notional > 0:
            maximum = min(D(f.get("maxQty","Infinity")) for f in lot)
            result[symbol] = Rules(ticks[symbol], D(lcm(*units))/scale, minimum, notional,maximum)
    return result


def parse_book(item):
    if item.get("e") == "bookTicker":
        return Book(D(item["b"]),D(item["a"]),item["T"]//1000,D(item["B"]),D(item["A"]),item["u"])
    return Book(D(item["bidPrice"]),D(item["askPrice"]),item["time"]//1000,
                D(item["bidQty"]),D(item["askQty"]),item.get("lastUpdateId",0))


class PublicFeed:
    def __init__(self, host="wss://fstream.binance.com"):
        self.host = host
        self.lock = threading.Lock()
        self.symbols = ()
        self.books = {}
        self.trades = {}
        self.trade_wicks = {}
        self.trade_wick_times = {}
        self.last_prices = {}
        self.connected = {"public": False, "market": False}
        self.stop = threading.Event()
        self.changed = threading.Event()

    def subscribe(self, symbols):
        with self.lock:
            self.symbols = tuple(sorted(s for s in symbols if re.fullmatch(r"[\w-]+",s)))

    def ingest(self, item):
        symbol = item.get("s")
        with self.lock:
            if symbol not in self.symbols:
                return
            if item.get("e") == "bookTicker":
                book = parse_book(item)
                old = self.books.get(symbol)
                if old is None or book.sequence > old.sequence:
                    self.books[symbol] = book
                    self.changed.set()
            elif item.get("e") == "aggTrade" and item["T"] >= self.trades.get(symbol,0):
                self.trades[symbol] = item["T"]
                price = D(item["p"])
                self.last_prices[symbol] = price,item["T"]
                slot = item["T"]//900000
                old = self.trade_wicks.get(symbol)
                low, high = old[1:] if old and old[0] == slot else (price,price)
                times = self.trade_wick_times.get(symbol)
                low_at,high_at = times[1:] if times and times[0]==slot else (item["T"],item["T"])
                self.trade_wicks[symbol] = slot, min(low,price), max(high,price)
                self.trade_wick_times[symbol] = (slot,item["T"] if price<low else low_at,
                                                 item["T"] if price>high else high_at)

    def quote(self, symbol, now):
        with self.lock:
            book = self.books.get(symbol)
            if self.connected["public"] and book and 0 <= now-book.time <= 3:
                return book
            return None

    def run(self, route, suffix):
        import websocket
        while not self.stop.is_set():
            symbols = self.symbols
            if not symbols:
                self.stop.wait(1)
                continue
            streams = "/".join(f"{s.lower()}@{suffix}" for s in symbols)
            try:
                with_socket = websocket.create_connection(
                    f"{self.host}/{route}/stream?streams={streams}", timeout=5)
                try:
                    self.connected[route] = True
                    while self.symbols == symbols and not self.stop.is_set():
                        self.ingest(json.loads(with_socket.recv())["data"])
                finally:
                    with_socket.close()
            except (OSError, websocket.WebSocketException, ValueError, KeyError):
                pass
            finally:
                with self.lock:
                    self.connected[route] = False
                    if route == "public":
                        self.books.clear()
                    else:
                        self.trades.clear()
                        self.trade_wicks.clear()
                        self.trade_wick_times.clear()
                        self.last_prices.clear()
            self.stop.wait(2)
