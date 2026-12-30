from dataclasses import replace
from datetime import datetime
from decimal import Decimal as D
import json
from unittest.mock import Mock

import pytest

import bot
from binance_execution import BinanceExecution, client_id
from paper import PaperExecution
import paper_worker
import signal_queue
from strategy import Bar, Setup, STEP, WITA, pre_entry_stop
from telegram_cards import Card
from telegram_dashboard import execution_card
from test_venue import scenario
from test_venue_recovery import open_scenario
from test_worker import RULES, queue, sample


def test_met_short_1322_wita_spread_is_not_contract_touch():
    now = int(datetime(2026,12,30,13,22,tzinfo=WITA).timestamp())
    retest = now//STEP*STEP
    setup = Setup(-1,retest-STEP,D(".1624"),D(".162"),D(".162"),stop=D(".1625"),retest=retest)
    _,book,_ = sample(True)
    spread = replace(book,bid=D(".1624"),ask=D(".1625"),time=now)
    candle = Bar(retest+STEP,D(".1624"),D(".1621"),D(".1624"))
    code,proof = pre_entry_stop(setup,now,spread,[("CONTRACT_KLINE_LIVE",candle)])
    assert (code,proof["source"],proof["high"]) == ("PRE_ENTRY_SPREAD_HOLD","BOOK_ASK",D(".1624"))
    assert pre_entry_stop(setup,now,replace(spread,time=now-4),[("CONTRACT_KLINE_LIVE",candle)]) == (None,None)
    code,proof = pre_entry_stop(setup,now,spread,[("CONTRACT_KLINE_LIVE",candle._replace(high=setup.stop))])
    assert (code,proof["source"],proof["trigger"]) == ("PRE_ENTRY_SL","CONTRACT_KLINE_LIVE",D(".1625"))


@pytest.mark.parametrize("short",[False,True])
@pytest.mark.parametrize("contract_touch",[False,True])
def test_worker_holds_or_cancels_with_evidence_and_recovers(tmp_path, short, contract_touch):
    bars,book,decision = sample(short)
    setup = decision.setup
    path = tmp_path/"stop.sqlite"
    db = bot.database(path)
    queue(db,book,decision)
    # An older quote-only veto has no source proof and cannot poison the new revalidation.
    with db:
        db.execute("INSERT INTO pre_entry_veto VALUES (?,?)",("METUSDT",setup.confirmed))
    now = book.time+2
    spread = replace(book,time=now,bid=book.bid if short else setup.stop,
                     ask=setup.stop if short else book.ask)
    adverse = setup.stop+setup.side*RULES.tick*(0 if contract_touch else 1)
    live = Bar((now//STEP+1)*STEP,adverse if short else book.ask,
               book.bid if short else adverse,book.bid if short else book.ask)
    paper_worker.process(db,"METUSDT",RULES,now,bars,live,spread,PaperExecution(),
                         quotes_source="WS",stop_market_data=lambda:dict(last=book.bid,last_time_ms=now*1000,
                            last_source="WS_AGG_TRADE",mark=book.ask,mark_time_ms=now*1000,mark_source="REST"))
    code,stamp,raw = db.execute("SELECT code,stamp,payload FROM pre_entry_stop_audit").fetchone()
    proof = json.loads(raw)
    assert stamp==now and proof["working_type"]=="CONTRACT_PRICE" and proof["book_source"]=="WS"
    assert D(proof["mark"])==book.ask and D(proof["last"])==book.bid
    assert proof["source"]==("CONTRACT_KLINE_LIVE" if contract_touch else "BOOK_ASK" if short else "BOOK_BID")
    assert code==("PRE_ENTRY_SL" if contract_touch else "PRE_ENTRY_SPREAD_HOLD")
    assert db.execute("SELECT status FROM paper_trades").fetchone()[0] == ("CANCELLED" if contract_touch else "WAIT_FILL")
    db.close()
    db = bot.database(path)
    stale = replace(spread,time=now-4)
    paper_worker.process(db,"METUSDT",RULES,now+1,bars,None,stale,PaperExecution())
    paper_worker.process(db,"METUSDT",RULES,now+2,bars,None,replace(book,time=now+2),PaperExecution())
    assert db.execute("SELECT status FROM paper_trades").fetchone()[0] == ("CANCELLED" if contract_touch else "OPEN")
    db.close()


@pytest.mark.parametrize("short",[False,True])
def test_demo_final_ioc_recheck_holds_book_spike_then_cancels_on_venue_contract(short):
    db,key,bars,book,decision,api,adapter = scenario(short)
    setup = decision.setup
    original = api.call
    contract_touch = False

    def call(method,**p):
        if method == "klines":
            hi = setup.stop if short and contract_touch else setup.stop-RULES.tick if short else book.ask
            lo = setup.stop if not short and contract_touch else setup.stop+RULES.tick if not short else book.bid
            return [[p["startTime"],"0",str(hi),str(lo),str(setup.quote)]]
        if method == "book":
            quote = original(method,**p)
            quote["askPrice" if short else "bidPrice"] = str(setup.stop)
            return quote
        return original(method,**p)

    api.call = call
    adapter.advance(db,"METUSDT",book.time,decision,bars,book,rules=RULES)
    assert db.execute("SELECT status FROM paper_trades").fetchone()==("WAIT_FILL",)
    assert db.execute("SELECT code FROM pre_entry_stop_audit").fetchone()==("PRE_ENTRY_SPREAD_HOLD",)
    contract_touch = True
    adapter.advance(db,"METUSDT",book.time,decision,bars,book,rules=RULES)
    assert db.execute("SELECT status FROM paper_trades").fetchone()==("CANCELLED",)
    assert not any(method=="order" for method,_ in api.requests)


def test_signal_and_cancel_cards_have_no_fill_or_fake_loss():
    bars,book,decision = sample(True)
    db = bot.database(":memory:")
    key = f"METUSDT:{bot.monday(book.time)}"
    with db:
        signal_queue.publish(db,key,"METUSDT",book.time,decision,sizing=dict(leverage=20,margin=".4"))
    signal_queue.consume(db,book.time)
    with db:
        signal_queue.terminate_pending(db,key,"CANCELLED",book.time+3,"PRE_ENTRY_SL")
    send = Mock(return_value=5)
    paper_worker.flush_notices(db,send)
    signal,cancel = [call.args[0] for call in send.call_args_list]
    assert all(isinstance(view,Card) and view.photo.startswith(b"\x89PNG") for view in (signal,cancel))
    assert all("P&L" not in view and "Harga fill" not in view for view in (signal,cancel))
    assert "CROSS 20x" in signal and "0.4000" in signal
    assert "Harga kontrak menyentuh SL" in cancel and "PAPER MODE" in cancel
    assert [[b["text"] for b in row] for row in cancel.buttons] == [["Detail","Menu"]]


def test_demo_cards_use_confirmed_fill_batches_and_server_price():
    db,key,book,_,api,adapter,mode = open_scenario()
    adapter.recover(db,"METUSDT",book.time+1,RULES)
    tp1 = api.protects[client_id(mode.name,key,"TP1")]
    order = int(tp1["actualOrderId"])
    api.fills = [dict(id=57,orderId=order,price="105.13",qty=".25",commission="0.01",
                      commissionAsset="USDT",realizedPnl="0.5",time=book.time*1000)]
    api.qty = D(".25")
    tp1["algoStatus"] = "FINISHED"
    BinanceExecution(mode,api).recover(db,"METUSDT",book.time+2,RULES)
    event,note = db.execute("SELECT event,note FROM execution_notices WHERE event LIKE 'TP1:%'").fetchone()
    view = execution_card(db,key,event,note,"demo")
    assert "DEMO MODE · TP1" in view and "105.13" in view and "+0.4900" in view
    BinanceExecution(mode,api).recover(db,"METUSDT",book.time+3,RULES)
    assert db.execute("SELECT COUNT(*) FROM execution_notices WHERE event LIKE 'TP1:%'").fetchone()==(1,)


def test_pre_entry_spread_hold_does_not_delay_an_open_paper_stop():
    bars,book,decision = sample(True)
    db = bot.database(":memory:")
    queue(db,book,decision)
    execution = PaperExecution()
    paper_worker.process(db,"METUSDT",RULES,book.time+2,bars,None,replace(book,time=book.time+2),execution)
    assert db.execute("SELECT status FROM paper_trades").fetchone()==("OPEN",)
    stop_book = replace(book,ask=decision.setup.stop,time=book.time+4,sequence=2)
    events = paper_worker.process(db,"METUSDT",RULES,stop_book.time,bars,None,stop_book,execution,
                                  stop_market_data=Mock(side_effect=AssertionError("active exit must not wait on REST")))
    assert events[0][1]=="SL"
    assert db.execute("SELECT COUNT(*) FROM pre_entry_stop_audit").fetchone()==(0,)
    note = db.execute("SELECT note FROM execution_notices WHERE event='SL'").fetchone()[0]
    view = execution_card(db,"METUSDT:test","SL",note,"paper")
    assert "P&amp;L net fill USDT  -" in view
