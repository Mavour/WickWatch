from decimal import Decimal as D

import pytest

import atr_guard
import bot
import paper_worker
from realtime import Book
import settings_store
import signal_queue
from strategy import Bar, STEP, monday
from test_worker import sample, RULES


def test_wilder_seed_and_rma():
    bars = [Bar(i*STEP,D(100+i),D(100-i),D(100)) for i in range(1,17)]
    result = atr_guard.wilder(bars,14)
    assert result == [D(17), (D(17)*13+32)/14]


def test_closed_only_and_stale_gap():
    bars,book,decision = sample()
    args = book.time,decision.setup,14,"15m",D(".75")
    base = atr_guard.snapshot(bars,*args)
    assert "15m" in base and "4h" in base
    future = Bar(bars[-1].end+STEP,D(1000),D(1),D(100))
    assert atr_guard.snapshot(bars+[future],*args) == base
    assert atr_guard.snapshot(bars[:-1],*args)["reason"] == "STALE_ATR_DATA"
    assert atr_guard.snapshot(bars[:50]+bars[51:],*args)["reason"] == "ATR_DATA_GAP"


@pytest.mark.parametrize("mode,expected",[("OFF",1),("SHADOW",1),("PAPER_FILTER",0)])
def test_promote_modes_keep_crt_levels(mode,expected):
    db = bot.database(":memory:")
    bars,original,decision = sample()
    now = original.time+2
    settings_store.init_runtime(db,now)
    # Use a wide enough synthetic PAPER risk budget to isolate this filter test.
    settings_store.update(db,{"capital":"100","max_margin_per_trade":"4",
                              "atr_mode":mode,"atr_threshold":"1.5"},now=now)
    key = f"METUSDT:{monday(now)}"
    quotes = Book(original.bid,original.ask,now,D(5),D(5),42)
    setup = decision.setup
    with db:
        paper_worker.promote(db,key,"METUSDT",now,quotes,RULES,decision,
                             (setup.confirmed,setup.retest,setup.expires),bars=bars)
    assert db.execute("SELECT COUNT(*) FROM execution_events WHERE kind='ENTRY_READY'").fetchone() == (expected,)
    row = db.execute("SELECT filtered FROM atr_audit").fetchone()
    assert row == (None if mode=="OFF" else (int(mode=="PAPER_FILTER"),))
    if expected:
        _,_,_,data = db.execute("SELECT event_id,symbol,kind,payload FROM execution_events").fetchone()
        assert '"stop_loss": "98.99"' in data and '"tp2": "110"' in data


def test_atr_menu_persists_and_venue_is_shadow(tmp_path):
    path = tmp_path/"atr.sqlite"
    db = bot.database(path)
    assert "Snapshot" in bot.command_reply(db,1000,"setting","atr")
    assert "PAPER_FILTER" in bot.command_reply(db,1000,"setting","atr_mode PAPER_FILTER")
    db.close()
    db = bot.database(path)
    assert settings_store.load(db)["atr_mode"] == "PAPER_FILTER"
    bars,book,decision = sample()
    with db:
        filtered,_ = atr_guard.observe(db,"live-check",book.time,bars,decision.setup,paper=False)
    assert not filtered
    assert db.execute("SELECT policy FROM atr_audit").fetchone()[0].startswith("SHADOW:")
