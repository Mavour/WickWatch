"""Independent chronological Binance USD-M replay with one wallet per run."""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
from decimal import Decimal as D
from hashlib import sha256
from io import TextIOWrapper
import json
from pathlib import Path
from zipfile import ZipFile

from atr_guard import wilder
from binance_futures import FuturesREST
from context_replay import read
from donchian import (BASE, CAPITAL, ENTRY_WINDOW, FEE, STRATEGIES, STRESS, SYMBOLS, VERSION,
                      execution_price, setup, size, touched, trailing)
from execution_mode import Mode
from realtime import contracts
from strategy import DAY, aggregate


def utc(value):
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp())


START, SPLIT, END = map(utc, ("2025-12-27","2026-06-29","2026-12-27"))
ARCHIVE_END = utc("2026-12-01")
WARM = START-30*DAY


def verified_read(folder, manifest, symbol, left, right, interval):
    for day in range(left,right,DAY):
        date = datetime.fromtimestamp(day,timezone.utc)
        prefix = f"{symbol}-{interval}"
        monthly = folder/f"{prefix}-{date:%Y-%m}.zip"
        path = monthly if monthly.is_file() else folder/f"{prefix}-{date:%Y-%m-%d}.zip"
        if path.name not in manifest:
            raise ValueError(f"No checksum for {path.name}")
        if manifest[path.name] is not None:
            if sha256(path.read_bytes()).hexdigest() != manifest[path.name]:
                raise ValueError(f"Checksum mismatch: {path.name}")
            manifest[path.name] = None
    return read(folder,symbol,left,right,interval)


def prepare(folder, manifest, right):
    history, minutes = {}, {}
    for symbol in SYMBOLS:
        history[symbol] = verified_read(folder,manifest,symbol,WARM,right,"15m")
        minutes[symbol] = verified_read(folder,manifest,symbol,START,right,"1m")
    entries, exits = defaultdict(list), set()
    for sid, spec in STRATEGIES.items():
        width = spec.seconds//900
        for symbol in SYMBOLS:
            candles = history[symbol]
            bars = [aggregate(candles[i:i+width]) for i in range(0,len(candles),width)]
            atrs = wilder(bars,14)
            for index in range(21,len(bars)):
                bar = bars[index]
                if bar.end >= right:
                    break
                recent = bars[index-21:index+1]
                atr = atrs[index-14]
                side = setup(spec,recent,atr)
                if bar.end >= START and side:
                    entries[bar.end].append((sid,symbol,side,atr))
                if not spec.timeout:
                    for direction in (-1,1):
                        if trailing(recent,direction):
                            exits.add((symbol,bar.end,direction))
    return minutes, entries, exits


def archived_funding(folder, manifest, minutes):
    # Public monthly files contain actual rates but no settlement mark.
    monthly_at = ["2025-12", *[f"2026-{i:02d}" for i in range(1,12)]]
    rates = defaultdict(dict)
    for symbol in SYMBOLS:
        for month in monthly_at:
            name = f"{symbol}-fundingRate-{month}"
            path = folder/(name+".zip")
            if sha256(path.read_bytes()).hexdigest() != manifest[path.name]:
                raise ValueError(f"Checksum mismatch: {path.name}")
            with ZipFile(path) as archive, archive.open(name+".csv") as member:
                for row in csv.DictReader(TextIOWrapper(member)):
                    ms = int(row["calc_time"])
                    minute = ms//60000*60
                    if START*1000 <= ms < ARCHIVE_END*1000:
                        mark_proxy = minutes[symbol][(minute-START)//60].open
                        rates[symbol][ms] = D(row["last_funding_rate"])*mark_proxy
    return rates


def historical_inputs(api):
    info = api.call("info")
    result = {}
    for symbol in SYMBOLS:
        cursor = START*1000
        funding = []
        while cursor < END*1000:
            page = api.call("funding_history",symbol=symbol,startTime=cursor,endTime=END*1000-1,limit=1000)
            funding.extend(page)
            if len(page)<1000:
                break
            cursor = int(page[-1]["fundingTime"])+1
        result[symbol] = funding
    return info, result


def settlement_rates(inputs):
    rates = {}
    for symbol in SYMBOLS:
        result = {}
        previous = START*1000-1
        for row in inputs[symbol]:
            stamp = int(row["fundingTime"])
            mark, rate = D(row["markPrice"]), D(row["fundingRate"])
            if (row["symbol"] != symbol or not START*1000 <= stamp < END*1000
                    or not 0 < stamp-previous <= 9*3600*1000 or not mark.is_finite()
                    or mark <= 0 or not rate.is_finite()):
                raise ValueError(f"Bad or missing funding for {symbol} at {stamp}")
            result[stamp] = mark*rate
            previous = stamp
        if END*1000-previous > 9*3600*1000:
            raise ValueError(f"Incomplete funding for {symbol}")
        rates[symbol] = result
    return rates


def first_quotes(path, entries, rules):
    """Read a combined bid/ask CSV in exchange timestamp order."""
    matched, previous = {}, 0
    with path.open(newline="",encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            ms = int(row["quote_ms"])
            if ms < previous:
                raise ValueError("Quotes must be globally sorted by quote_ms")
            previous = ms
            stamp = (ms-1)//3_600_000*3600
            symbol = row["symbol"]
            if ms >= (stamp+ENTRY_WINDOW)*1000 or (stamp,symbol) in matched or not any(
                    candidate[1]==symbol for candidate in entries.get(stamp,())):
                continue
            bid, ask, bid_qty, ask_qty = (D(row[k]) for k in ("bid","ask","bid_qty","ask_qty"))
            if (all(v.is_finite() and v>0 for v in (bid,ask,bid_qty,ask_qty))
                    and bid<=ask and bid%rules[symbol].tick==0 and ask%rules[symbol].tick==0):
                matched[stamp,symbol] = ms,bid,ask,bid_qty,ask_qty
    return matched


def summarize(trades):
    net, peak, dd = D(0), D(0), D(0)
    up, down, wins = D(0), D(0), 0
    for t in trades:
        pnl = t["net"]
        net += pnl
        peak = max(peak,net)
        dd = max(dd,peak-net)
        up += max(pnl, D(0))
        down += max(-pnl, D(0))
        wins += pnl > 0
    n = len(trades)
    return dict(closed=n, net=net, drawdown=dd, win_rate=D(wins)/n if n else None,
                pf=up/down if down else ("Infinity" if up else None),
                expectancy=sum(t["net"]/t["risk"] for t in trades)/n if n else None,
                fees=sum(t["fees"] for t in trades), funding=sum(t["funding"] for t in trades))


def simulate(minutes, entries, trails, rules, rates, left, right, slip, strategies, quotes=None):
    wallet, anchor, day = CAPITAL, CAPITAL, None
    current, trades, signals, rejected = None, [], Counter(), Counter()
    minute_rates = defaultdict(list)
    for symbol, values in rates.items():
        for ms,value in values.items():
            minute_rates[symbol,ms//60000*60].append((ms,value))
    mark_peak, mark_dd, blocked = CAPITAL, D(0), False
    mark_equity = CAPITAL
    for stamp in range(left,right,60):
        local_day = (stamp+8*3600)//DAY
        if local_day != day:
            day, anchor, blocked = local_day, mark_equity, False
        if current:
            sid,symbol,p,opened_ms,carry = current
            b = minutes[symbol][(stamp-START)//60]
            reason = ("TRAIL" if (symbol,stamp,p.side) in trails and not STRATEGIES[sid].timeout
                      else "TIMEOUT" if STRATEGIES[sid].timeout and stamp*1000>=opened_ms+STRATEGIES[sid].timeout*1000
                      else None)
            if reason:
                exit_price, exit_at = b.open, stamp*1000
            else:
                hit = touched(p,b)
                if hit:
                    reason, exit_price = hit
                    exit_at = b.end*1000-1
            if reason:
                # If an intraminute exit and settlement can overlap, only charge adverse carry.
                for ms,value in minute_rates[symbol,stamp]:
                    change = -p.side*p.qty*value
                    if ms < exit_at and (exit_at == stamp*1000 or change<0):
                        carry += change
                px = execution_price(exit_price,-p.side,slip,rules[symbol].tick)
                fees = FEE*p.qty*(p.entry+px)
                pnl = p.side*p.qty*(px-p.entry)-fees+carry
                trades.append(dict(strategy_id=sid,strategy_version=VERSION,symbol=symbol,
                                   opened=opened_ms//1000,closed=b.end if exit_at>stamp*1000 else stamp,
                                   net=pnl,fees=fees,funding=carry,risk=p.risk,reason=reason))
                wallet += pnl
                mark_equity = wallet
                current = None
        candidates = entries.get(stamp,())
        if quotes is not None and candidates:
            candidates = sorted(candidates,key=lambda item:quotes.get((stamp,item[1]),(float("inf"),))[0])
        for sid,symbol,side,atr in candidates:
            if sid not in strategies:
                continue
            quote = quotes.get((stamp,symbol)) if quotes is not None else None
            if quotes is not None and quote is None:
                rejected[sid,symbol,"QUOTE_EXPIRED"] += 1
                continue
            signals[sid,symbol] += 1
            # An intraminute exit cannot free the wallet at this minute's open.
            reason = ("MAX_POSITIONS" if current or (trades and trades[-1]["closed"]>stamp)
                      else "DAILY_LOSS" if blocked or mark_equity<=0 or anchor-mark_equity>=anchor*D(".02")
                      else None)
            if reason:
                rejected[sid,symbol,reason] += 1
                continue
            b = minutes[symbol][(stamp-START)//60]
            opened_ms, reference, depth = stamp*1000,b.open,D("Infinity")
            if quote:
                opened_ms,bid,ask,bid_qty,ask_qty = quote
                reference,depth = (ask,ask_qty) if side==1 else (bid,bid_qty)
            p = size(STRATEGIES[sid],side,reference,atr,rules[symbol],wallet,slip,depth)
            if p is None:
                rejected[sid,symbol,"SIZING"] += 1
                continue
            hit = touched(p,b)
            if quote and hit and hit[0]=="TP" and side*(b.close-hit[1])<0:
                # A wick alone cannot confirm that TP was reached after the BBO entry.
                hit = None
            if hit:
                reason, ref = hit
                carry = sum(min(D(0),-p.side*p.qty*v) for ms,v in minute_rates[symbol,stamp] if ms>opened_ms)
                px = execution_price(ref,-p.side,slip,rules[symbol].tick)
                fees = FEE*p.qty*(p.entry+px)
                pnl = p.side*p.qty*(px-p.entry)-fees+carry
                trades.append(dict(strategy_id=sid,strategy_version=VERSION,symbol=symbol,
                                   opened=opened_ms//1000,closed=b.end,net=pnl,fees=fees,
                                   funding=carry,risk=p.risk,reason=reason))
                wallet += pnl
                mark_equity = wallet
            else:
                current = sid,symbol,p,opened_ms,D(0)
        if current:
            sid,symbol,p,opened_ms,carry = current
            b = minutes[symbol][(stamp-START)//60]
            carry += sum(-p.side*p.qty*v for ms,v in minute_rates[symbol,stamp] if ms>opened_ms)
            current = sid,symbol,p,opened_ms,carry
            close = execution_price(b.close,-p.side,slip,rules[symbol].tick)
            mark_equity = wallet + p.qty*(p.side*(close-p.entry)-FEE*(p.entry+close))+carry
        blocked |= mark_equity<=0 or anchor-mark_equity>=anchor*D(".02")
        mark_peak = max(mark_peak,mark_equity)
        mark_dd = max(mark_dd,mark_peak-mark_equity)
    buckets = {}
    for sid in strategies:
        for symbol in ("all",*SYMBOLS):
            selected = [t for t in trades if t["strategy_id"]==sid and symbol in ("all",t["symbol"])]
            counts = {k:sum(v for (s,a,r),v in rejected.items() if s==sid and symbol in ("all",a) and r==k)
                      for k in ("MAX_POSITIONS","DAILY_LOSS","SIZING","QUOTE_EXPIRED")}
            n = sum(v for (s,a),v in signals.items() if sid==s and symbol in ("all",a))
            buckets[f"{sid}:{symbol}"] = summarize(selected) | dict(signals=n, rejected=counts,
                filled=n-sum(counts.values())+counts["QUOTE_EXPIRED"],strategy_id=sid,strategy_version=VERSION)
    return summarize(trades) | dict(mark_equity=mark_equity, mark_drawdown=mark_dd,
                                   open_at_end=current[:2] if current else None, breakdown=buckets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache",type=Path,default=Path(".venv"))
    parser.add_argument("--manifest",type=Path,default=Path("CRT_ARCHIVES_12M.sha256"))
    parser.add_argument("--inputs",type=Path)
    parser.add_argument("--quotes",type=Path,help="Ordered CSV: symbol,quote_ms,bid,ask,bid_qty,ask_qty")
    parser.add_argument("--fetch-inputs",type=Path,help="Save mainnet exchangeInfo and full historical funding JSON.")
    parser.add_argument("--through-november",action="store_true",help="Indicative archive-only funding through Nov 30.")
    args = parser.parse_args()
    if args.fetch_inputs:
        info,rates = historical_inputs(FuturesREST(Mode("paper","", "https://fapi.binance.com")))
        settlement_rates(rates)
        args.fetch_inputs.write_text(json.dumps({"exchangeInfo":info,"funding":rates,
                                                "source":"Binance USD-M mainnet REST"}),encoding="utf-8")
        return
    if not args.inputs:
        parser.error("--inputs is required")
    inputs = json.loads(args.inputs.read_text(encoding="utf-8-sig"))
    rules = contracts(inputs["exchangeInfo"]["symbols"])
    if set(SYMBOLS)-rules.keys():
        raise ValueError("Missing exchange filters")
    right = ARCHIVE_END if args.through_november else END
    manifest = dict(reversed(line.split()) for line in args.manifest.read_text().splitlines() if line.strip())
    minutes, entries, trails = prepare(args.cache,manifest,right)
    quotes = first_quotes(args.quotes,entries,rules) if args.quotes else None
    if args.through_november:
        manifest = dict(reversed(line.split()) for line in (args.cache/"donchian-funding.sha256").read_text().splitlines())
        rates = archived_funding(args.cache,manifest,minutes)
    else:
        rates = settlement_rates(inputs["funding"])
    print(json.dumps(dict(start=START,split=SPLIT,end_exclusive=right,warmup=WARM,
                          quote_model=("first valid historical BBO; conservative 1m exits" if quotes is not None
                                       else "next 1m open proxy; no historical bid/ask"),
                          filters=inputs.get("source","Unspecified exchangeInfo snapshot"),
                          funding="actual rates, contract open proxy for mark" if args.through_november
                          else "historical settlement rates and marks")))
    for label,left,end in (("full",START,right),("calibration",START,SPLIT),("out_of_sample",SPLIT,right)):
        for slip in (BASE,STRESS):
            for strategies in (*[(sid,) for sid in STRATEGIES],tuple(STRATEGIES)):
                result = simulate(minutes,entries,trails,rules,rates,left,end,slip,strategies,quotes)
                print(json.dumps(dict(window=label,slippage=slip,strategies=strategies,**result),default=str),flush=True)


if __name__ == "__main__":
    main()
