"""Compare two Git revisions on identical, closed Binance candles.

Quote proxy only. Counts signals and records their levels. No simulated returns.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
from decimal import Decimal as D
from io import BytesIO, TextIOWrapper
import subprocess
import types
from urllib.request import urlopen
from zipfile import ZipFile

import bot
import config
from strategy import Bar, Quote, DAY, STEP, WEEK, evaluate, monday


def epoch(date):
    return int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp())


def archive_day(symbol, start, interval="15m"):
    date = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d")
    name = f"{symbol}-{interval}-{date}"
    url = f"https://data.binance.vision/data/futures/um/daily/klines/{symbol}/{interval}/{name}.zip"
    with urlopen(url, timeout=15) as response, ZipFile(BytesIO(response.read())) as archive:
        with archive.open(name + ".csv") as stream:
            return [Bar(int(row[6])//1000+1, *map(D, row[2:5]), D(row[1]), D(row[5]))
                    for row in csv.reader(TextIOWrapper(stream)) if row[0].isdigit()]


def comparison(revision, symbols, train, test, end, archive):
    baseline = types.ModuleType("baseline")
    source = subprocess.check_output(["git", "show", f"{revision}:strategy.py"])
    exec(compile(source, f"{revision}:strategy.py", "exec"), baseline.__dict__)
    ticks = bot.ticks() if not archive else {}
    for symbol in symbols:
        start = monday(train) - WEEK
        bars = []
        if archive:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for day in pool.map(lambda t: archive_day(symbol, t), range(start, end, DAY)):
                    bars.extend(b for b in day if b.end <= end)
            start = end
        while start < end:
            stop = min(end, start + STEP*1000)
            data = bot.market("v1/klines", symbol=symbol, interval="15m", startTime=start*1000,
                              endTime=stop*1000-1, limit=(stop-start)//STEP)
            bars.extend(Bar(row[0]//1000+STEP, *map(D,row[2:5])) for row in data
                        if row[6]+1 <= end*1000)
            start = stop
        if [b.end for b in bars] != list(range(monday(train)-WEEK+STEP, end+1, STEP)):
            raise ValueError(f"Missing candle history for {symbol}")
        # Archive contains no contract filters. Freeze a price-precision proxy on warm-up only.
        tick = ticks.get(symbol) or D(10)**min(
            b.close.normalize().as_tuple().exponent for b in bars if b.end <= train)
        print(f"{symbol} {len(bars)} closed candles · {'proxy ' if archive else ''}tick {tick}", flush=True)
        for label, left, right in (("train", train, test), ("test", test, end)):
            for name, engine in (("before", baseline.evaluate), ("after", evaluate)):
                signals = {}
                for i, candle in enumerate(bars):
                    now = candle.end
                    week = monday(now)
                    if not left <= now < right or now < week+DAY or week in signals:
                        continue
                    first = (week-WEEK - (bars[0].end-STEP))//STEP
                    quote = Quote(candle.close-tick, candle.close+tick, now)
                    decision = engine(symbol, now, bars[first:i+1], quote, tick)
                    if now == epoch("2026-12-22T08:15") and symbol == "METUSDT":
                        print(f"  MET 22/12 16:15 WITA {name}: {decision.code} {decision.levels}", flush=True)
                    if decision.message:
                        signals[week] = decision.code
                print(f"  {label} {name}: {len(signals)} signals {list(signals.values())}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", default="ea166db")
    parser.add_argument("--train", default="2026-11-16")
    parser.add_argument("--test", default="2026-12-07")
    parser.add_argument("--end", default="2026-12-22T09:00")
    parser.add_argument("--archive", action="store_true", help="Use official daily UM ZIPs and warm-up tick proxy")
    args = parser.parse_args()
    train, test, end = map(epoch, (args.train, args.test, args.end))
    if not train < test < end:
        parser.error("Expected train < test < end in UTC")
    comparison(args.before, config.SYMBOLS, train, test, end, args.archive)
