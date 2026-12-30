import argparse
import json
import os
import socket
import sqlite3
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal as D, InvalidOperation
from http.client import HTTPException, HTTPSConnection, IncompleteRead
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import config
import execution_mode
import tracking
import watchlist
from paper import PaperExecution, migrate
import signal_queue
import reporting
import telegram_dashboard
import settings_menu
from market_data import book_quote, closed_bar, listed_ticks
from display import MENU, REASONS, UNHEALTHY, asset_block, range_text, status_text, telegram_alert
from strategy import Bar, DAY, Decision, Quote, STEP, WEEK, WITA, evaluate, monday


HOST = "fapi.binance.com"
_dns_cache = None
_resume_at = 0
_dns_lock = threading.Lock()
paper = PaperExecution()


class TemporaryServerError(HTTPException):
    pass


def resolve_binance(resolver):
    url = f"https://{resolver}?name={HOST}&type=A"
    with urlopen(Request(url, headers={"Accept": "application/dns-json"}), timeout=6) as response:
        answer = json.load(response)
    if not isinstance(answer, dict) or answer.get("Status") != 0:
        raise OSError("Resolusi DNS Binance gagal")
    rows = [r for r in answer.get("Answer", [])
            if r["type"] == 1 and IPv4Address(r["data"]).is_global]
    if rows:
        ttl = min(60, min(int(r["TTL"]) for r in rows))
        return [r["data"] for r in rows], time.monotonic() + ttl
    raise OSError("Tidak ada alamat publik Binance")


def addresses_for_market():
    global _dns_cache
    if time.monotonic() < _resume_at:
        raise HTTPException("Binance cooldown")
    if not _dns_cache or time.monotonic() >= _dns_cache[1]:
        try:
            _dns_cache = resolve_binance("dns.google/resolve")
        except (OSError, HTTPException, ValueError, LookupError, TypeError) as exc:
            if isinstance(getattr(exc, "reason", exc), ssl.SSLCertVerificationError):
                raise
            _dns_cache = resolve_binance("cloudflare-dns.com/dns-query")

    return list(_dns_cache[0])


def market(path, **params):
    global _dns_cache
    target = "/fapi/" + path + "?" + urlencode(params)
    with _dns_lock:
        addresses = addresses_for_market()
    for attempt in range(3):
        if time.monotonic() < _resume_at:
            raise HTTPException("Binance cooldown")
        try:
            return resolved_get(addresses[0], target)
        except (ConnectionError, TimeoutError, IncompleteRead, TemporaryServerError) as exc:
            print(f"{path} {type(exc).__name__} attempt={attempt + 1}", file=sys.stderr)
            addresses.append(addresses.pop(0))
            if attempt == 2:
                _dns_cache = None
                raise
            time.sleep(0.5 * 2**attempt)


def check_status(response):
    global _resume_at
    status = response.status
    if status == 200:
        return
    retry = (response.getheader("Retry-After") or "").strip()
    if status in (418, 429) or (status == 503 and retry):
        delay = int(retry) if retry.isdecimal() else (900 if status == 418 else 60)
        _resume_at = max(_resume_at, time.monotonic() + max(1, delay))
        print(f"Binance HTTP {status} cooldown={delay}s", file=sys.stderr)
    elif 500 <= status < 600:
        raise TemporaryServerError(f"Binance HTTP {status}")
    raise HTTPException(f"Binance HTTP {status}")


def resolved_get(address, target):
    # Change only the TCP destination. SNI, certificate and HTTP Host use HOST.
    context = ssl.create_default_context()
    conn = HTTPSConnection(HOST, timeout=6, context=context)
    try:
        with socket.create_connection((address, 443), timeout=6) as raw:
            conn.sock = context.wrap_socket(raw, server_hostname=HOST)
            conn.request("GET", target)
            with conn.getresponse() as response:
                check_status(response)
                return json.load(response, parse_float=D)
    finally:
        conn.close()


def ticks():
    return listed_ticks(market("v1/exchangeInfo")["symbols"])


def history(symbol, now, cache=None):
    start, end = monday(now) - WEEK, now // STEP * STEP
    bars = []
    if cache is not None and symbol in cache:
        saved = cache[symbol]
        # Refresh the full window daily. Recheck the latest closed bar on every poll.
        if saved[-1].end // DAY == end // DAY and saved[-1].end <= end:
            bars = saved[:-1]
            start = saved[-1].end - STEP
    while start < end:
        stop = min(end, start + 1000 * STEP)
        rows = market("v1/klines", symbol=symbol, interval="15m", limit=(stop - start) // STEP,
                      startTime=start * 1000, endTime=stop * 1000 - 1)
        for row in rows:
            if row[6] >= end * 1000:
                continue
            bars.append(closed_bar(row))
        start = stop
    if cache is not None:
        expected = range(monday(now) - WEEK + STEP, end + 1, STEP)
        if len(bars) == len(expected) and all(
                b.end == t and 0 < b.low <= b.close <= b.high for b, t in zip(bars, expected)):
            cache[symbol] = bars
        else:
            cache.pop(symbol, None)
    return bars


class Rejected(Exception):
    def __init__(self, response):
        self.code = response.get("error_code")
        self.delay = int(response.get("parameters", {}).get("retry_after", 30))
        super().__init__("Telegram rejected request")


def telegram_call(token, method, *, photo=None, **fields):
    headers = {}
    data = urlencode(fields).encode()
    if photo is not None:
        from uuid import uuid4
        boundary = uuid4().hex
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k,v in fields.items()]
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; '
                      'filename="wickwatch.png"\r\nContent-Type: image/png\r\n\r\n').encode())
        parts.extend((photo,f"\r\n--{boundary}--\r\n".encode()))
        data = b"".join(parts)
    request = Request(f"https://api.telegram.org/bot{token}/{method}",data=data,headers=headers)
    try:
        with urlopen(request, timeout=fields.get("timeout", 0) + 10) as response:
            data = json.load(response)
    except HTTPError as exc:
        if not 400 <= exc.code < 500:
            raise
        data = json.load(exc)
    if data.get("ok") is False and 400 <= data.get("error_code", 0) < 500:
        raise Rejected(data)
    if data.get("ok") is not True:
        raise ValueError("Telegram rejected request")
    return data["result"]


def telegram_sender(mode="paper"):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        raise SystemExit("Mode Telegram memerlukan TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID.")

    def send(message):
        options = {}
        if isinstance(message,settings_menu.View):
            options["reply_markup"] = json.dumps({"inline_keyboard":message.buttons})
        if isinstance(message,telegram_dashboard.Card):
            try:
                result = telegram_call(token,"sendPhoto",chat_id=chat,caption=message.caption,
                                       photo=message.photo,**options)
            except Rejected as exc:
                if exc.code not in (400,413,415):
                    raise
            else:
                return telegram_message_id(result)
        if message.startswith("[") and "\nhttps://www.binance.com/en/futures/" in message:
            chart = message.rsplit("\n", 1)[1]
            message = telegram_alert(message,mode)
            options["reply_markup"] = json.dumps({"inline_keyboard": [
                [{"text": "Chart Binance", "url": chart}],
                [{"text": "Dashboard", "callback_data": "ui:dashboard"},
                 {"text": "Menu", "callback_data": "ui:menu"}],
            ]})
        if message == MENU:
            options["reply_markup"] = json.dumps({
                "keyboard": [["/menu", "/status", "/range"], ["/met", "/hype", "/sol"]],
                "resize_keyboard": True,
            })
        label = f"{mode.upper()} MODE"
        if mode != "paper":
            message = message.replace("PAPER MODE",label)
        if label not in message:
            message = f"<b>{label}</b>\n" + message
        result = telegram_call(token, "sendMessage", chat_id=chat, text=message,
                               parse_mode="HTML", disable_web_page_preview="true", **options)
        return telegram_message_id(result)
    return send


def telegram_message_id(result):
    message_id = result["message_id"]
    if not isinstance(message_id, int) or message_id <= 0:
        raise ValueError("Missing Telegram message ID")
    return message_id


ASSET_COMMANDS = {s.removesuffix("USDT").lower(): s for s in config.SYMBOLS}
COMMANDS = {
    "start": "Mulai dan lihat menu WickWatch",
    "help": "Daftar perintah",
    "status": "Evaluasi terakhir semua aset",
    "range": "Low, midpoint, dan high Senin UTC",
    "ping": "Cek respons bot",
    **{key: f"Evaluasi terakhir {symbol}" for key, symbol in ASSET_COMMANDS.items()},
    "coins": "Watchlist dan status data",
    "add": "Tambah aset, misalnya /add BTC",
    "remove": "Hapus aset, misalnya /remove BTC",
    "coin": "Detail aset, misalnya /coin BTC",
    "paper": "Saldo dan posisi simulasi",
    "stats": "Performa simulasi (/stats 7d, 30d, all)",
    "trades": "10 trade terakhir",
    "trade": "Detail trade berdasarkan ID",
    "positions": "Posisi paper terbuka",
    "risk": "Konfigurasi risiko paper",
    "pause": "Jeda entry paper baru",
    "resume": "Lanjutkan entry paper",
    "health": "Status feed, executor dan antrean",
    "setting": "Pengaturan simulasi PAPER",
    "menu": "Dashboard dan menu WickWatch",
}


def register_commands(token, chat):
    commands = [{"command": k, "description": v} for k, v in COMMANDS.items()]
    telegram_call(token, "setMyCommands", commands=json.dumps(commands),
                  scope=json.dumps({"type": "chat", "chat_id": int(chat)}))


def command_reply(db, now, command, argument=""):
    if command in ("menu","positions"):
        return telegram_dashboard.show(db,now,command)
    if command == "setting":
        return settings_menu.show(db,now,argument)
    if command in ("paper", "stats", "trades", "trade", "positions", "risk", "pause", "resume", "health"):
        return reporting.reply(db, now, command, argument)
    if command == "ping":
        return f"🟢 <b>WickWatch aktif</b>  ·  {datetime.fromtimestamp(now, WITA):%H:%M:%S} WITA\n/status untuk cek data pasar"
    if command == "status":
        return status_text(db, now)
    if command == "coins":
        return watchlist.coins(db)
    if command in ("add", "remove", "coin") and not argument:
        return f"Contoh /{command} BTC"
    if command == "add":
        try:
            return watchlist.add(db, argument, ticks)
        except DATA_ERRORS:
            return "Validasi Binance gagal. Watchlist tidak berubah. Coba lagi nanti."
    if command in ASSET_COMMANDS or command in ("coin", "remove"):
        symbol = watchlist.match(ASSET_COMMANDS.get(command, argument), watchlist.members(db))
        if not symbol:
            return "Aset tidak aktif. Lihat /coins."
        if command == "remove":
            return watchlist.remove(db, symbol)
        return status_text(db, now, (symbol,))
    if command == "range":
        return range_text(db, now)
    if command in ("start", "help"):
        return MENU
    return "Perintah tidak dikenal. Ketik /help untuk melihat menu."


def poll_status(db, token, chat, send, offset):
    updates = telegram_call(token, "getUpdates", offset=offset, timeout=25,
                            allowed_updates='["message","callback_query"]')
    for update in updates:
        offset = update["update_id"] + 1
        callback = update.get("callback_query")
        msg = callback.get("message", {}) if callback else update.get("message", {})
        source = msg.get("chat", {})
        text = msg.get("text", "").strip()
        now = int(time.time())
        if callback:
            actor = callback.get("from", {})
            command = callback.get("data")
            if (source.get("type") == "private" and str(source.get("id")) == chat
                    and str(actor.get("id")) == chat and isinstance(command,str)
                    and (command in ("paper","stats") or command.startswith(("cfg:","ui:")))):
                telegram_call(token, "answerCallbackQuery", callback_query_id=callback["id"])
                if command=="ui:noop":
                    continue
                key = f"status:{update['update_id']}"
                if not db.execute("SELECT 1 FROM deliveries WHERE id=?",(key,)).fetchone():
                    if command.startswith("cfg:"):
                        message = settings_menu.show(db,now,command[4:],actor=chat)
                    elif command.startswith("ui:"):
                        message = telegram_dashboard.show(db,now,command[3:])
                    else:
                        message = command_reply(db,now,command)
                    send_command_reply(db,key,message,send)
            continue
        if (source.get("type") == "private" and str(source.get("id")) == chat
                and str(msg.get("from", {}).get("id")) == chat
                and text.startswith("/")
                and -5 <= now - msg.get("date", 0) <= 120):
            key = f"status:{update['update_id']}"
            if db.execute("SELECT 1 FROM deliveries WHERE id=?", (key,)).fetchone():
                continue
            parts = text.split(maxsplit=1)
            command = parts[0][1:].split("@")[0].lower()
            send_command_reply(db, key, command_reply(db, now, command, *parts[1:]), send)
    return offset


def send_command_reply(db, key, reply, send):
    if isinstance(reply, settings_menu.View):
        return deliver(db,key,reply,send)
    chunks = [""]
    for line in reply.splitlines(keepends=True):
        if len(chunks[-1]) + len(line) > 3500:
            chunks.append("")
        chunks[-1] += line
    for index, chunk in enumerate(chunks):
        deliver(db, key if index == 0 else f"{key}:{index}", chunk, send)


def listen_status(send, path="telegram.sqlite"):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    chat = os.environ["TELEGRAM_CHAT_ID"].strip()
    db = sqlite3.connect(path, timeout=10)
    offset = 0
    menu_at = 0
    while True:
        if time.monotonic() >= menu_at:
            try:
                register_commands(token, chat)
                menu_at = float("inf")
            except Exception as exc:
                print("Telegram menu unavailable", type(exc).__name__, file=sys.stderr)
                menu_at = time.monotonic() + 300
        try:
            offset = poll_status(db, token, chat, send, offset)
        except Exception as exc:
            # Telegram transport errors can include the bot token in the URL.
            print("Telegram polling unavailable", type(exc).__name__, file=sys.stderr)
            time.sleep(15)


def database(path):
    db = sqlite3.connect(path, timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS deliveries(
          id TEXT PRIMARY KEY, status TEXT, message_id TEXT);
        CREATE TABLE IF NOT EXISTS ranges(
          symbol TEXT, week INTEGER, low TEXT, high TEXT, mid TEXT,
          previous_low TEXT, previous_high TEXT, PRIMARY KEY(symbol, week));
        CREATE TABLE IF NOT EXISTS decisions(
          symbol TEXT, evaluated_at INTEGER, code TEXT, last_price TEXT);
    """ + tracking.SCHEMA + watchlist.SCHEMA + signal_queue.SCHEMA)
    import settings_store
    import atr_guard
    import context_log
    db.executescript(settings_store.SCHEMA + atr_guard.SCHEMA + context_log.SCHEMA)
    watchlist.seed(db)
    migrate(db)
    return db


def deliver(db, key, message, send, reserve=None, alert=None, accepted=None):
    # Commit before I/O. Even a timeout after Telegram accepted must not resend.
    with db:
        inserted = db.execute("INSERT OR IGNORE INTO deliveries VALUES (?, 'PENDING', NULL)",
                              (key,)).rowcount
        if alert:
            symbol, now, direction, confirmed = alert
            if not inserted:
                retried = db.execute(
                    "UPDATE deliveries SET status='PENDING' WHERE id=? AND status='FAILED' "
                    "AND id IN (SELECT id FROM alert_info WHERE attempts<2 AND retry_at<=? "
                    "AND direction=? AND confirmed=?)", (key, now, direction, confirmed)).rowcount
                if not retried:
                    waiting = db.execute(
                        "SELECT 1 FROM alert_info JOIN deliveries USING(id) WHERE id=? "
                        "AND status='FAILED' AND attempts<2 AND direction=? AND confirmed=?",
                        (key, direction, confirmed)).fetchone()
                    return "FAILED" if waiting else "DUPLICATE"
            db.execute("INSERT INTO alert_info VALUES (?,?,?,?,?,1,0) "
                       "ON CONFLICT(id) DO UPDATE SET stamp=excluded.stamp,attempts=attempts+1",
                       (key, symbol, now, direction, confirmed))
        elif not inserted:
            return "DUPLICATE"
        if reserve is not None:
            reserve()
    try:
        message_id = send(message)
        status = "SENT" if message_id is not None else "DRY_RUN"
    except Rejected as exc:
        status, message_id = "FAILED", None
        if alert:
            with db:
                db.execute("UPDATE alert_info SET retry_at=? WHERE id=?",
                           (now + max(30, exc.delay), key))
    except Exception:
        # Transport exceptions may contain the bot token.
        status, message_id = "UNKNOWN", None
        print(f"{key} DELIVERY_UNKNOWN", file=sys.stderr)
    with db:
        db.execute("UPDATE deliveries SET status=?, message_id=? WHERE id=?",
                   (status, message_id, key))
        if status == "SENT" and accepted:
            accepted()
        if alert and status in ("FAILED", "UNKNOWN"):
            db.execute("UPDATE watches SET phase=? WHERE symbol=? AND week=?",
                       (status, symbol, monday(now)))
    return status


def record(db, symbol, now, decision, last, send, *, bars=(), summary=False, execution=None):
    week = monday(now)
    code = decision.code
    if decision.levels:
        with db:
            db.execute("INSERT OR IGNORE INTO ranges VALUES (?,?,?,?,?,?,?)",
                       (symbol, week, *map(str, decision.levels)))
        saved = db.execute("SELECT low,high,mid,previous_low,previous_high FROM ranges "
                           "WHERE symbol=? AND week=?", (symbol, week)).fetchone()
        if tuple(map(D, saved)) != decision.levels:
            code = "RANGE_CHANGED"
    if not summary and code not in UNHEALTHY:
        if isinstance(execution, signal_queue.SignalPublisher) and decision.message and code == decision.code:
            with db:
                if not signal_queue.publish(db, f"{symbol}:{week}", symbol, now, decision):
                    code = "DUPLICATE"
                db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (symbol, now, code, last))
            return code
        def notify(key, text, reserve):
            alert = None
            if key == f"{symbol}:{week}":
                alert = (symbol, now, decision.code, decision.setup.confirmed)
            accepted = None
            if alert and execution:
                if isinstance(execution, signal_queue.SignalPublisher):
                    accepted = lambda: execution.accept(db, key, symbol, max(now, int(time.time())),
                                                        decision, evaluated_at=now)
                else:
                    accepted = lambda: execution.accept(db, key, symbol, max(now, int(time.time())), decision)
            return deliver(db, key, text, send, reserve, alert, accepted)

        code = tracking.progress(db, symbol, now, decision, bars, notify,
                                 paper_mode=execution is not None)
    with db:
        db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (symbol, now, code, last))
    return code


DATA_ERRORS = (OSError, HTTPException, ValueError, TypeError, LookupError, InvalidOperation)


def daily_summary(db, send):
    now = int(time.time())
    local = datetime.fromtimestamp(now, WITA)
    key = f"daily:{local.date()}"
    if db.execute("SELECT 1 FROM deliveries WHERE id=?", (key,)).fetchone():
        return
    lines = [f"Monday CRT | {local:%Y-%m-%d %H:%M} WITA" if send is print else
             f"☀️ <b>Ringkasan harian</b>  ·  {local:%d/%m %H:%M} WITA\nHarga terakhir · USDT"]
    members = watchlist.members(db)
    since = now-DAY
    signals = db.execute("SELECT COUNT(*) FROM paper_signals WHERE sent_at>=?",(since,)).fetchone()[0]
    fills = db.execute("SELECT COUNT(*) FROM paper_trades WHERE filled_at>=?",(since,)).fetchone()[0]
    setups = db.execute("SELECT COUNT(*) FROM crt_shadow WHERE policy='multi' AND first_seen>=?",(since,)).fetchone()[0]
    skips = db.execute("SELECT reason,COUNT(DISTINCT id) n FROM entry_rejections WHERE stamp>=? "
                       "GROUP BY reason ORDER BY n DESC,reason LIMIT 5",(since,)).fetchall()
    health = signal_queue.get(db,"health",{})
    age = now-health["last_quote"] if health.get("last_quote") else None
    lines += [f"Aset {len(members)} · Setup {setups} · Sinyal {signals} · Fill {fills}",
              "Skip " + (", ".join(f"{reason} {n}" for reason,n in skips) or "—"),
              f"Worker {'aktif' if now-health.get('worker',0)<=30 else 'stale'}"
              f" · Umur quote {str(age)+'s' if age is not None else '—'}"]
    prices = {}
    for symbol, generation in members.items():
        try:
            ticker = market("v2/ticker/price", symbol=symbol)
            if -1 <= int(time.time()) - ticker["time"] // 1000 <= config.QUOTE_MAX_SECONDS:
                prices[generation] = str(D(ticker["price"]))
        except DATA_ERRORS:
            continue
    for symbol, generation in members.items():
        row = db.execute("SELECT code,evaluated_at FROM decisions WHERE symbol=? "
                         "ORDER BY rowid DESC LIMIT 1", (symbol,)).fetchone()
        pending = db.execute("SELECT pending FROM watchlist WHERE generation=?", (generation,)).fetchone()
        code = row[0] if row and (not pending or not pending[0] or row[0] in UNHEALTHY) else "DATA_PENDING"
        last = prices.get(generation)
        stale = bool(row and now - row[1] > STEP + 120)
        ok = last and code not in UNHEALTHY and code != "DATA_PENDING" and not stale
        health = "Data lengkap" if ok else "Data bermasalah"
        if send is print:
            lines.append(f"{symbol} | {last or 'N/A'} | {code} | {health}")
        else:
            lines.append(asset_block(db, symbol, code, last, now, stale) + f"\n<i>{health}</i>")
    if datetime.fromtimestamp(time.time(), WITA).date() == local.date():
        deliver(db, key, "\n\n".join(lines), send)


def live_bar(symbol, now):
    start = now // STEP * STEP
    row = market("v1/klines", symbol=symbol, interval="15m", startTime=start*1000, limit=1)[0]
    bar = Bar(start + STEP, *map(D, row[2:5]))
    if row[0] != start*1000 or not 0 < bar.low <= bar.close <= bar.high:
        raise ValueError("Invalid veto candle")
    return bar


def assess(symbol, tick, cache, *, structure_only=False):
    server = market("v1/time")["serverTime"] // 1000
    if abs(server - int(time.time())) > 5:
        return server, [], Decision("CLOCK_SKEW"), None
    bars = cache.get(symbol)
    if not bars or bars[-1].end != server // STEP * STEP:
        bars = history(symbol, server, cache)
    if structure_only:
        return server,bars,evaluate(symbol,server,bars,None,tick),None
    book = market("v1/ticker/bookTicker", symbol=symbol)
    quote = book_quote(book)
    now = market("v1/time")["serverTime"] // 1000
    if abs(now - int(time.time())) > 5:
        return server, [], Decision("CLOCK_SKEW"), None
    decision = evaluate(symbol, now, bars, quote, tick)
    if decision.message or decision.code in ("WAIT_ENTRY_BAND", "WIDE_SPREAD", "LOW_RR_QUOTE"):
        veto = live_bar(symbol, now)
        current = market("v1/time")["serverTime"] // 1000
        if abs(current - int(time.time())) > 5:
            return now, bars, Decision("CLOCK_SKEW"), None
        if current // STEP != now // STEP:
            return current, bars, Decision("DATA_GAP"), None
        decision = evaluate(symbol, max(now, current), bars, quote, tick, live=veto)
        now = max(now, current)
    return now, bars, decision, quote


def advance_paper(db, symbol, now, decision, bars, quote, send, live=None):
    from html import escape
    for key, event, note in paper.advance(db, symbol, now, decision, bars, quote, live):
        title = {"TP1": "🎯 TP1", "TP2": "🎯 TP2", "SL": "🛑 SL", "FILLED": "🧾 PAPER FILLED",
                 "MISSED": "🚫 EXPIRED", "CANCELLED": "🚫 INVALIDATED",
                 "UNVERIFIED": "⚠️ UNVERIFIED"}[event]
        detail = reporting.trade_detail(db, key)
        text = f"<b>{title} · {escape(symbol)}</b>\n{escape(note)}\n\n{detail}"
        deliver(db, f"paper:{key}:{event}", text, send)


INVALID_ENTRY = {"TP1_TOUCHED","PRE_ENTRY_SL","LOST_BOUNDARY","RETEST_EXPIRED",
                 "RETEST_LATE","MONDAY_WITA","RANGE_UNLOCKED"}


def run_symbol(db, send, symbol, generation, cache, sizes, split=False):
    if not watchlist.active(db, symbol, generation):
        return "REMOVED"
    paper_live = None
    try:
        contracts = sizes()
        if symbol not in contracts and not cache and sizes is not ticks:
            contracts = ticks()
        now, bars, decision, quote = (assess(symbol,contracts[symbol],cache,structure_only=True)
                                      if split else assess(symbol,contracts[symbol],cache))
        if not split and quote and db.execute("SELECT 1 FROM paper_trades JOIN paper_signals USING(id) "
                                "WHERE symbol=? AND status='OPEN'", (symbol,)).fetchone():
            paper_live = live_bar(symbol, now)
    except DATA_ERRORS as exc:
        print(symbol, "DATA_ERROR", type(exc).__name__, file=sys.stderr)
        now, bars, decision, quote = int(time.time()), [], Decision("DATA_ERROR"), None
    with watchlist.lock(symbol):
        row = db.execute("SELECT bootstrap FROM watchlist WHERE symbol=? AND generation=?",
                         (symbol, generation)).fetchone()
        if not row:
            return "REMOVED"
        last = str(bars[-1].close) if bars else None
        if decision.message and (int(time.time()) - now > 5 or int(time.time()) // STEP > now // STEP):
            decision = Decision("STALE_QUOTE")
        if decision.setup:
            confirmed = decision.setup.confirmed
            if decision.code == "PRE_ENTRY_SL":
                with db:
                    db.execute("INSERT OR IGNORE INTO pre_entry_veto VALUES (?,?)", (symbol, confirmed))
            if decision.message and db.execute(
                    "SELECT 1 FROM pre_entry_veto WHERE symbol=? AND confirmed=?", (symbol, confirmed)
            ).fetchone():
                decision = Decision("PRE_ENTRY_SL", decision.levels, setup=decision.setup)
        if split:
            with db:
                if bars:
                    signal_queue.observe_crt(db,symbol,now,bars,None,contracts[symbol],baseline=decision)
                signal_queue.candidate(db,f"{symbol}:{monday(now)}",symbol,now,decision,INVALID_ENTRY)
                signal_queue.validation_event(db,symbol,now,decision,INVALID_ENTRY)
        elif send is not print:
            advance_paper(db, symbol, now, decision, bars, quote, send, paper_live)
        if decision.message and int(time.time()) - now > 5:
            decision = Decision("STALE_QUOTE")
        if split and decision.message:
            decision = Decision("WAIT_EXECUTABLE",decision.levels,setup=decision.setup)
        code = record(db, symbol, now, decision, last, send, bars=bars, execution=paper,summary=split)
        pending = code in UNHEALTHY
        prefix = f"{symbol}:{monday(now)}"
        already_notified = db.execute("SELECT 1 FROM deliveries WHERE id IN (?,?) AND status='SENT'",
                                      (prefix + ":setup", prefix + ":waiting")).fetchone()
        if (row[0] and code not in ("LONG", "SHORT", "UNKNOWN", "FAILED")
                and not (code in ("WAIT_RETEST", "WAIT_ENTRY_BAND", "WIDE_SPREAD", "LOW_RR_QUOTE")
                         and already_notified)):
            label = "DATA PENDING" if pending else "Aktif"
            deliver(db, f"bootstrap:{generation}:{label}",
                    f"<b>{symbol} · {label}</b>\n{code} · {REASONS.get(code, code)}", send)
        with db:
            db.execute("UPDATE watchlist SET bootstrap=?,pending=? WHERE generation=?",
                       (int(row[0] and pending), int(pending), generation))
        return code


def cycle(db, send, summary=False, once=False, *, symbols=None, cache=None):
    if summary:
        daily_summary(db, send)
        return []
    if cache is None:
        cache = {}
    failed = []
    contracts = contract_cache()
    for symbol, generation in watchlist.members(db).items():
        if symbols is not None and symbol not in symbols:
            continue
        code = run_symbol(db, send, symbol, generation, cache, contracts)
        if code in UNHEALTHY:
            failed.append(symbol)
        if once and code not in ("LONG", "SHORT"):
            print(f"{symbol} SKIP | {code}")
    return failed


def contract_cache():
    lock = threading.Lock()
    expires, values = 0, {}

    def get():
        nonlocal expires, values
        with lock:
            if time.monotonic() >= expires:
                values = ticks()
                expires = time.monotonic() + 60
            return values
    return get


def replay(path):
    from replay_insights import context, walk_forward

    for case in json.loads(Path(path).read_text(encoding="utf-8"), parse_float=D):
        start = datetime.fromisoformat(case["start"])
        if start.tzinfo is None:
            raise ValueError("Replay memerlukan offset UTC")
        end = int(start.timestamp())
        bars = []
        for count, high, low, close in case["bars"]:
            for _ in range(count):
                end += STEP
                bars.append(Bar(end, D(high), D(low), D(close)))
        symbol = case["symbol"]
        quote = Quote(D(case["bid"]), D(case["ask"]), end)
        result = evaluate(symbol, end, bars, quote, D(case["tick"]))
        print(result.message or f"{symbol} SKIP | {result.code}")
        print(f"{symbol} | REPLAY ONLY | {context(bars)}")
        print(f"{symbol} | {walk_forward(bars)}")


def summary_due(now, day):
    local = datetime.fromtimestamp(now, WITA)
    return (local.hour, local.minute) >= (9, 25) and day != local.date()


def next_check(now, code, failures):
    next_close = (now // STEP + 1) * STEP + 6
    if code in UNHEALTHY:
        return min(next_close, now + min(300, 30 * 2**min(failures, 4)))
    if code in ("WAIT_ENTRY_BAND", "WIDE_SPREAD", "LOW_RR_QUOTE", "FAILED", "PAPER_TRACKING"):
        return min(next_close, now + config.QUOTE_INTERVAL)
    return next_close


def with_connection(path, func, *args):
    db = sqlite3.connect(path, timeout=10)
    try:
        return func(db, *args)
    finally:
        db.close()


def monitor(db, send, split=False):
    path = db.execute("PRAGMA database_list").fetchone()[2]
    cache, due, running, failures = {}, {}, {}, {}
    sizes = contract_cache()
    day = summary = None
    summary_retry = 0
    with ThreadPoolExecutor(max_workers=config.MAX_ASSETS + 1) as pool:
        while True:
            now = int(time.time())
            try:
                if summary is not None and summary.done():
                    if summary.exception() is not None:
                        print("Summary error", type(summary.exception()).__name__, file=sys.stderr)
                        day = None
                        summary_retry = now + 60
                    summary = None
                if summary is None and now >= summary_retry and summary_due(now, day):
                    day = datetime.fromtimestamp(now, WITA).date()
                    summary = pool.submit(with_connection, path, daily_summary, send)
                active = watchlist.members(db)
                for symbol, (generation, started, task) in list(running.items()):
                    if not task.done():
                        continue
                    del running[symbol]
                    if task.exception() is not None:
                        print(symbol, type(task.exception()).__name__, file=sys.stderr)
                        code = "DATA_ERROR"
                    else:
                        code = task.result()
                    if active.get(symbol) == generation:
                        if code not in UNHEALTHY and db.execute(
                            "SELECT 1 FROM paper_trades t JOIN paper_signals s USING(id) "
                            "WHERE s.symbol=? AND t.status IN ('OPEN','PENDING')", (symbol,)
                        ).fetchone():
                            code = "PAPER_TRACKING"
                        due[generation] = next_check(started, code, failures.get(generation, 0))
                        failures[generation] = failures.get(generation, 0) + 1 if code in UNHEALTHY else 0
                for old in set(cache) - set(active.values()):
                    cache.pop(old)
                    failures.pop(old, None)
                    due.pop(old, None)
                for symbol, generation in active.items():
                    if symbol in running or now < due.get(generation, 0):
                        continue
                    if time.monotonic() < _resume_at:
                        continue
                    task = pool.submit(with_connection, path, run_symbol, send, symbol, generation,
                                       cache.setdefault(generation, {}), sizes, *([True] if split else []))
                    running[symbol] = generation, now, task
            except sqlite3.OperationalError as exc:
                print("SQLite", type(exc).__name__, file=sys.stderr)
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", metavar="JSON")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--telegram", action="store_true")
    parser.add_argument("--split-paper", action="store_true")
    args = parser.parse_args()
    from risk import settings
    settings()
    if args.replay:
        if args.telegram or args.once:
            parser.error("Replay hanya offline")
        return replay(args.replay)
    if args.telegram and args.once:
        parser.error("Gunakan worker paper untuk mode Telegram, atau --once untuk dry run.")
    mode = execution_mode.load() if args.telegram else None
    if mode:
        execution_mode.verify_switch(mode.database)
    send = (telegram_sender() if mode.name=="paper" else telegram_sender(mode.name)) if mode else print
    db = database(mode.database if mode else "dry-run.sqlite")
    if mode:
        execution_mode.bind(db,mode)
    # Initialize persisted settings once (honors existing owner env; no history reset).
    if isinstance(db, sqlite3.Connection) and (not mode or mode.name == "paper"):
        import settings_store
        settings_store.init_runtime(db, int(time.time()))
    if args.once:
        return cycle(db, send, once=True)
    split = args.split_paper or args.telegram
    if split:
        with db:
            signal_queue.set_value(db,"mode","split")
    if args.telegram and os.environ["TELEGRAM_CHAT_ID"].strip().isdecimal():
        threading.Thread(target=listen_status, args=(send,mode.database), daemon=True).start()
    if split:
        monitor(db, send, split=True)
    else:
        monitor(db, send)


if __name__ == "__main__":
    main()
