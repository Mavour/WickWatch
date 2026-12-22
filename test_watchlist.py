from decimal import Decimal as D
from unittest.mock import Mock
from threading import Event

import pytest

import bot
import replay_insights
import watchlist
from strategy import STEP
from test_bot import add, setup, check


def contract(symbol="BTCUSDT", tick="0.01", **attrs):
    result = dict(symbol=symbol, contractType="PERPETUAL", status="TRADING", quoteAsset="USDT",
                  filters=[dict(filterType="PRICE_FILTER", tickSize=tick)])
    return result | attrs


@pytest.fixture
def feed(monkeypatch):
    bars = setup()
    state = dict(now=bars[-1].end + 8, ask="100.10", high="101", gap=False, history=0,
                 contracts=[contract()], bars=bars)
    monkeypatch.setattr(bot.time, "time", lambda: state["now"])

    def market(path, **p):
        if path == "v1/exchangeInfo":
            return {"symbols": state["contracts"]}
        if path == "v1/time":
            return {"serverTime": state["now"] * 1000}
        if path == "v1/ticker/bookTicker":
            return dict(askPrice=state["ask"], bidPrice=state.get("bid", str(D(state["ask"])-D(".01"))),
                        time=state["now"]*1000)
        if path == "v2/ticker/price":
            return dict(price="100.15", time=state["now"]*1000)
        assert path == "v1/klines"
        if "endTime" not in p:
            return [[p["startTime"], 0, state["high"], "100", "100.1"]]
        state["history"] += 1
        return [[(b.end-STEP)*1000, 0, b.high, b.low, b.close, 0, b.end*1000-1]
                for b in state["bars"][int(state["gap"]):]
                if p["startTime"] <= (b.end-STEP)*1000 <= p["endTime"]]

    monkeypatch.setattr(bot, "market", market)
    return state


def command(db, text, uid=42, chat=42, kind="private", update=1):
    message = {"text": text, "from": {"id": uid}, "chat": {"type": kind, "id": chat},
               "date": int(bot.time.time())}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(bot, "telegram_call", Mock(return_value=[dict(update_id=update, message=message)]))
        send = Mock(return_value=12)
        bot.poll_status(db, "fake", "42", send, 0)
        return send.call_args.args[0] if send.called else ""


def run(db, send, cache=None):
    return bot.run_symbol(db, send, "BTCUSDT", watchlist.members(db)["BTCUSDT"],
                          {} if cache is None else cache, bot.ticks)


@pytest.mark.parametrize("invalid", [contract(status="BREAK"), contract(contractType="CURRENT_QUARTER"),
                                     contract(quoteAsset="USDC"), contract(tick="0"),
                                     contract(tick="NaN"), contract(symbol="1000BTCUSDT")])
def test_invalid_contract(feed, invalid):
    db = bot.database(":memory:")
    feed["contracts"] = [invalid]
    assert "tidak ditemukan" in command(db, "/add BTC")
    assert "BTCUSDT" not in watchlist.members(db)


def test_owner_idempotence_limit_and_migration(feed, tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite"
    db = bot.sqlite3.connect(path)
    db.execute("CREATE TABLE deliveries(id TEXT PRIMARY KEY,status TEXT,message_id TEXT)")
    db.execute("INSERT INTO deliveries VALUES ('old','SENT','15')")
    db.commit()
    db.close()
    db = bot.database(path)
    for kwargs in ({"uid": 99}, {"chat": 99}, {"kind": "group"}):
        assert not command(db, "/add BTC", **kwargs)
    assert tuple(watchlist.members(db)) == bot.config.SYMBOLS
    assert "aktif" in command(db, "/add btc")
    assert "sudah aktif" in command(db, "/add BTCUSDT", update=2)
    monkeypatch.setattr(bot.config, "MAX_ASSETS", 4)
    assert "Batas" in command(db, "/add ETH", update=3)
    assert not command(db, "/remove BTC", uid=99)
    assert "dihapus" in command(db, "/remove MET", update=4)
    assert "tidak aktif" in command(db, "/met", update=5)
    db.close()
    db = bot.database(path)
    assert tuple(watchlist.members(db)) == ("HYPEUSDT", "SOLUSDT", "BTCUSDT")
    assert db.execute("SELECT message_id FROM deliveries WHERE id='old'").fetchone() == ("15",)


def test_pending_recovers_and_status_summary(feed):
    db = bot.database(":memory:")
    send = Mock(return_value=55)
    feed["gap"] = True
    command(db, "/add BTC")
    assert run(db, send) == "DATA_GAP"
    assert "DATA PENDING" in command(db, "/coins", update=2)
    feed["gap"] = False
    assert run(db, send) == "LONG"
    assert "BTCUSDT" in command(db, "/range", update=3)
    assert "SENT · ID 55" in command(db, "/status", update=4)
    assert "LONG" in command(db, "/coin btc", update=5)
    bot.daily_summary(db, send)
    assert "BTCUSDT" in send.call_args.args[0]
    bot.daily_summary(db, send)
    assert send.call_count == 3


def test_removed_during_evaluation_and_no_duplicate(feed, monkeypatch):
    db = bot.database(":memory:")
    send = Mock(return_value=5)
    command(db, "/add BTC")
    original = bot.assess

    def remove_during(*args):
        result = original(*args)
        watchlist.remove(db, "BTCUSDT")
        watchlist.add(db, "BTC", bot.ticks)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(bot, "assess", remove_during)
        assert run(db, send) == "REMOVED"
    send.assert_not_called()
    assert run(db, send) == "LONG"
    command(db, "/remove BTC", update=3)
    command(db, "/add BTC", update=4)
    assert run(db, send) == "DUPLICATE"
    assert sum("] LONG" in c.args[0] for c in send.call_args_list) == 1


def test_quote_watch_cached_and_intrabar_veto(feed):
    db = bot.database(":memory:")
    send = Mock(return_value=1)
    cache = {}
    command(db, "/add BTC")
    feed["ask"] = "101"
    assert run(db, send, cache) == "WAIT_ENTRY_BAND"
    assert "WAITING ENTRY" in send.call_args.args[0]
    feed.update(ask="100.1", bid="99", now=feed["now"]+30)
    assert run(db, send, cache) == "WIDE_SPREAD"
    feed.update(bid="100.09", high="105", now=feed["now"]+30)
    assert run(db, send, cache) == "TP1_TOUCHED"
    assert feed["history"] == 1
    assert send.call_count == 2
    assert "ENTRY INVALIDATED" in send.call_args.args[0]


def test_between_closes_and_expired_restart(feed, tmp_path):
    path = tmp_path / "state.sqlite"
    db = bot.database(path)
    command(db, "/add BTC")
    cache, send = {}, Mock(return_value=7)
    feed["ask"] = "101"
    assert run(db, send, cache) == "WAIT_ENTRY_BAND"
    feed.update(ask="100.1", now=feed["now"]+30)
    assert run(db, send, cache) == "LONG"
    assert feed["history"] == 1
    db.close()
    add(feed["bars"], 5, 102, 100, 101)
    feed["now"] += 5*STEP
    db = bot.database(path)
    assert run(db, send) == "RETEST_EXPIRED"
    assert send.call_count == 3


@pytest.mark.parametrize("error,expected", [(TimeoutError(), "UNKNOWN"),
                                             (bot.Rejected({}), "FAILED")])
def test_delivery_retry_only_explicit_rejection(feed, error, expected):
    db = bot.database(":memory:")
    command(db, "/add BTC")
    send = Mock(side_effect=[error, 44])
    assert run(db, send) == expected
    assert expected in command(db, "/status", update=2)
    feed["now"] += 31
    run(db, send)
    run(db, send)
    assert send.call_count == (2 if expected == "FAILED" else 1)


def test_retry_veto_and_limit(feed):
    db = bot.database(":memory:")
    command(db, "/add BTC")
    send = Mock(side_effect=bot.Rejected({}))
    assert run(db, send) == "FAILED"
    feed["now"] += 31
    assert run(db, send) == "FAILED"
    feed["now"] += 31
    assert run(db, send) == "DUPLICATE"
    assert send.call_count == 2


def test_stop_extends_to_retest_and_rr_is_recomputed():
    bars = setup()
    bars[-1] = bars[-1]._replace(low=D("98"))
    assert "SL: 97.99" in check(bars).message
    bars[-1] = bars[-1]._replace(low=D("94"))
    assert check(bars).code == "LOW_RR"
    bars = setup(True)
    bars[-1] = bars[-1]._replace(high=D("112"))
    assert "SL: 112.01" in check(bars, "109.90", "109.91").message


def test_replay_without_future():
    bars = add([], 96, 110, 100, 105)
    add(bars, 96, 109, 99, 101)
    before = replay_insights.context(bars)
    assert "LONG" in before
    add(bars, 95, 120, 90, 102)
    assert "LONG" in replay_insights.context(bars)
    assert "belum ada" in replay_insights.walk_forward(bars)
    add(bars, 1, 110, 90, 105)
    assert "1/1" in replay_insights.walk_forward(bars)


def test_add_while_summary_blocked_and_no_parallel_symbol(feed, tmp_path, monkeypatch):
    db = bot.database(tmp_path / "jobs.sqlite")
    for symbol in bot.config.SYMBOLS:
        watchlist.remove(db, symbol)
    summary_started, release, ready = Event(), Event(), Event()
    attempts = []
    original = bot.run_symbol

    def slow_summary(connection, send):
        summary_started.set()
        assert release.wait(5)

    def worker(*args):
        attempts.append(args[2])
        return original(*args)

    def send(text):
        if "[BTCUSDT] LONG" in text:
            ready.set()
            assert release.wait(5)
        return 77

    count = 0

    def step(seconds):
        nonlocal count
        count += 1
        if count == 1:
            assert summary_started.wait(2)
            assert "aktif" in command(db, "/add BTC")
        if count == 2:
            assert ready.wait(2)
        if count == 5:
            release.set()
            raise KeyboardInterrupt

    monkeypatch.setattr(bot, "daily_summary", slow_summary)
    monkeypatch.setattr(bot, "run_symbol", worker)
    monkeypatch.setattr(bot.time, "sleep", step)
    with pytest.raises(KeyboardInterrupt):
        bot.monitor(db, send)
    assert attempts == ["BTCUSDT"]
    assert "SENT · ID 77" in bot.status_text(db, feed["now"])


def test_summary_restart_same_day_without_signal_evaluation(feed, tmp_path):
    path = tmp_path / "summary.sqlite"
    send = Mock(return_value=9)
    for _ in range(2):
        db = bot.database(path)
        assert bot.summary_due(feed["now"], None)
        bot.daily_summary(db, send)
        assert not db.execute("SELECT 1 FROM decisions").fetchone()
        db.close()
    send.assert_called_once()
    assert feed["history"] == 0


def test_bootstrap_late_retest_no_call_and_exact_contract(feed):
    db = bot.database(":memory:")
    feed["contracts"] = [contract("1000FooUSDT")]
    assert "1000FooUSDT" in command(db, "/add 1000foousdt")
    assert "tidak ditemukan" in command(db, "/add Foo", update=2)
    add(feed["bars"], 6, 102, 100, 101)
    feed["now"] += STEP * 6
    send = Mock(return_value=1)
    bot.cycle(db, send, symbols=["1000FooUSDT"])
    assert "RETEST_EXPIRED" in send.call_args.args[0]
    assert not db.execute("SELECT 1 FROM alert_info").fetchone()


def test_rejected_retry_requires_revalidation(feed):
    db = bot.database(":memory:")
    command(db, "/add BTC")
    send = Mock(side_effect=bot.Rejected({}))
    assert run(db, send) == "FAILED"
    feed.update(high="106", now=feed["now"]+30)
    assert run(db, send) == "TP1_TOUCHED"
    send.assert_called_once()

def test_short_quote_wait_and_live_veto():
    bars = setup(True)
    now = bars[-1].end
    assert check(bars, "109.60", "109.70").code == "WAIT_ENTRY_BAND"
    closed = bot.evaluate("HYPEUSDT", now, bars, bot.Quote(D("109.9"), D("110"), now), D(".01"),
                          live=bot.Bar(now + STEP, D(111), D(105), D(109)))
    assert closed.code == "TP1_TOUCHED"


def test_empty_watchlist_stays_empty_and_old_delivery_survives(tmp_path):
    path = tmp_path / "legacy.sqlite"
    db = bot.database(path)
    now = setup()[-1].end
    db.execute("INSERT INTO deliveries VALUES (?,?,?)", (f"SOLUSDT:{bot.monday(now)}", "SENT", "765"))
    db.execute("INSERT INTO decisions VALUES (?,?,?,?)", ("SOLUSDT", now, "LONG", "100"))
    db.commit()
    assert "SENT · ID 765" in bot.status_text(db, now)
    for symbol in watchlist.members(db):
        watchlist.remove(db, symbol)
    db.close()
    db = bot.database(path)
    assert watchlist.members(db) == {}
    assert "kosong" in bot.status_text(db, now)
    db.close()


def test_retry_after_telegram(feed):
    db = bot.database(":memory:")
    command(db, "/add BTC")
    send = Mock(side_effect=[bot.Rejected({"parameters": {"retry_after": 60}}), 123])
    assert run(db, send) == "FAILED"
    feed["now"] += 30
    assert run(db, send) == "FAILED"
    send.assert_called_once()
    feed["now"] += 30
    assert run(db, send) == "LONG"
    assert send.call_count == 2


def test_add_monday_is_observation_only(feed):
    db = bot.database(":memory:")
    command(db, "/add BTC")
    feed["bars"] = feed["bars"][:680]
    feed["now"] = feed["bars"][-1].end + 8
    send = Mock(return_value=99)
    assert run(db, send) == "MONDAY_WITA"
    assert "MONDAY_WITA" in send.call_args.args[0]
    assert not db.execute("SELECT 1 FROM alert_info").fetchone()
