import argparse
import json
import os
import socket
import sqlite3
import ssl
import sys
import threading
import time
from datetime import datetime
from decimal import Decimal as D, InvalidOperation
from http.client import HTTPException, HTTPSConnection, IncompleteRead
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import config
from strategy import Bar, DAY, Decision, Quote, STEP, WEEK, WITA, evaluate, monday


HOST = "fapi.binance.com"
_dns_cache = None
_resume_at = 0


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


def market(path, **params):
    global _dns_cache
    if time.monotonic() < _resume_at:
        raise HTTPException("Binance cooldown")
    target = "/fapi/" + path + "?" + urlencode(params)
    if not _dns_cache or time.monotonic() >= _dns_cache[1]:
        try:
            _dns_cache = resolve_binance("dns.google/resolve")
        except (OSError, HTTPException, ValueError, LookupError, TypeError) as exc:
            if isinstance(getattr(exc, "reason", exc), ssl.SSLCertVerificationError):
                raise
            _dns_cache = resolve_binance("cloudflare-dns.com/dns-query")

    addresses = _dns_cache[0]
    for attempt in range(3):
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
        _resume_at = time.monotonic() + max(1, delay)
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
    result = {}
    for item in market("v1/exchangeInfo")["symbols"]:
        if (item["symbol"] in config.SYMBOLS and item["contractType"] == "PERPETUAL"
                and item["status"] == "TRADING"):
            for rule in item["filters"]:
                if rule["filterType"] == "PRICE_FILTER":
                    result[item["symbol"]] = D(rule["tickSize"])
    return result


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
            if row[0] % (STEP * 1000) or row[6] + 1 != row[0] + STEP * 1000:
                raise ValueError("Invalid kline time")
            bars.append(Bar(row[0] // 1000 + STEP, *map(D, row[2:5])))
        start = stop
    if cache is not None:
        expected = range(monday(now) - WEEK + STEP, end + 1, STEP)
        if len(bars) == len(expected) and all(
                b.end == t and 0 < b.low <= b.close <= b.high for b, t in zip(bars, expected)):
            cache[symbol] = bars
        else:
            cache.pop(symbol, None)
    return bars


def telegram_call(token, method, **fields):
    request = Request(f"https://api.telegram.org/bot{token}/{method}",
                      data=urlencode(fields).encode())
    with urlopen(request, timeout=fields.get("timeout", 0) + 10) as response:
        data = json.load(response)
    if data.get("ok") is not True:
        raise ValueError("Telegram rejected request")
    return data["result"]


def telegram_sender():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        raise SystemExit("Mode Telegram memerlukan TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID.")

    def send(message):
        result = telegram_call(token, "sendMessage", chat_id=chat, text=message,
                               disable_web_page_preview="true")
        return result["message_id"]
    return send


ASSET_COMMANDS = {s.removesuffix("USDT").lower(): s for s in config.SYMBOLS}
COMMANDS = {
    "start": "Mulai dan lihat menu WickWatch",
    "help": "Daftar perintah",
    "status": "Evaluasi terakhir semua aset",
    "range": "Low, midpoint, dan high Senin UTC",
    "ping": "Cek respons bot",
    **{key: f"Evaluasi terakhir {symbol}" for key, symbol in ASSET_COMMANDS.items()},
}


def register_commands(token, chat):
    commands = [{"command": k, "description": v} for k, v in COMMANDS.items()]
    telegram_call(token, "setMyCommands", commands=json.dumps(commands),
                  scope=json.dumps({"type": "chat", "chat_id": int(chat)}))


def status_text(db, now, symbols=config.SYMBOLS):
    lines = [f"WickWatch | {datetime.fromtimestamp(now, WITA):%d/%m %H:%M} WITA",
             "Evaluasi terakhir (harga saat evaluasi)"]
    for symbol in symbols:
        row = db.execute("SELECT evaluated_at,code,last_price FROM decisions "
                         "WHERE symbol=? ORDER BY rowid DESC LIMIT 1", (symbol,)).fetchone()
        if row is None:
            lines.append(f"{symbol} | Belum ada data")
            continue
        stamp, code, price = row
        stale = " | DATA LAMA" if now - stamp > STEP + 120 else ""
        lines.append(f"{symbol} | {price or 'N/A'} | {code} | "
                     f"{datetime.fromtimestamp(stamp, WITA):%d/%m %H:%M}{stale}")
    return "\n".join(lines)


def command_reply(db, now, command):
    if command == "ping":
        return f"WickWatch aktif | {datetime.fromtimestamp(now, WITA):%H:%M:%S} WITA"
    if command == "status":
        return status_text(db, now)
    if command in ASSET_COMMANDS:
        return status_text(db, now, (ASSET_COMMANDS[command],))
    if command == "range":
        local = datetime.fromtimestamp(now, WITA)
        week = monday(now)
        if local.weekday() == 0 or now < week + DAY:
            return "Range Senin belum terkunci. Tunggu Selasa pukul 08.00 WITA."
        lines = ["Monday CRT | Low / Midpoint / High"]
        for symbol in config.SYMBOLS:
            row = db.execute("SELECT low,mid,high FROM ranges WHERE symbol=? AND week=?",
                             (symbol, week)).fetchone()
            lines.append(f"{symbol} | " + (" / ".join(row) if row else "Belum ada data"))
        return "\n".join(lines)
    if command in ("start", "help"):
        return "WickWatch | Monday CRT\n" + "\n".join(
            f"/{key} — {label}" for key, label in COMMANDS.items())
    return "Perintah tidak dikenal. Ketik /help untuk melihat menu."


def poll_status(db, token, chat, send, offset):
    updates = telegram_call(token, "getUpdates", offset=offset, timeout=25,
                            allowed_updates='["message"]')
    for update in updates:
        offset = update["update_id"] + 1
        msg = update.get("message", {})
        source = msg.get("chat", {})
        text = msg.get("text", "").strip()
        now = int(time.time())
        if (source.get("type") == "private" and str(source.get("id")) == chat
                and str(msg.get("from", {}).get("id")) == chat
                and text.startswith("/")
                and -5 <= now - msg.get("date", 0) <= 120):
            command = text.split()[0][1:].split("@")[0].lower()
            deliver(db, f"status:{update['update_id']}", command_reply(db, now, command), send)
    return offset


def listen_status(send):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    chat = os.environ["TELEGRAM_CHAT_ID"].strip()
    db = sqlite3.connect("telegram.sqlite", timeout=10)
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
    db.executescript("""
        CREATE TABLE IF NOT EXISTS deliveries(
          id TEXT PRIMARY KEY, status TEXT, message_id TEXT);
        CREATE TABLE IF NOT EXISTS ranges(
          symbol TEXT, week INTEGER, low TEXT, high TEXT, mid TEXT,
          previous_low TEXT, previous_high TEXT, PRIMARY KEY(symbol, week));
        CREATE TABLE IF NOT EXISTS decisions(
          symbol TEXT, evaluated_at INTEGER, code TEXT, last_price TEXT);
    """)
    return db


def deliver(db, key, message, send):
    # Commit before I/O. Even a timeout after Telegram accepted must not resend.
    with db:
        if not db.execute("INSERT OR IGNORE INTO deliveries VALUES (?, 'PENDING', NULL)",
                          (key,)).rowcount:
            return "DUPLICATE"
    try:
        message_id = send(message)
        status = "SENT" if message_id is not None else "DRY_RUN"
    except Exception:
        # Transport exceptions may contain the bot token.
        status, message_id = "UNKNOWN", None
        print(f"{key} DELIVERY_UNKNOWN", file=sys.stderr)
    with db:
        db.execute("UPDATE deliveries SET status=?, message_id=? WHERE id=?",
                   (status, message_id, key))
    return status


def record(db, symbol, now, decision, last, send):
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
    if decision.message and code == decision.code:
        status = deliver(db, f"{symbol}:{week}", decision.message, send)
        if status not in ("SENT", "DRY_RUN"):
            code = status
    with db:
        db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (symbol, now, code, last))
    return code


DATA_ERRORS = (OSError, HTTPException, ValueError, TypeError, LookupError, InvalidOperation)
UNHEALTHY = {"DATA_ERROR", "DATA_GAP", "STALE_QUOTE", "BAD_DATA", "RANGE_CHANGED", "CLOCK_SKEW"}


def cycle(db, send, summary=False, once=False, *, symbols=None, cache=None):
    failed = []
    started = int(time.time())
    local = datetime.fromtimestamp(started, WITA)
    lines = [f"Monday CRT | {local:%Y-%m-%d %H:%M} WITA"]
    try:
        sizes = ticks()
        server = market("v1/time")["serverTime"] // 1000
        clock_ok = abs(server - int(time.time())) <= 5
    except DATA_ERRORS as exc:
        print("Binance", type(exc).__name__, str(exc)[:200], file=sys.stderr)
        sizes, clock_ok = {}, False
    if symbols is None:
        symbols = config.SYMBOLS
    for symbol in symbols:
        now = int(time.time())
        last = None
        decision = Decision("DATA_ERROR")
        try:
            if symbol not in sizes:
                decision = Decision("DATA_ERROR")
            elif not clock_ok:
                decision = Decision("CLOCK_SKEW")
            else:
                bars = history(symbol, server, cache)
                if bars:
                    last = str(bars[-1].close)
                book = market("v1/ticker/bookTicker", symbol=symbol)
                quote = Quote(D(book["bidPrice"]), D(book["askPrice"]), book["time"] // 1000)
                server = market("v1/time")["serverTime"] // 1000
                if abs(server - int(time.time())) > 5:
                    decision = Decision("CLOCK_SKEW")
                else:
                    now = server
                    decision = evaluate(symbol, now, bars, quote, sizes[symbol])
        except DATA_ERRORS as exc:
            print(symbol, "DATA_ERROR", type(exc).__name__, file=sys.stderr)
        if summary:
            try:
                ticker = market("v2/ticker/price", symbol=symbol)
                ticker_now = market("v1/time")["serverTime"] // 1000
                if 0 <= ticker_now - ticker["time"] // 1000 <= config.QUOTE_MAX_SECONDS:
                    last = str(D(ticker["price"]))
                else:
                    last = None
            except DATA_ERRORS:
                last = None
            if decision.message:
                prior = db.execute(
                    "SELECT status FROM deliveries WHERE id=?",
                    (f"{symbol}:{monday(now)}",)
                ).fetchone()
                reason = f"ALERT_{prior[0]}" if prior else "SUMMARY_ONLY"
                decision = Decision(reason, decision.levels)
        code = record(db, symbol, now, decision, last, send)
        if code in UNHEALTHY and code != "RANGE_CHANGED":
            failed.append(symbol)
        health = "OK" if code not in UNHEALTHY and last else "BERMASALAH"
        lines.append(f"{symbol} | Harga: {last or 'N/A'} | {code} | Data: {health}")
        if once and code not in ("LONG", "SHORT"):
            print(f"{symbol} SKIP | {code}")
    if summary:
        deliver(db, f"daily:{local.date()}", "\n".join(lines), send)
    return failed


def replay(path):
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


def summary_due(now, day):
    local = datetime.fromtimestamp(now, WITA)
    return local.hour == 9 and local.minute == 25 and day != local.date()


def monitor(db, send):
    cache = {}
    slot = day = None
    pending = []
    retry_at = 0
    while True:
        now = int(time.time())
        current = now // STEP
        if current != slot:
            slot, pending, attempt, retry_at = current, config.SYMBOLS, 0, 0
        try:
            if summary_due(now, day):
                cycle(db, send, summary=True, cache=cache)
                day = datetime.fromtimestamp(now, WITA).date()
            elif pending and now % STEP >= 6 and time.monotonic() >= retry_at:
                pending = cycle(db, send, symbols=pending, cache=cache)
                if pending:
                    print(f"{datetime.now(WITA).isoformat()} data unavailable: {','.join(pending)}",
                          file=sys.stderr)
                    if attempt >= 2:
                        pending = []
                    else:
                        retry_at = max(_resume_at, time.monotonic() + (30, 90)[attempt])
                        attempt += 1
        except sqlite3.OperationalError as exc:
            print(f"SQLite {exc}. Retry in 15s", file=sys.stderr)
            time.sleep(15)
            continue
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", metavar="JSON")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--telegram", action="store_true")
    args = parser.parse_args()
    if args.replay:
        if args.telegram or args.once:
            parser.error("Replay hanya offline")
        return replay(args.replay)
    send = telegram_sender() if args.telegram else print
    db = database("telegram.sqlite" if args.telegram else "dry-run.sqlite")
    if args.once:
        return cycle(db, send, once=True)
    if args.telegram and os.environ["TELEGRAM_CHAT_ID"].strip().isdecimal():
        threading.Thread(target=listen_status, args=(send,), daemon=True).start()
    monitor(db, send)


if __name__ == "__main__":
    main()
