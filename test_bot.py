from datetime import datetime
from decimal import Decimal as D
from unittest.mock import Mock
from urllib.error import URLError
from urllib.parse import parse_qs

import pytest

import bot
from strategy import Bar, Quote, STEP, DAY, WEEK, evaluate

MON = int(datetime.fromisoformat("2026-12-14T00:00:00+00:00").timestamp())
TICK = D("0.01")


def add(bars, n, high, low, close):
    end = bars[-1].end if bars else MON - WEEK
    for _ in range(n):
        end += STEP
        bars.append(Bar(end, D(high), D(low), D(close)))
    return bars


def setup(short=False, previous=120, delay=0):
    bars = add([], 672, previous, 90, 100)
    add(bars, 96, 110, 100, 105)
    if short:
        add(bars, 16, 111, 108, 109)
        return add(bars, 1, 110, 109, "109.9")
    add(bars, 16, 102, 99, 101)
    add(bars, delay, 102, 101, 101)
    return add(bars, 1, 101, 100, "100.1")


def check(bars, bid="99.98", ask="100.10", now=None, age=0):
    now = now or bars[-1].end
    return evaluate("SOLUSDT", now, bars, Quote(D(bid), D(ask), now - age), TICK)


def test_long_short_and_quote_side():
    long = check(setup())
    assert long.code == "LONG" and "SL: 98.99" in long.message and "8.92R" in long.message
    short = check(setup(True), "109.90", "110.01")
    assert short.code == "SHORT" and "SL: 111.01" in short.message
    assert check(setup(), "100.10", "100.31").code == "WAIT_ENTRY_BAND"
    assert check(setup(True), "109.66", "109.90").code == "WAIT_ENTRY_BAND"


def test_lock_and_local_monday():
    bars = setup()
    assert check(bars, now=MON + 3600).code == "MONDAY_WITA"
    assert check(bars, now=MON + DAY - 1).code == "RANGE_UNLOCKED"
    assert check(bars, now=MON + DAY).levels.mid == 105
    add(bars, 1344 - len(bars), 104, 101, 102)
    assert check(bars, now=MON + WEEK - 8 * 3600).code == "MONDAY_WITA"


def test_live_and_incomplete_4h():
    bars = setup()
    end = bars[-1].end
    assert check(bars, now=end - 1).code == "WAIT_RETEST"
    assert check(bars, now=end - STEP - 1).code == "WAIT_RECLAIM"
    assert check(add(bars, 1, 110, 90, 100), now=end + 10).code == "LONG"


def test_windows_and_first_retest():
    assert check(setup(delay=31)).code == "LONG"
    assert check(setup(delay=32)).code == "RETEST_LATE"
    bars = add(setup(), 5, 101, 100, "100.1")
    assert check(bars).code == "LONG"
    assert check(bars, now=bars[-1].end + 1).code == "RETEST_EXPIRED"
    bars = add(setup()[:768], 96, 101, 99, 99)
    assert check(add(bars, 16, 102, 99, 101)).code == "RECLAIM_LATE"


def test_tp1_and_invalidation():
    assert check(add(setup(), 1, 105, 100, 101)).code == "TP1_TOUCHED"
    assert check(add(setup(), 1, 101, 99, 99)).code == "LOST_BOUNDARY"
    bars = setup()
    bars[-2] = bars[-2]._replace(low=D(94))
    assert check(bars).code == "LOW_RR"
    bars[-2] = bars[-2]._replace(high=D(111))
    assert check(bars).code == "AMBIGUOUS"


def test_weekly_rejection_and_recovery():
    bars = setup(previous=102)
    assert check(bars).code == "WEEKLY_REJECTION"
    bars[-2] = bars[-2]._replace(high=D(104), close=D(103))
    assert check(bars).code == "LONG"


def test_gap_and_old_book():
    bars = setup()
    assert check(bars, age=61).code == "STALE_QUOTE"
    assert check(bars[:-1], now=bars[-1].end).code == "DATA_GAP"
    del bars[300]
    assert check(bars).code == "DATA_GAP"


def test_restart_telegram(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock-only")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    transport = Mock()
    transport.return_value.__enter__ = Mock(return_value=Mock(
        read=Mock(return_value=b'{"ok":true,"result":{"message_id":42}}')))
    transport.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(bot, "urlopen", transport)
    for expected in ("LONG", "DUPLICATE"):
        db = bot.database(tmp_path / "state.sqlite")
        bars = setup()
        assert bot.record(db, "SOLUSDT", bars[-1].end, check(bars), "100", bot.telegram_sender()) == expected
        assert db.execute("SELECT status,message_id FROM deliveries").fetchone() == ("SENT", "42")
        db.close()
    transport.assert_called_once()
    payload = parse_qs(transport.call_args.args[0].data.decode())
    assert payload["chat_id"] == ["123"]
    assert payload["parse_mode"] == ["HTML"]
    assert "🟢 <b>[SOLUSDT] LONG" in payload["text"][0]
    assert 'href="https://www.binance.com/en/futures/SOLUSDT"' in payload["text"][0]


def test_uncertain_delivery(capsys):
    db = bot.database(":memory:")
    send = Mock(side_effect=TimeoutError("secret-test-token"))
    assert bot.deliver(db, "key", "text", send) == "UNKNOWN"
    assert bot.deliver(db, "key", "text", send) == "DUPLICATE"
    assert "secret-test-token" not in capsys.readouterr().err
    send.assert_called_once()


def track(db, send, bars, *, short=False, now=None, age=0, summary=False):
    now = now or bars[-1].end
    bid, ask = ("109.90", "109.91") if short else ("100.09", "100.10")
    decision = check(bars, bid, ask, now=now, age=age)
    return bot.record(db, "SOLUSDT", now, decision, str(bars[-1].close),
                      send, bars=bars, summary=summary)


@pytest.mark.parametrize("short", [False, True])
def test_stages_across_restart(tmp_path, monkeypatch, short):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    api = Mock(return_value={"message_id": 17})
    monkeypatch.setattr(bot, "telegram_call", api)
    bars = setup(short)
    first = (110, 105, 106) if short else (105, 100, 104)
    final = (106, 99, 101) if short else (111, 104, 110)
    stages = [bars[:-1], bars[:], add(bars, 1, *first)[:], add(bars, 1, *final)[:]]
    for index, snapshot in enumerate(stages):
        for _ in range(2):
            db = bot.database(tmp_path / "stages.sqlite")
            track(db, bot.telegram_sender(), snapshot, short=short)
            assert api.call_count == index + 1
            view = bot.command_reply(db, snapshot[-1].end, "sol")
            if index == 2:
                assert "TP1 tercapai" in view and "Entry dibatalkan" not in view
            if index == 3:
                assert "TP2 tercapai" in view
            db.close()
    for call, title in zip(api.call_args_list,
                           ("SETUP DETECTED", "ENTRY READY", "TP1 HIT", "TP2 HIT")):
        text = call.kwargs["text"]
        assert title in text and ("SHORT" if short else "LONG") in text
        assert "WITA" in text and "chart Binance" in text


def test_setup_cancel_no_spam_or_false_alerts():
    db = bot.database(":memory:")
    send = Mock(return_value=42)
    bars = setup()[:-1]
    track(db, send, bars, summary=True)
    send.assert_not_called()
    track(db, send, bars)
    track(db, send, bars, age=100)
    assert send.call_count == 1
    add(bars, 1, 105, 100, 102)
    track(db, send, bars)
    track(db, send, bars)
    assert send.call_count == 2
    assert "ENTRY INVALIDATED" in send.call_args.args[0]
    assert "TP1" in send.call_args.args[0]
    assert db.execute("SELECT phase FROM watches").fetchone() == ("INVALIDATED",)


@pytest.mark.parametrize("short,bar,phase", [
    (False, (101, "98.99", 99), "SL_HIT"),
    (True, ("111.01", 109, 110), "SL_HIT"),
    (False, (111, 100, 108), "TP2_HIT"),
    (True, (109, 99, 102), "TP2_HIT"),
    (False, (106, 98, 102), "AMBIGUOUS_HIT"),
    (True, (112, 104, 109), "AMBIGUOUS_HIT"),
])
def test_terminal_event_only_once(short, bar, phase):
    db = bot.database(":memory:")
    send = Mock(return_value=42)
    bars = setup(short)
    track(db, send, bars, short=short)
    add(bars, 1, *bar)
    track(db, send, bars, short=short, now=bars[-1].end - 1)
    assert send.call_count == 1
    track(db, send, bars, short=short)
    track(db, send, add(bars, 1, 112, 98, 103), short=short)
    assert send.call_count == 2
    assert db.execute("SELECT phase FROM watches").fetchone() == (phase,)


def test_backfill_and_stale_events():
    db = bot.database(":memory:")
    send = Mock(return_value=42)
    bars = setup()
    track(db, send, bars)
    add(bars, 1, 106, 101, 104)
    add(bars, 3, 104, 102, 103)
    track(db, send, bars)
    assert send.call_count == 1
    assert db.execute("SELECT phase FROM watches").fetchone() == ("TP1_HIT",)
    add(bars, 1, 104, 98, 100)
    track(db, send, bars)
    assert send.call_count == 2
    assert "Setelah TP1" in send.call_args.args[0]


def test_uncertain_entry_no_orphan_notifications():
    db = bot.database(":memory:")
    send = Mock(side_effect=TimeoutError())
    bars = setup()
    track(db, send, bars)
    track(db, send, add(bars, 1, 111, 101, 110))
    send.assert_called_once()
    assert db.execute("SELECT phase FROM watches").fetchone() == ("UNKNOWN",)


def test_wick_may_predate_quote():
    db = bot.database(":memory:")
    send = Mock(return_value=42)
    bars = setup()
    track(db, send, bars, now=bars[-1].end + 10)
    track(db, send, add(bars, 1, 106, 101, 104))
    assert "Hasil tidak pasti" in send.call_args.args[0]
    assert send.call_count == 2


def test_full_cycle_gap_recovery_summary(monkeypatch):
    bars = setup()
    end = bars[-1].end
    # A fresh Binance quote can appear one second ahead of the local clock.
    monkeypatch.setattr(bot.time, "time", lambda: end - 1)
    gap = True

    def market(path, **params):
        if path == "v1/exchangeInfo":
            return {"symbols": [dict(symbol=s, contractType="PERPETUAL", status="TRADING", quoteAsset="USDT",
                                     filters=[dict(filterType="PRICE_FILTER", tickSize="0.01")])
                                for s in bot.config.SYMBOLS]}
        if path == "v1/time":
            return {"serverTime": end * 1000}
        if path == "v1/klines":
            if params["startTime"] == end * 1000:
                return [[end*1000, 0, "101", "100", "100.10"]]
            return [[(b.end - STEP)*1000, 0, b.high, b.low, b.close, 0, b.end*1000-1]
                    for b in bars[int(gap):]
                    if params["startTime"] <= (b.end-STEP)*1000 <= params["endTime"]]
        if path == "v2/ticker/price":
            return dict(price="100.12", time=end*1000)
        assert path == "v1/ticker/bookTicker"
        return dict(askPrice="100.10", bidPrice="100.09", time=end*1000)

    monkeypatch.setattr(bot, "market", market)
    db = bot.database(":memory:")
    send = Mock(return_value=42)
    bot.cycle(db, send)
    send.assert_not_called()
    gap = False
    bot.cycle(db, send)
    assert send.call_count == 3
    bot.cycle(db, send, summary=True)
    bot.cycle(db, send, summary=True)
    assert send.call_count == 4
    assert send.call_args.args[0].count("100.12") == 3


def test_telegram_requires_credentials(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        bot.telegram_sender()


def test_private_status_only_and_dedupe(monkeypatch):
    db = bot.database(":memory:")
    monkeypatch.setattr(bot.time, "time", lambda: MON)
    db.execute("INSERT INTO decisions VALUES (?,?,?,?)",
               ("SOLUSDT", MON - 1500, "NO_SWEEP", "55.28"))
    msg = {"text": "/status", "date": MON, "chat": {"id": 42, "type": "private"},
           "from": {"id": 42}}
    messages = [dict(msg, chat={"id": 15, "type": "private"}),
                dict(msg, chat={"id": 42, "type": "group"}),
                {**msg, "from": {"id": 12}}, dict(msg, date=MON - 121),
                dict(msg, text="hello"), msg]
    api = Mock(return_value=[{"update_id": i, "message": m}
                             for i, m in enumerate(messages, 1)])
    monkeypatch.setattr(bot, "telegram_call", api)
    send = Mock(return_value=123)
    for _ in range(2):
        assert bot.poll_status(db, "mock", "42", send, 0) == 7
    send.assert_called_once()
    text = send.call_args.args[0]
    assert "55.28" in text and "belum menyapu" in text and "DATA LAMA" in text
    assert text.count("Belum ada data") == 2
    assert db.execute("SELECT id FROM deliveries").fetchall() == [("status:6",)]


def test_telegram_menu_and_commands(monkeypatch):
    db = bot.database(":memory:")
    now = MON + DAY + 3600
    monkeypatch.setattr(bot.time, "time", lambda: now)
    db.execute("INSERT INTO ranges VALUES (?,?,?,?,?,?,?)",
               ("SOLUSDT", MON, "100", "110", "105", "90", "120"))
    assert "belum terkunci" in bot.command_reply(db, MON, "range")
    commands = ["start", "help", "status", "range", "ping", "met", "hype", "sol",
                "coins", "add", "remove", "coin", "paper", "stats", "trades", "trade",
                "positions", "risk", "pause", "resume", "health", "setting", "menu"]
    api = Mock()
    monkeypatch.setattr(bot, "telegram_call", api)
    bot.register_commands("fake", "42")
    assert api.call_args.args == ("fake", "setMyCommands")
    assert bot.json.loads(api.call_args.kwargs["scope"]) == {"type": "chat", "chat_id": 42}
    assert [c["command"] for c in bot.json.loads(api.call_args.kwargs["commands"])] == commands
    api.return_value = [
        {"update_id": i, "message": {"text": "/" + c, "date": now,
         "chat": {"id": 42, "type": "private"}, "from": {"id": 42}}}
        for i, c in enumerate(commands + ["unknown"])]
    send = Mock(return_value=1)
    assert bot.poll_status(db, "fake", "42", send, 0) == len(commands) + 1
    replies = [call.args[0] for call in send.call_args_list]
    assert all("/" + c in replies[0] for c in commands)
    assert replies[0] == replies[1]
    assert all(symbol in replies[2] for symbol in bot.config.SYMBOLS)
    assert "100  /  105  /  110" in replies[3]
    assert "aktif" in replies[4]
    for symbol, text in zip(bot.config.SYMBOLS, replies[5:8]):
        assert symbol in text and not any(s in text for s in bot.config.SYMBOLS if s != symbol)
    assert "/help" in replies[-1]


def test_telegram_views(monkeypatch):
    from xml.etree import ElementTree
    db = bot.database(":memory:")
    now = MON + DAY + 1205
    for symbol, value, reason in zip(bot.config.SYMBOLS, ["99.0000", "111.000", "105.000"],
                                     ["RECLAIM_LATE", "LOST_BOUNDARY", "TP1_TOUCHED"]):
        db.execute("INSERT INTO ranges VALUES (?,?,?,?,?,?,?)",
                   (symbol, MON, "100.00", "110.000", "105", "90", "120"))
        db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (symbol, now, reason, value))
    views = {c: bot.command_reply(db, now, c) for c in bot.COMMANDS}
    for view in views.values():
        ElementTree.fromstring(f"<root>{view}</root>")
        assert len(view) < 4096
    assert "99.0000" not in views["status"] and "RECLAIM_LATE" not in views["status"]
    assert "Tutup 15m 08:15" in views["status"] and "08:20" in views["status"]
    assert "di bawah Low" in views["met"] and "di atas High" in views["hype"]
    assert views["status"].count("Evaluasi 08:20") == 1
    assert "50.0% rentang" in views["sol"] and "TP1_TOUCHED" in views["sol"]
    db.execute("UPDATE decisions SET evaluated_at=? WHERE symbol='SOLUSDT'", (now - 60,))
    assert "Evaluasi 08:19" in bot.command_reply(db, now, "status")
    assert "Minggu lalu" not in bot.command_reply(db, now + 2000, "sol")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    api = Mock(return_value={"message_id": 55})
    monkeypatch.setattr(bot, "telegram_call", api)
    bot.telegram_sender()(views["start"])
    keyboard = bot.json.loads(api.call_args.kwargs["reply_markup"])["keyboard"]
    assert all(key[1:] in bot.COMMANDS for row in keyboard for key in row)


def test_dry_run_never_polls_telegram(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(bot.sys, "argv", ["bot.py"])
    monkeypatch.setattr(bot, "database", Mock())
    monkeypatch.setattr(bot, "monitor", Mock())
    thread = Mock()
    monkeypatch.setattr(bot.threading, "Thread", thread)
    bot.main()
    thread.assert_not_called()


def test_replay(capsys):
    bot.replay("examples.json")
    first = capsys.readouterr().out
    bot.replay("examples.json")
    assert first == capsys.readouterr().out
    assert all(word in first for word in ("LONG", "SHORT", "SKIP"))


def test_summary_wita():
    due = MON + 3600 + 25 * 60
    assert not bot.summary_due(due - 1, None)
    assert bot.summary_due(due, None)
    assert bot.summary_due(due + 60, None)
    assert not bot.summary_due(due, datetime.fromtimestamp(due, bot.WITA).date())


def test_pagination(monkeypatch):
    now = MON + DAY * 5
    calls = []

    def page(path, **params):
        calls.append(params)
        return [[t, 0, "110", "100", "105", 0, t + STEP * 1000 - 1]
                for t in range(params["startTime"], params["endTime"] + 1, STEP * 1000)]

    monkeypatch.setattr(bot, "market", page)
    bars = bot.history("METUSDT", now + 25)
    assert len(calls) == 2
    assert check(bars, now=now + 25).code == "NO_SWEEP"


def test_tp1_at_confirmation_close():
    bars = setup()
    bars[-2] = Bar(bars[-2].end, D(106), D(99), D(105))
    assert check(bars).code == "TP1_TOUCHED"


def test_binance_primary_dns_verifies_original_host(monkeypatch):
    from unittest.mock import MagicMock

    dns = MagicMock()
    dns.__enter__.return_value.read.return_value = (
        b'{"Status":0,"Answer":[{"type":1,"data":"1.1.1.1","TTL":30}]}')
    http = Mock(return_value=dns)
    monkeypatch.setattr(bot, "_dns_cache", None)
    monkeypatch.setattr(bot, "urlopen", http)
    tcp = MagicMock()
    monkeypatch.setattr(bot.socket, "create_connection", tcp)
    context = bot.ssl.create_default_context()
    assert context.check_hostname and context.verify_mode == bot.ssl.CERT_REQUIRED
    monkeypatch.setattr(bot.ssl, "create_default_context", lambda: context)
    handshake = Mock(side_effect=bot.ssl.SSLCertVerificationError("bad cert"))
    monkeypatch.setattr(context, "wrap_socket", handshake)
    with pytest.raises(bot.ssl.SSLCertVerificationError):
        bot.market("v1/time")
    handshake.assert_called_once_with(tcp.return_value.__enter__.return_value,
                                      server_hostname="fapi.binance.com")
    http.assert_called_once()
    assert http.call_args.args[0].full_url == "https://dns.google/resolve?name=fapi.binance.com&type=A"


def test_primary_dns_cache_and_expiry(monkeypatch):
    monkeypatch.setattr(bot, "_dns_cache", None)
    clock = Mock(return_value=10)
    monkeypatch.setattr(bot.time, "monotonic", clock)
    resolve = Mock(side_effect=[(["1.1.1.1"], 20), (["8.8.8.8"], 30)])
    monkeypatch.setattr(bot, "resolve_binance", resolve)
    get = Mock()
    monkeypatch.setattr(bot, "resolved_get", get)
    for clock.return_value in (10, 19, 20):
        bot.market("v1/time")
    assert [c.args[0] for c in resolve.call_args_list] == ["dns.google/resolve"] * 2
    assert [c.args[0] for c in get.call_args_list] == ["1.1.1.1", "1.1.1.1", "8.8.8.8"]


def test_secondary_dns_only_after_resolution_failure(monkeypatch):
    monkeypatch.setattr(bot, "_dns_cache", None)
    resolve = Mock(side_effect=[TimeoutError(), (["1.1.1.1"], 20)])
    monkeypatch.setattr(bot, "resolve_binance", resolve)
    monkeypatch.setattr(bot, "resolved_get", Mock(return_value={"serverTime": 123}))
    assert bot.market("v1/time") == {"serverTime": 123}
    assert [c.args[0] for c in resolve.call_args_list] == [
        "dns.google/resolve", "cloudflare-dns.com/dns-query"]


def test_no_dns_retry_on_untrusted_issuer(monkeypatch):
    error = bot.ssl.SSLCertVerificationError()
    error.verify_code = 20
    http = Mock(side_effect=URLError(error))
    monkeypatch.setattr(bot, "_dns_cache", None)
    monkeypatch.setattr(bot, "urlopen", http)
    with pytest.raises(URLError):
        bot.market("v1/time")
    http.assert_called_once()


def test_reset_tries_next_address(monkeypatch):
    monkeypatch.setattr(bot, "_dns_cache", (["1.1.1.1", "8.8.8.8"], bot.time.monotonic() + 10))
    get = Mock(side_effect=[ConnectionResetError(), {"serverTime": 123}])
    monkeypatch.setattr(bot, "resolved_get", get)
    assert bot.market("v1/time") == {"serverTime": 123}
    assert [call.args[0] for call in get.call_args_list] == ["1.1.1.1", "8.8.8.8"]


def test_incremental_gap_and_week_rollover(monkeypatch):
    cache, limits = {}, []
    gap = False

    def klines(path, **p):
        limits.append(p["limit"])
        rows = [[t, 0, "110", "100", "105", 0, t + STEP * 1000 - 1]
                for t in range(p["startTime"], p["endTime"] + 1, STEP * 1000)]
        return rows[1:] if gap else rows

    monkeypatch.setattr(bot, "market", klines)
    end = MON + WEEK - 5 * STEP
    assert len(bot.history("SOLUSDT", end, cache)) == 1339
    assert limits == [1000, 339]
    assert len(bot.history("SOLUSDT", end + STEP, cache)) == 1340
    assert limits[-1] == 2
    gap = True
    partial = bot.history("SOLUSDT", end + 3 * STEP, cache)
    assert check(partial, now=end + 3 * STEP).code == "DATA_GAP"
    assert not cache
    gap = False
    assert len(bot.history("SOLUSDT", end + 3 * STEP, cache)) == 1342
    assert limits[-2:] == [1000, 342]
    assert len(bot.history("SOLUSDT", MON + WEEK, cache)) == 672
    assert limits[-1] == 672


def test_cached_decisions_match_full_reload(monkeypatch):
    bars = add(setup(), 8, 101, 100, "100.1")
    cache = {}

    def market(path, **params):
        return [[(b.end - STEP)*1000, 0, b.high, b.low, b.close, 0, b.end*1000-1]
                for b in bars if params["startTime"] <= (b.end-STEP)*1000 <= params["endTime"]]

    monkeypatch.setattr(bot, "market", market)
    codes = []
    for bar in bars[-10:]:
        cached = bot.history("SOLUSDT", bar.end, cache)
        full = bot.history("SOLUSDT", bar.end)
        assert cached == full
        assert check(cached) == check(full)
        codes.append(check(cached).code)
    assert {"WAIT_RETEST", "LONG", "RETEST_EXPIRED"} <= set(codes)


def test_backoff_and_rate_limit(monkeypatch):
    clock = Mock(return_value=10)
    monkeypatch.setattr(bot.time, "monotonic", clock)
    monkeypatch.setattr(bot, "_resume_at", 0)
    monkeypatch.setattr(bot, "_dns_cache", (["1.1.1.1"], 100))
    sleep = Mock()
    monkeypatch.setattr(bot.time, "sleep", sleep)
    get = Mock(side_effect=[bot.TemporaryServerError(), TimeoutError(), {}, {}])
    monkeypatch.setattr(bot, "resolved_get", get)
    assert bot.market("v1/time") == {}
    assert [call.args[0] for call in sleep.call_args_list] == [0.5, 1]
    with pytest.raises(bot.HTTPException):
        bot.check_status(Mock(status=429, getheader=Mock(return_value="45")))
    clock.return_value = 54
    with pytest.raises(bot.HTTPException):
        bot.market("v1/time")
    assert get.call_count == 3
    clock.return_value = 55
    assert bot.market("v1/time") == {}


def test_pending_backoff_and_next_slot():
    start = MON + DAY + 6
    assert bot.next_check(start, "DATA_GAP", 0) == start + 30
    assert bot.next_check(start, "DATA_ERROR", 1) == start + 60
    assert bot.next_check(start, "DATA_ERROR", 10) == start + 300
    assert bot.next_check(start, "WAIT_ENTRY_BAND", 0) == start + 30
    assert bot.next_check(start, "NO_SWEEP", 0) == start + STEP


def test_month_of_scheduling():
    now = MON + 6
    closes, summaries = [], []
    day = None
    while now < MON + 30 * DAY:
        closes.append(now)
        for t in range(now - 6, now - 6 + STEP, 60):
            if bot.summary_due(t, day):
                summaries.append(t)
                day = datetime.fromtimestamp(t, bot.WITA).date()
        now = bot.next_check(now, "NO_SWEEP", 0)
    assert closes == list(range(MON + 6, MON + 30 * DAY, STEP))
    assert summaries == list(range(MON + 85 * 60, MON + 30 * DAY, DAY))
