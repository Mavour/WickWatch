from decimal import Decimal as D
from unittest.mock import Mock

import pytest

import bot
import watchlist
from paper import PaperExecution, ledger
from strategy import Bar, Quote, STEP
from test_bot import setup, check, add


def test_actual_rr_and_pre_entry_stop():
    bars = setup()
    bars[-2] = bars[-2]._replace(low=D("95.4"))
    assert check(bars, "100.28", "100.30").code == "LOW_RR_QUOTE"
    assert check(bars, "99.99", "100").code == "LONG"
    add(bars, 1, 103, "95.39", 101)
    assert check(bars).code == "PRE_ENTRY_SL"
    bars = setup()
    live = Bar(bars[-1].end+STEP, D(103), D("98.99"), D(101))
    assert bot.evaluate("SOLUSDT", bars[-1].end, bars,
                        Quote(D("100.09"), D("100.1"), bars[-1].end), D(".01"),
                        live=live).code == "PRE_ENTRY_SL"


def test_legacy_migration_restart(tmp_path):
    path = tmp_path / "legacy.sqlite"
    db = bot.database(path)
    db.execute("INSERT INTO deliveries VALUES ('SOLUSDT:1797206400','SENT','4')")
    db.commit()
    db.close()
    for _ in range(2):
        db = bot.database(path)
        assert db.execute("SELECT status FROM paper_trades").fetchall() == [("LEGACY",)]
        assert db.execute("SELECT message_id FROM deliveries").fetchone() == ("4",)
        assert "Closed 0" in bot.command_reply(db, 1797300000, "stats")
        db.close()


def candidate(db, short=False):
    bars = setup(short)
    sent = bars[-1].end+5
    quote = Quote(D("109.90"), D("109.91"), sent) if short else Quote(D("100.09"), D("100.1"), sent)
    decision = check(bars, str(quote.bid), str(quote.ask), now=sent)
    with db:
        PaperExecution().accept(db, "SOLUSDT:1", "SOLUSDT", sent, decision)
    return bars, sent, quote, decision


@pytest.mark.parametrize("short,stop_after", [(False, False), (True, True)])
def test_fill_partial_and_final(tmp_path, short, stop_after):
    path = tmp_path / "positions.sqlite"
    db = bot.database(path)
    bars, sent, quote, decision = candidate(db, short)
    engine = PaperExecution()
    assert engine.advance(db, "SOLUSDT", sent, decision, bars, quote) == []
    quote = quote._replace(time=sent+1)
    for _ in range(2):
        engine.advance(db, "SOLUSDT", quote.time, decision, bars, quote)
    db.close()
    db = bot.database(path)
    entry, total = db.execute("SELECT entry,qty FROM paper_trades").fetchone()
    assert D(entry) < quote.bid if short else D(entry) > quote.ask
    tp = Quote(D("104.98"), D(105), sent+35) if short else Quote(D(105), D("105.01"), sent+35)
    assert engine.advance(db, "SOLUSDT", tp.time, decision, bars, tp)[0][1] == "TP1"
    remaining = db.execute("SELECT remaining FROM paper_trades").fetchone()[0]
    assert abs(D(remaining) - D(total)/2) < D("1e-26")
    assert "Closed 0" in bot.command_reply(db, tp.time, "stats")
    closing = Quote(D(111), D("111.02"), sent+65) if stop_after else Quote(D(110), D("110.01"), sent+65)
    assert engine.advance(db, "SOLUSDT", closing.time, decision, bars, closing)[0][1] == (
        "SL" if stop_after else "TP2")
    assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone() == (3,)
    assert "Closed 1" in bot.command_reply(db, closing.time, "stats", "7d")
    assert ledger(db,"SOLUSDT:1") != 0
    assert all(D(fee)>0 for fee, in db.execute("SELECT fee FROM paper_fills"))


def test_ambiguous_and_expiry():
    db = bot.database(":memory:")
    bars, sent, quote, decision = candidate(db)
    engine = PaperExecution()
    engine.advance(db, "SOLUSDT", sent+1, decision, bars, quote._replace(time=sent+1))
    add(bars, 1, 111, 98, 104)
    stamp = bars[-1].end+5
    engine.advance(db, "SOLUSDT", stamp, decision, bars, quote._replace(time=stamp))
    assert db.execute("SELECT status FROM paper_trades").fetchone() == ("UNVERIFIED",)
    assert "Closed 0" in bot.command_reply(db, stamp, "stats")
    db = bot.database(":memory:")
    _, _, _, decision = candidate(db)
    engine.advance(db, "SOLUSDT", decision.setup.expires+1, decision, bars, None)
    assert db.execute("SELECT status FROM paper_trades").fetchone() == ("MISSED",)


def test_fixed_funding(monkeypatch):
    monkeypatch.setenv("PAPER_FUNDING_8H", ".001")
    db = bot.database(":memory:")
    bars, sent, quote, decision = candidate(db)
    engine = PaperExecution()
    engine.advance(db, "SOLUSDT", sent+1, decision, bars, quote._replace(time=sent+1))
    at = (sent//28800+1)*28800
    add(bars, (at-bars[-1].end)//STEP, 102, 100, 101)
    engine.advance(db, "SOLUSDT", at, decision, bars, quote._replace(time=at))
    row = db.execute("SELECT funding,pnl FROM paper_fills WHERE kind='FUNDING'").fetchone()
    assert D(row[0]) > 0 and D(row[0]) == -D(row[1])


def test_candidate_atomic_on_success(monkeypatch):
    bars = setup()
    now = bars[-1].end
    monkeypatch.setattr(bot.time, "time", lambda: now)
    for result, expected in [(Mock(return_value=10), 1), (Mock(side_effect=TimeoutError()), 0)]:
        db = bot.database(":memory:")
        bot.record(db, "SOLUSDT", now, check(bars), "100", result, execution=bot.paper)
        assert db.execute("SELECT COUNT(*) FROM paper_signals").fetchone() == (expected,)


def test_verified_breakeven_counts_in_sample():
    db = bot.database(":memory:")
    _, now, _, decision = candidate(db)
    with db:
        db.execute("UPDATE paper_trades SET status='CLOSED',closed_at=?,filled_at=?,risk='1'", (now,now))
        bot.paper.accept(db, "SOLUSDT:2", "SOLUSDT", now, decision)
    report = bot.command_reply(db, now, "stats", "30d")
    assert "W/L/BE 0/0/1" in report and "Win rate 0.0% (n=1)" in report


def test_inline_buttons_owner_only(monkeypatch):
    db = bot.database(":memory:")
    api = Mock()
    source = {"type": "private", "id": 42}
    api.return_value = [{"update_id": i, "callback_query": {
        "id": str(i), "data": "paper", "from": {"id": uid}, "message": {"chat": source}}}
        for i, uid in [(1,99),(2,42)]]
    monkeypatch.setattr(bot, "telegram_call", api)
    send = Mock(return_value=5)
    assert bot.poll_status(db, "fake", "42", send, 0) == 3
    send.assert_called_once()
    assert "Equity" in send.call_args.args[0]
    assert api.call_args.args == ("fake", "answerCallbackQuery")


def test_remove_on_sqlite_without_unixepoch(monkeypatch):
    db = bot.database(":memory:")
    _, now, _, _ = candidate(db)
    db.create_function("unixepoch", 0, None)
    monkeypatch.setattr(watchlist.time, "time", lambda: now + 45)
    watchlist.remove(db, "SOLUSDT")
    assert "SOLUSDT" not in watchlist.members(db)
    assert db.execute("SELECT status,closed_at FROM paper_trades").fetchone() == (
        "CANCELLED", now + 45)
