from decimal import Decimal as D, ROUND_CEILING
import os

import bot
import settings_store
import signal_queue


def test_settings_init_honors_env_and_new_profile_defaults(monkeypatch):
    monkeypatch.delenv("PAPER_CAPITAL", raising=False)
    monkeypatch.delenv("PAPER_RISK", raising=False)
    monkeypatch.delenv("PAPER_TOTAL_RISK", raising=False)
    monkeypatch.delenv("PAPER_DAILY_LOSS", raising=False)
    monkeypatch.delenv("PAPER_MAX_MARGIN_PER_TRADE", raising=False)
    db = bot.database(":memory:")
    s = settings_store.init_runtime(db, now=1000)
    assert s["capital"] == "15"
    assert s["margin_mode"] == "CROSS"
    assert s["max_margin_per_trade"] == "0.4"
    assert s["min_leverage"] == 20
    assert s["max_leverage"] == 50
    assert s["risk_fraction"] == "0.01"
    assert s["total_risk"] == "0.01"
    assert s["daily_loss"] == "0.02"
    assert s["_profile"] == "paper15"


def test_settings_init_honors_owner_env(monkeypatch):
    monkeypatch.setenv("PAPER_CAPITAL", "15")
    monkeypatch.setenv("PAPER_RISK", "0.01")
    monkeypatch.setenv("PAPER_DAILY_LOSS", "0.02")
    db = bot.database(":memory:")
    s = settings_store.init_runtime(db, now=1000)
    assert s["capital"] == "15"
    assert s["risk_fraction"] == "0.01"
    assert s["daily_loss"] == "0.02"


def test_legacy_compat_when_no_stored_row(monkeypatch):
    monkeypatch.setenv("PAPER_CAPITAL", "100")
    monkeypatch.setenv("PAPER_RISK", "0.01")
    db = bot.database(":memory:")
    # no init_runtime => no stored row
    assert settings_store.paper_settings(db) == (D("100"), D("0.01"), D("0.0002"), D("0.0005"), D("0.0002"), D("0"))


def test_settings_update_persists_and_audits(monkeypatch):
    monkeypatch.delenv("PAPER_CAPITAL", raising=False)
    db = bot.database(":memory:")
    settings_store.init_runtime(db, now=1000)
    new, applied = settings_store.update(db, {"capital": "20", "max_leverage": "40"}, actor="owner", now=2000)
    assert new["capital"] == "20"
    assert new["max_leverage"] == 40
    assert "capital" in applied
    row = db.execute("SELECT key,old_value,new_value,actor FROM settings_audit ORDER BY id DESC LIMIT 1").fetchone()
    assert row[2] == "40"
    loaded = signal_queue.get(db, settings_store.SETTINGS_KEY)
    assert loaded["capital"] == "20"


def test_settings_validation_rejects_bad_values(monkeypatch):
    monkeypatch.delenv("PAPER_CAPITAL", raising=False)
    db = bot.database(":memory:")
    settings_store.init_runtime(db, now=1000)
    for bad in (
        {"min_leverage": "50", "max_leverage": "20"},
        {"risk_fraction": "0.02", "total_risk": "0.01"},
        {"margin_mode": "ISOLATED"},
        {"entry_model": "limit"},
        {"max_positions": "0"},
    ):
        try:
            settings_store.update(db, bad, now=2000)
            assert False, bad
        except ValueError:
            pass


def test_setting_inline_persists_across_connections(tmp_path):
    path = tmp_path / "settings.sqlite"
    db = bot.database(path)
    view = bot.command_reply(db,1000,"setting")
    assert any(button["callback_data"]=="cfg:margin" for row in view.buttons for button in row)
    assert "limit_ioc" in bot.command_reply(db,1001,"setting","entry_model limit_ioc")
    db.close()
    db = bot.database(path)
    assert settings_store.entry_model(db) == "limit_ioc"
    assert db.execute("SELECT key FROM settings_audit").fetchone() == ("entry_model",)


def test_cross_sizing_and_skip_with_exchange_minimum(monkeypatch):
    from risk import executable_entry
    from realtime import Book, Rules
    from test_worker import sample, RULES
    db = bot.database(":memory:")
    _,original,decision = sample()
    now = original.time+2
    settings_store.init_runtime(db,now)
    book = Book(original.bid,original.ask,now,D(100),D(100),42)
    result = executable_entry(book,now,decision.setup,D(110),RULES.tick,rules=RULES,
                              risk_budget=D(".15"),cash=D(15),db=db,settings_now=now)
    assert result.reason == "OK"
    min_feasible = max(20,int((result.notional/D(".40")).to_integral_value(rounding=ROUND_CEILING)))
    assert result.leverage == min_feasible <= 50 and result.margin <= D(".40")
    assert result.quantity*result.loss_per_unit <= D(".15")
    assert result.liq_price < decision.setup.stop
    expensive = Rules(RULES.tick,RULES.step,RULES.minimum,D("20"))
    rejected = executable_entry(book,now,decision.setup,D(110),RULES.tick,rules=expensive,
                                risk_budget=D(".15"),cash=D(15),db=db)
    assert rejected.reason == "LOW_DEPTH"


def test_settings_read_does_not_commit_open_fill_transaction():
    db = bot.database(":memory:")
    settings_store.init_runtime(db,now=1000)
    db.execute("BEGIN IMMEDIATE")
    signal_queue.set_value(db,"test-reservation","filled")
    assert settings_store.paper_settings(db)[0] == D(15)
    db.rollback()
    assert signal_queue.get(db,"test-reservation") is None
