"""Separate PM2 consumer for the existing WickWatch journal."""

import argparse
from html import escape
import threading
import time

import bot
import config
from paper import PaperExecution
from realtime import PublicFeed, contracts, parse_book
import signal_queue
from strategy import STEP, Decision, evaluate


def snapshot(symbol, rules, feed, now, cache):
    closed = cache.get(symbol)
    if not closed or closed[-1].end != now//STEP*STEP:
        closed = bot.history(symbol,now,cache)
    live = bot.live_bar(symbol,now)
    book = feed.quote(symbol,now)
    source = "WS"
    if book is None:
        book = parse_book(bot.market("v1/ticker/bookTicker",symbol=symbol))
        source = "REST"
    return closed, live, book, source


def process(db, symbol, rules, now, bars, live, book, execution):
    decision = evaluate(symbol,now,bars,book,rules.tick,live=live)
    with db:
        signal_queue.validation_event(db,symbol,now,decision,bot.INVALID_ENTRY)
    signal_queue.consume(db,now)
    return execution.advance(db,symbol,now,decision,bars,book,live,rules)


def flush_notices(db, send):
    for key, trade, event, note in db.execute(
            "SELECT id,trade_id,event,note FROM execution_notices WHERE done=0 ORDER BY rowid LIMIT 10").fetchall():
        name = event.split(":")[0]
        icon = {"TP1":"🎯","TP2":"🎯","SL":"🛑","FILLED":"🧾"}.get(name,"⚠️")
        detail = bot.reporting.trade_detail(db,trade)
        bot.deliver(db,key,f"<b>{icon} PAPER MODE · {name}</b>\n{escape(note)}\n\n{detail}",send)
        with db:
            db.execute("UPDATE execution_notices SET done=1 WHERE id=?",(key,))


def run(db, feed, send):
    execution = PaperExecution()
    rules, cache, refresh, sync_at, offset = {}, {}, 0, 0, 0
    due = {}
    while True:
        wall = time.time()
        now = int(wall+offset)
        if signal_queue.get(db,"mode") != "split":
            raise SystemExit("Aktifkan strategy worker dengan --split-paper dahulu.")
        signal_queue.consume(db,now)
        symbols = [r[0] for r in db.execute(
            "SELECT DISTINCT symbol FROM paper_signals JOIN paper_trades USING(id) "
            "WHERE status IN ('PENDING','WAIT_FILL','OPEN','TP1_PARTIAL')")]
        feed.subscribe(symbols)
        health = signal_queue.get(db,"health",{})
        health.update(worker=int(wall), ws=feed.connected.copy(),
                      last_trade=max(feed.trades.copy().values(),default=0)//1000)
        health.pop("error",None)
        try:
            if symbols and wall >= refresh:
                rules = contracts(bot.market("v1/exchangeInfo")["symbols"])
                refresh = wall+300
            if symbols and wall >= sync_at:
                server = bot.market("v1/time")["serverTime"]/1000
                offset = server-time.time()
                if abs(offset) > 5:
                    raise ValueError("clock drift")
                sync_at = wall+30
            for symbol in symbols:
                if symbol not in rules or wall < due.get(symbol,0):
                    continue
                due[symbol] = wall+2
                try:
                    estimate = int(time.time()+offset)
                    bars,live,book,source = snapshot(symbol,rules[symbol],feed,estimate,cache)
                    now = int(time.time()+offset)
                    if now//STEP != estimate//STEP:
                        continue
                    # Trades supplement the live candle veto. REST still covers disconnects.
                    wick = feed.trade_wicks.get(symbol)
                    if wick and wick[0] == now//STEP:
                        live = live._replace(low=min(live.low,wick[1]),high=max(live.high,wick[2]))
                    process(db,symbol,rules[symbol],now,bars,live,book,execution)
                    health.update(source=source,last_quote=book.time)
                except bot.DATA_ERRORS as exc:
                    due[symbol] = wall+10
                    health["error"] = type(exc).__name__
        except bot.DATA_ERRORS as exc:
            health["error"] = type(exc).__name__
        with db:
            signal_queue.set_value(db,"health",health)
        flush_notices(db,send)
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db",default="telegram.sqlite")
    parser.add_argument("--probe",action="store_true",help="Read public market data and exit. No database or Telegram.")
    args = parser.parse_args()
    feed = PublicFeed()
    if args.probe:
        feed.subscribe(["METUSDT"])
    workers = [threading.Thread(target=feed.run,args=(route,suffix),daemon=True)
               for route,suffix in (("public","bookTicker"),("market","aggTrade"))]
    for worker in workers:
        worker.start()
    try:
        if args.probe:
            for _ in range(10):
                time.sleep(1)
                book = feed.quote("METUSDT",int(time.time()))
                if book and feed.trades.get("METUSDT"):
                    print("PAPER MODE · WS book/trades METUSDT",book)
                    return
            try:
                book = parse_book(bot.market("v1/ticker/bookTicker",symbol="METUSDT"))
            except bot.DATA_ERRORS as exc:
                raise SystemExit(f"PAPER MODE · no confirmed WebSocket feed; REST {type(exc).__name__}") from None
            print("PAPER MODE · REST METUSDT; WebSocket unconfirmed",book)
            return
        with bot.database(args.db) as db:
            run(db,feed,bot.telegram_sender())
    finally:
        feed.stop.set()


if __name__ == "__main__":
    main()
