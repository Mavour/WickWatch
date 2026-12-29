from datetime import datetime
from decimal import Decimal as D
from io import BytesIO
from unittest.mock import Mock, patch

from PIL import Image

import bot
import paper
import reporting
import settings_store as store
import signal_queue
from strategy import WITA
from telegram_dashboard import closed, performance, show
from telegram_cards import Card

NOW = int(datetime(2026,12,30,2,0,tzinfo=WITA).timestamp())


def trade(db,key,symbol,status,stamp=NOW,with_margin=False):
    db.execute("""INSERT INTO paper_signals(id,symbol,side,sent_at,stop,tp1,tp2)
                 VALUES (?,?,1,?,'95','110','120')""",(key,symbol,stamp-2))
    db.execute("""INSERT INTO paper_trades(id,status,filled_at,closed_at,entry,qty,remaining,
                  risk,mark,checked,taker,slip) VALUES (?,?,?,?,'100','2','1','.15','105',?,'0.0005','0.0002')""",
               (key,status,stamp-1,stamp if status=="CLOSED" else None,stamp-1))
    if with_margin:
        db.execute("INSERT INTO paper_margin VALUES (?,25,'0.4','200','93')",(key,))


def buttons(view):
    return {b["callback_data"] for row in view.buttons for b in row}


def test_profile_deferred_and_keeps_cashflow():
    db = bot.database(":memory:")
    store.init_runtime(db,NOW-100)
    store.update(db,{"capital":"20","atr_mode":"PAPER_FILTER",
                     **dict.fromkeys(store.CONTEXT_MODES,"OFF")},now=NOW-99)
    with db:
        trade(db,"id","SOLUSDT","TP1_PARTIAL",NOW-50)
        paper.fill(db,"id","ENTRY",NOW-50,100,2,".1",0,"-.1")
        paper.fill(db,"id","TP1",NOW-40,110,1,".055",0,"9.945")
    assert paper.balance(db,NOW)==D("29.845")
    msg = bot.command_reply(db,NOW,"setting","apply15")
    assert "dijadwalkan" in msg and store.load(db)["capital"]=="20"
    with db:
        db.execute("UPDATE paper_trades SET status='UNVERIFIED' WHERE id='id'")
    assert paper.balance(db,NOW)==D("29.845")
    store.apply_pending_profile(db,NOW+1)
    assert signal_queue.get(db,store.PENDING_PROFILE) is None
    cfg = store.load(db)
    assert cfg["capital"]=="15" and cfg["_capital_epoch"]==NOW+1
    assert cfg["atr_mode"]=="SHADOW" and all(cfg[k]=="SHADOW" for k in store.CONTEXT_MODES)
    assert paper.balance(db,NOW+1)==D("24.845")
    assert closed(db,0,NOW+2)=={}
    with db:
        paper.daily_blocked(db,NOW+2)
        key = paper.daily_equity_key(db,NOW+2)
        assert key.endswith(f":{NOW+1}")
        assert signal_queue.get(db,key)=="24.845"
        signal_queue.set_value(db,key,"25")
    assert "0.1550" in reporting.reply(db,NOW+2,"paper","")


def test_position_cards_show_actual_leverage_and_legacy_na():
    db = bot.database(":memory:")
    with db:
        trade(db,"SOLUSDT:1","SOLUSDT","TP1_PARTIAL",with_margin=True)
        trade(db,"BTCUSDT:2","BTCUSDT","OPEN")
        paper.fill(db,"SOLUSDT:1","TP1",NOW-1,110,1,".055",0,"9.945")
    legacy = show(db,NOW,"positions 0")
    assert "BTCUSDT" in legacy and "Leverage saat fill  N/A" in legacy and "CROSS" not in legacy
    pos = show(db,NOW,"positions 1")
    assert all(x in pos for x in ("CROSS 25x","0.4000 / 0.2000","200.0000","9.9450","1s","93","TP1_PARTIAL"))
    assert "ui:position_detail SOLUSDT:1 1" in buttons(pos)
    assert "ui:positions 1" in buttons(show(db,NOW,"position_detail SOLUSDT:1 1"))
    with db:
        signal_queue.set_value(db,"venue",["demo"])
    demo = show(db,NOW,"positions 0")
    assert "DEMO MODE" in demo and "uPnL net estimasi  N/A" in demo


def test_dashboard_navigation_calendar_wita_and_png():
    db = bot.database(":memory:")
    with db:
        for idx in range(6):
            trade(db,str(idx),"SOLUSDT" if idx else "BTCUSDT","CLOSED",NOW-idx)
            paper.fill(db,str(idx),"SL",NOW-idx,100,1,".05",0,"-1" if idx else "2")
        trade(db,"yesterday","ADAUSDT","CLOSED",NOW-3*3600)
        paper.fill(db,"yesterday","TP2",NOW-3*3600,100,1,".05",0,"4")
    home = bot.command_reply(db,NOW,"menu")
    assert len(buttons(home))==7
    for action in buttons(home):
        view = show(db,NOW,action[3:])
        assert isinstance(view,Card) and "ui:menu" in buttons(view)
        with Image.open(BytesIO(view.photo)) as image:
            assert image.format=="PNG" and image.width==720 and image.height<=1024
            image.resize((360,image.height//2)).load()
        assert len(view.photo)<180_000
        assert all(len(b.encode())<=64 for b in buttons(view))
    month = show(db,NOW,"calendar")
    assert "ui:calendar 2026-11" in buttons(month) and "ui:calendar 2027-01" in buttons(month)
    day = show(db,NOW,"day 2026-12-30 0")
    assert "6 closed" in day and "Net tanggal  -3.0000" in day
    assert "ui:day 2026-12-30 1" in buttons(day)
    assert "4.0000" in show(db,NOW,"day 2026-12-29 0")
    assert "ui:history 1" in buttons(show(db,NOW,"history 0"))
    assert "BTCUSDT" in show(db,NOW,"stats all 2")
    stats,curve = performance(closed(db,0,NOW+1).values())
    assert curve[-1]==D(1)
    assert ("Max drawdown","5.0000",None) in stats


def test_telegram_photo_upload_and_owner(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID","42")
    api = Mock(return_value={"message_id":19})
    monkeypatch.setattr(bot,"telegram_call",api)
    db = bot.database(":memory:")
    message = show(db,NOW)
    assert bot.telegram_sender()(message)==19
    assert api.call_args.args==("fake","sendPhoto")
    assert api.call_args.kwargs["photo"].startswith(b"\x89PNG")
    api.reset_mock()
    base = {"id":"123","data":"ui:calendar","message":{"chat":{"type":"private","id":42}}}
    api.return_value = [{"update_id":idx,"callback_query":dict(base,**{"from":{"id":actor}})}
                        for idx,actor in [(1,24),(2,42)]]
    send = Mock(return_value=20)
    bot.poll_status(db,"fake","42",send,0)
    send.assert_called_once()
    assert "Kalender" in send.call_args.args[0]


def test_multipart_request_keeps_png_and_buttons():
    response = BytesIO(b'{"ok":true,"result":{"message_id":1}}')
    with patch.object(bot,"urlopen",return_value=response) as network:
        result = bot.telegram_call("fake","sendPhoto",chat_id="42",photo=b"\x89PNG",
                                   reply_markup='{"inline_keyboard":[]}')
    req = network.call_args.args[0]
    assert result["message_id"]==1 and "multipart/form-data" in req.get_header("Content-type")
    assert b'name="photo"; filename="wickwatch.png"' in req.data and b"\x89PNG" in req.data
    assert b'name="reply_markup"' in req.data and b'{"inline_keyboard":[]}' in req.data
