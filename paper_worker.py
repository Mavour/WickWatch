"""Separate PM2 consumer for the existing WickWatch journal."""

import argparse
import threading
import time

import bot
import config
import execution_mode
from binance_futures import BinanceError, FuturesREST
from binance_execution import BinanceExecution, SCHEMA as VENUE_SCHEMA
from venue_stream import AccountStream
from paper import PaperExecution, daily_blocked, entry_budget, equity
from market_data import stop_observations
from risk import executable_entry
from realtime import PublicFeed, contracts, parse_book
import signal_queue
import settings_store
import shadow_signals
from donchian import SYMBOLS as SHADOW_SYMBOLS
import atr_guard
import context_log
from strategy import STEP, evaluate, monday


def stop_context(symbol,api,last,wick_times):
    routes = {"ticker":"v2/ticker/price","funding":"v1/premiumIndex"}
    fetch = api.call if api else lambda endpoint,**params: bot.market(routes[endpoint],**params)
    data = stop_observations(fetch,symbol,last)
    if wick_times:
        slot,low_at,high_at = wick_times
        data.update(agg_candle_start=slot*STEP,agg_low_time_ms=low_at,agg_high_time_ms=high_at)
    return data


def snapshot(symbol, rules, feed, now, cache, current=None, api=None):
    closed = cache.get(symbol)
    if not closed or closed[-1].end != now//STEP*STEP:
        closed = bot.history(symbol,now,cache)
    live = current if current is not None else (bot.live_bar(symbol,now,api) if api else bot.live_bar(symbol,now))
    book = feed.quote(symbol,now)
    source = "WS"
    if book is None:
        book = parse_book(api.call("book",symbol=symbol) if api else
                          bot.market("v1/ticker/bookTicker",symbol=symbol))
        source = "REST"
    return closed, live, book, source


def process(db, symbol, rules, now, bars, live, book, execution, *, contract_bars=None,
            quotes_source=None, stop_market_data=None):
    mode = getattr(execution,"mode",None)
    decision = evaluate(symbol,now,bars,book,rules.tick,live=live,rules=rules,
                        venue_fee=mode.fee if mode else None, db=None if mode else db,
                        contract_bars=contract_bars)
    key = f"{symbol}:{monday(now)}"
    diagnostics = None
    if decision.stop_evidence and stop_market_data and not db.execute(
            "SELECT 1 FROM paper_signals JOIN paper_trades USING(id) WHERE symbol=? "
            "AND status IN ('OPEN','TP1_PARTIAL')",(symbol,)).fetchone() and not db.execute(
            "SELECT 1 FROM pre_entry_stop_audit WHERE symbol=? AND reclaim=? AND code=?",
            (symbol,decision.setup.confirmed,decision.code)).fetchone():
        diagnostics = stop_market_data()
    with db:
        db.execute("BEGIN IMMEDIATE")
        decision = signal_queue.entry_stop_audit(db,symbol,now,decision,book,market_data=diagnostics,
                                                 quotes_source=quotes_source)
        signal_queue.observe_crt(db,symbol,now,bars,book,rules.tick,live=live,rules=rules,baseline=decision)
        candidate = db.execute("SELECT reclaim,retest,expires FROM entry_candidates "
                               "JOIN watchlist USING(symbol) WHERE id=?",(key,)).fetchone()
        if candidate:
            promote(db,key,symbol,now,book,rules,decision,candidate,mode,bars)
        signal_queue.validation_event(db,symbol,now,decision,bot.INVALID_ENTRY)
    signal_queue.consume(db,now)
    return execution.advance(db,symbol,now,decision,bars,book,live,rules)


def promote(db,key,symbol,now,book,rules,decision,candidate,mode=None,bars=(),*,replay_context=None):
    reclaim,retest,expires = candidate
    setup = decision.setup
    if now > expires or (setup and setup.confirmed != reclaim) or decision.code in bot.INVALID_ENTRY:
        signal_queue.reject(db,key,now,"EXPIRED" if now > expires else decision.code,book)
        if now <= expires and decision.code == "PRE_ENTRY_SL" and setup.confirmed == reclaim:
            signal_queue.notice(db,f"candidate:{key}:{reclaim}:CANCELLED",key,"CANCELLED","PRE_ENTRY_SL",
                                symbol=symbol,side=setup.side,stop=setup.stop,tp1=decision.levels.mid,
                                tp2=decision.levels.high if setup.side==1 else decision.levels.low)
        db.execute("DELETE FROM entry_candidates WHERE id=?",(key,))
        return
    if not decision.message or setup.retest != retest:
        signal_queue.reject(db,key,now,decision.code,book)
        return
    if not signal_queue.monday_enabled(db):
        shadow_signals.monday_observation(db,symbol,now,decision)
        db.execute("DELETE FROM entry_candidates WHERE id=?",(key,))
        return
    if signal_queue.get(db,"paused",False):
        signal_queue.reject(db,key,now,"PAUSED",book)
        return
    if mode:
        if retest <= mode.activated:
            signal_queue.reject(db,key,now,"RETEST_BEFORE_ACTIVATION",book)
        else:
            _,note = atr_guard.observe(db,key,now,bars,setup,paper=False)
            note += context_log.observe(db,key,symbol,now,bars,book,decision,venue=True)
            signal_queue.publish(db,key,symbol,now,add_atr_note(decision,note),venue_fee=mode.fee,
                                 notify=not mode.managed)
        db.execute("DELETE FROM entry_candidates WHERE id=?",(key,))
        return
    if db.execute("SELECT 1 FROM paper_trades WHERE status IN "
                  "('WAIT_FILL','OPEN','TP1_PARTIAL') LIMIT 1").fetchone():
        signal_queue.reject(db,key,now,"MAX_POSITIONS",book)
        return
    if daily_blocked(db,now):
        signal_queue.reject(db,key,now,"DAILY_LOSS",book)
        return
    budget,cash = entry_budget(db, now)
    target = decision.levels.high if setup.side == 1 else decision.levels.low
    check = executable_entry(book,now,setup,target,rules.tick,rules=rules,risk_budget=budget,cash=cash,
                             db=db,settings_now=now,equity=equity(db,now),tp1=decision.levels.mid)
    if check.reason != "OK":
        signal_queue.reject(db,key,now,check.reason,book)
        return
    filtered,note = atr_guard.observe(db,key,now,bars,setup,paper=True)
    note += context_log.observe(db,key,symbol,now,bars,book,decision,replay=replay_context)
    if filtered:
        signal_queue.reject(db,key,now,"ATR_FILTERED",book)
    else:
        note += (f"\nEstimasi {check.margin_mode} {check.leverage}× · margin {check.margin:.4f} USDT"
                 f" · risiko stres {check.quantity*check.loss_per_unit:.4f} USDT")
        signal_queue.publish(db,key,symbol,now,add_atr_note(decision,note),
                             sizing=dict(leverage=check.leverage,margin=check.margin))
    db.execute("DELETE FROM entry_candidates WHERE id=?",(key,))


def add_atr_note(decision,note):
    if not note:
        return decision
    message,chart = decision.message.rsplit("\n",1)
    return decision._replace(message=f"{message}\n{note}\n{chart}")


def flush_notices(db, send, mode="paper"):
    for key, trade, event, note in db.execute(
            "SELECT id,trade_id,event,note FROM execution_notices WHERE done=0 ORDER BY rowid LIMIT 10").fetchall():
        bot.deliver(db,key,bot.telegram_dashboard.execution_card(db,trade,event,note,mode),send)
        with db:
            db.execute("UPDATE execution_notices SET done=1 WHERE id=?",(key,))


def run(db, feed, execution=None, api=None):
    execution = execution or PaperExecution()
    rules, cache, refresh, sync_at, offset, equity_at = {}, {}, 0, 0, 0, 0
    due, current, reconciliation = {}, {}, {}
    while True:
        wall = time.time()
        now = int(wall+offset)
        if signal_queue.get(db,"mode") != "split":
            raise SystemExit("Aktifkan strategy worker dengan --split-paper dahulu.")
        if not api:
            settings_store.apply_pending_profile(db,now)
        signal_queue.consume(db,now)
        symbols = [r[0] for r in db.execute(
            "SELECT DISTINCT symbol FROM paper_signals JOIN paper_trades USING(id) "
            "WHERE status IN ('PENDING','WAIT_FILL','OPEN','TP1_PARTIAL') "
            "UNION SELECT symbol FROM entry_candidates "
            "UNION SELECT symbol FROM crt_shadow JOIN watchlist USING(symbol) "
            "WHERE policy IN ('daily','multi') AND executable_at IS NULL AND expires>=? "
            "AND code IN ('WAIT_EXECUTABLE','STALE_QUOTE','QUOTE_BEFORE_RETEST','PRICE_OUTSIDE_ZONE',"
            "'WIDE_SPREAD','LOW_RR','LOW_DEPTH','MIN_NOTIONAL','SLIPPAGE_OUTSIDE_ZONE','PRE_ENTRY_SPREAD_HOLD')",(now,))]
        feed.subscribe(symbols)
        health = signal_queue.get(db,"health",{})
        health.update(worker=int(wall), ws=feed.connected.copy(),
                      last_trade=max(feed.trades.copy().values(),default=0)//1000)
        health.pop("error",None)
        if api:
            health.update(mode=execution.mode.name,account_ws=execution.stream.connected)
        try:
            if symbols and wall >= refresh:
                rules = contracts((api.call("info") if api else bot.market("v1/exchangeInfo"))["symbols"])
                refresh = wall+300
            if api:
                for symbol in symbols:
                    if symbol in rules and wall >= reconciliation.get(symbol,0):
                        reconciliation[symbol] = wall+5
                        execution.recover(db,symbol,int(time.time()),rules[symbol])
            if wall >= equity_at:
                equity_at = wall+15
                if api:
                    execution.budget(db,api.call("account"),now, enforce=False)
                else:
                    with db:
                        daily_blocked(db,now)
            if symbols and wall >= sync_at:
                server = (api.call("time") if api else bot.market("v1/time"))["serverTime"]/1000
                offset = server-time.time()
                if abs(offset) > 5:
                    raise ValueError("clock drift")
                sync_at = wall+30
            for symbol in symbols:
                if symbol not in rules or wall < due.get(symbol,0):
                    continue
                try:
                    estimate = int(time.time()+offset)
                    incoming = feed.quote(symbol,estimate)
                    due[symbol] = wall+(0.25 if incoming else 2)
                    saved = current.get(symbol)
                    reusable = (saved and saved[1].end == (estimate//STEP+1)*STEP
                                and wall-saved[0] < 1 and incoming and feed.connected["market"])
                    bars,live,book,source = snapshot(symbol,rules[symbol],feed,estimate,cache,
                                                     saved[1] if reusable else None,api)
                    if not reusable:
                        current[symbol] = (wall,live)
                    now = int(time.time()+offset)
                    if now//STEP != estimate//STEP:
                        continue
                    # Trades supplement the live candle veto. REST still covers disconnects.
                    contracts_seen = ([] if api else [("CONTRACT_KLINE_CLOSED",b) for b in bars
                                                      if b.end>now-8*STEP])
                    contracts_seen.append(("CONTRACT_KLINE_LIVE",live))
                    with feed.lock:
                        wick = feed.trade_wicks.get(symbol)
                        wick_times = feed.trade_wick_times.get(symbol)
                        last = feed.last_prices.get(symbol)
                    if wick and wick[0] == now//STEP:
                        contracts_seen.append(("CONTRACT_AGG_TRADE",live._replace(low=wick[1],high=wick[2],close=None)))
                        live = live._replace(low=min(live.low,wick[1]),high=max(live.high,wick[2]))
                    process(db,symbol,rules[symbol],now,bars,live,book,execution,contract_bars=contracts_seen,
                            quotes_source=source,stop_market_data=lambda: stop_context(symbol,api,last,wick_times))
                    health.update(source=source,last_quote=book.time)
                except (*bot.DATA_ERRORS, BinanceError) as exc:
                    due[symbol] = wall+10
                    health["error"] = type(exc).__name__
        except (*bot.DATA_ERRORS, BinanceError) as exc:
            health["error"] = type(exc).__name__
        with db:
            signal_queue.set_value(db,"health",health)
        feed.changed.wait(0.25)
        feed.changed.clear()


def notify_loop(path, send, stop, mode="paper"):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(path,timeout=10)) as db:
        while not stop.is_set():
            try:
                flush_notices(db,send,mode)
                shadow_signals.flush(db,send,bot.deliver)
            except sqlite3.OperationalError as exc:
                print("Paper notice database:",type(exc).__name__)
            stop.wait(0.5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db")
    parser.add_argument("--probe",action="store_true",help="Read public market data and exit. No database or Telegram.")
    parser.add_argument("--probe-shadow",action="store_true",help="Check public mainnet data used by Donchian.")
    parser.add_argument("--check-account",action="store_true",help="Read-only checks, no order placement.")
    args = parser.parse_args()
    if args.probe_shadow:
        public = FuturesREST(execution_mode.Mode("paper","","https://fapi.binance.com"))
        try:
            now = int(time.time())
            available = contracts(public.call("info")["symbols"])
            if set(SHADOW_SYMBOLS)-available.keys():
                raise ValueError("Missing Donchian filters")
            for symbol in SHADOW_SYMBOLS:
                for interval, seconds in (("1h",3600),("4h",14400)):
                    end = now//seconds*seconds
                    shadow_signals.candles(public,symbol,interval,seconds,end,2)
                parse_book(public.call("book",symbol=symbol))
                if not public.call("funding_history",symbol=symbol,limit=1):
                    raise ValueError("Missing funding history")
        except (BinanceError, ValueError, KeyError, ArithmeticError) as exc:
            raise SystemExit(f"Donchian SHADOW probe failed ({type(exc).__name__})") from None
        print("Donchian SHADOW · mainnet filters, closed candles, quotes and funding available")
        return
    mode = execution_mode.load()
    path = args.db or mode.database
    if mode.name != "paper" and args.db and args.db != mode.database:
        parser.error("Exchange mode requires its dedicated journal")
    api = FuturesREST(mode) if mode.name != "paper" else None
    if args.check_account:
        if not api:
            parser.error("--check-account requires demo mode")
        from contextlib import closing
        import sqlite3
        try:
            with closing(sqlite3.connect(":memory:")) as checks:
                checks.executescript(VENUE_SCHEMA)
                BinanceExecution(mode,api).account(checks)
            print(f"{mode.name.upper()} MODE · account checks passed, venue flat")
        except (BinanceError,KeyError,ValueError) as exc:
            code = exc.code if isinstance(exc,BinanceError) else "INVALID_RESPONSE"
            raise SystemExit(f"{mode.name.upper()} MODE · account check blocked ({code})") from None
        return
    feed = PublicFeed(mode.stream) if api else PublicFeed()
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
                book = parse_book(api.call("book",symbol="METUSDT") if api else
                                  bot.market("v1/ticker/bookTicker",symbol="METUSDT"))
            except (*bot.DATA_ERRORS, BinanceError) as exc:
                raise SystemExit(f"PAPER MODE · no confirmed WebSocket feed; REST {type(exc).__name__}") from None
            print("PAPER MODE · REST METUSDT; WebSocket unconfirmed",book)
            return
        with execution_mode.worker_lock(path), bot.database(path) as db:
            execution_mode.bind(db,mode)
            if mode.name == "paper":
                now = int(time.time())
                settings_store.init_runtime(db,now)
                settings_store.update(db,{"atr_mode":"SHADOW","flow_mode":"SHADOW"},
                                      actor="wickwatch",reason="forward-validation",now=now)
            stream = None
            execution = None
            if api:
                db.executescript(VENUE_SCHEMA)
                stream = AccountStream(mode,api,path,feed.changed)
                execution = BinanceExecution(mode,api,stream)
                try:
                    execution.account(db)
                except BinanceError as exc:
                    execution.block(db,"startup",int(time.time()),exc.code)
                threading.Thread(target=stream.run,daemon=True).start()
            threading.Thread(target=context_log.collect,args=(path,feed.stop,bot.market,mode.name),
                             daemon=True).start()
            threading.Thread(target=notify_loop,args=(path,bot.telegram_sender(mode.name),feed.stop,mode.name),
                             daemon=True).start()
            threading.Thread(target=shadow_signals.run,args=(path,feed.stop,SHADOW_SYMBOLS),
                             daemon=True).start()
            try:
                run(db,feed,execution,api)
            finally:
                if stream:
                    stream.stop.set()
    finally:
        feed.stop.set()


if __name__ == "__main__":
    main()
