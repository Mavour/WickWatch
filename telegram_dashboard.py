"""Owner dashboard views backed by the WickWatch journal."""
from calendar import monthcalendar
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from html import escape
import json

from paper import balance, daily_equity_key, ledger
from reporting import reply, stamp, stats as strategy_stats, trade_detail
from display import REASONS
import signal_queue
from strategy import DAY, WITA
from telegram_cards import Card, AMBER, MINT, RED
from settings_menu import View
from settings_store import PENDING_PROFILE

HOME = [("Menu","ui:menu")]
MENU = [[("Dashboard","ui:dashboard"),("Posisi","ui:positions")],
        [("Statistik","ui:stats all 0"),("Riwayat","ui:history 0")],
        [("Kalender P&L","ui:calendar"),("Pengaturan","ui:settings")],
        [("Health","ui:health")]]
PERIODS = {"7d":7,"30d":30,"all":0}


def value(raw):
    return D(raw) if raw is not None else None


def fmt(raw, digits=4, signed=False):
    if raw is None:
        return "N/A"
    return format(D(raw),f"{'+' if signed else ''}.{digits}f")


def price(raw):
    return f"{D(raw):.10g}" if raw is not None else "N/A"


def pnl(label,raw, digits=4):
    return label,fmt(raw,digits,True),None if raw is None else MINT if raw>=0 else RED


def row(label,raw):
    return label,str(raw),None


def card(mode,title,subtitle,rows,buttons,**kwargs):
    text = f"<b>{mode} · {escape(title)}</b>\n{escape(subtitle)}"
    text += "".join(f"\n{escape(k)}  {escape(v)}" for k,v,_ in rows)
    return Card(text,buttons,mode=mode,title=title,subtitle=subtitle,rows=rows,**kwargs)


def execution_card(db,key,event,note,venue):
    name = event.split(":")[0]
    data = json.loads(note) if note.startswith('{"note":') else {"note":note}
    detail = db.execute("""SELECT s.symbol,s.side,s.price,s.stop,s.tp1,s.tp2,s.sent_at,t.entry,
        m.leverage,m.margin FROM paper_signals s LEFT JOIN paper_trades t USING(id)
        LEFT JOIN paper_margin m USING(id) WHERE s.id=?""",(key,)).fetchone()
    if detail:
        symbol,side,reference,stop,tp1,tp2,sent,entry,lev,margin = detail
    else:
        symbol,side = data.get("symbol",key.split(":")[0]),data.get("side")
        stop,tp1,tp2 = (data.get(k) for k in ("stop","tp1","tp2"))
        reference = sent = entry = lev = margin = None
    cancelled = name in {"CANCELLED","EXPIRED","MISSED","REJECTED"}
    estimated = name == "ENTRY_READY" or cancelled
    if estimated:
        sizing = signal_queue.get(db,f"signal_sizing:{key}") or signal_queue.get(db,f"venue_sizing:{key}",{})
        lev,margin = sizing.get("leverage"),sizing.get("margin")
    if name == "ENTRY_READY":
        title,status = "SIGNAL","Menunggu fill"
        entry = None
    elif name == "FILLED":
        title,status = "ENTRY / FILLED", "Fill parsial · sisa IOC batal" if data.get("partial") else "Entry terisi"
    elif name in {"TP1","TP2","SL"}:
        title,status = name,"Posisi tersisa" if data.get("partial") else "Exit terisi"
    elif cancelled:
        title,status = "CANCELLED","Belum terisi · entry ditutup"
        entry = None
    else:
        title,status = "STATUS",{"BLOCKED":"Entry diblokir","PROTECTED":"SL dan target tercatat",
                                 "CLOSED":"Posisi ditutup terverifikasi",
                                 "UNVERIFIED":"Fill perlu diverifikasi"}.get(name,name)
    direction = {1:"LONG",-1:"SHORT"}.get(side,"")
    rows = [("Status",status,AMBER if cancelled or name in {"BLOCKED","UNVERIFIED"} else None)]
    if name in {"FILLED","TP1","TP2","SL"} and data.get("fill_price") is not None:
        rows += [row("Harga fill",price(data["fill_price"])),row("Qty fill",price(data["fill_qty"]))]
    if entry is not None and name != "FILLED":
        rows.append(row("Harga entry",price(entry)))
    elif reference is not None and name != "FILLED":
        rows.append(row("Acuan sinyal",price(reference)))
    if stop is not None:
        rows += [row("SL",price(stop)),row("TP1 / TP2",f"{price(tp1)} / {price(tp2)}")]
    if name == "ENTRY_READY":
        ready = db.execute("SELECT payload FROM execution_events WHERE signal_id=? AND kind='ENTRY_READY'",
                           (key,)).fetchone()
        if ready:
            setup = json.loads(ready[0])
            rows += [row("Timeframe","4H / 15m"),
                     row("Zona entry",f"{price(setup['entry_min'])} - {price(setup['entry_max'])}"),
                     row("R:R TP2 bruto",f"{D(setup['rr_gross']):.2f}R"),
                     row("R:R TP2 net estimasi",f"{D(setup['rr_net']):.2f}R"),
                     row("Valid sampai",stamp(setup["valid_until"])),
                     row("Invalidasi","SL / TP1, reclaim hilang, atau expiry")]
    if lev is not None or margin is not None:
        rows += [row("Leverage"+(" estimasi" if estimated else ""),f"CROSS {lev}x" if lev else "N/A"),
                 row("Margin estimasi USDT" if estimated else "Margin awal USDT",fmt(margin))]
    if name in {"TP1","TP2","SL"} and data.get("pnl") is not None:
        rows.append(pnl("P&L net fill USDT",D(data["pnl"])))
    if cancelled or name in {"BLOCKED","UNVERIFIED"}:
        reason = {
            "PRE_ENTRY_SL":"Harga kontrak menyentuh SL",
            "Entry window ended":"Jendela entry sudah berakhir",
            "IOC_NO_FILL":"IOC berakhir tanpa fill",
            "CRT_LEVELS_CHANGED":"Level berubah sejak sinyal",
            "LIVE_CANDLE_VETO":"Harga kontrak menyentuh TP1",
            "SIGNAL_BEFORE_ACTIVATION":"Sinyal mendahului aktivasi DEMO",
            "SL_UNCONFIRMED":"Exchange belum mengonfirmasi SL",
            "DAILY_LOSS":"Batas rugi harian tercapai",
        }.get(data["note"],REASONS.get(data["note"],data["note"]))
        rows.append(("Alasan",reason,AMBER))
    mode = f"{venue.upper()} MODE"
    view = card(mode,title,f"MONDAY CRT · {symbol} {direction}  ·  {stamp(data.get('stamp') or sent)}",
                rows,[[("Detail",f"ui:trade {key}"),*HOME]])
    view.caption = "MONDAY CRT · "+view.caption
    if cancelled:
        view.caption += "\n"+reason
    elif name == "ENTRY_READY" and note.startswith("["):
        # Preserve setup rationale in the photo caption and text fallback.
        rationale = next((line for line in note.splitlines() if line.startswith("Sweep ")),None)
        if rationale:
            view.caption += "\n"+rationale
    return view


def nav(command,index,count,label="Refresh"):
    controls = []
    if index:
        controls.append(("‹",f"ui:{command} {index-1}"))
    controls.append((label,f"ui:{command} {index}"))
    if index+1<count:
        controls.append(("›",f"ui:{command} {index+1}"))
    return controls


def index_of(raw,count):
    return min(max(0,int(raw)),max(0,count-1))


def positions(db):
    return db.execute("""SELECT s.id,s.symbol,s.side,t.status,t.qty,t.remaining,t.entry,t.mark,
        s.stop,s.tp1,s.tp2,t.risk,t.taker,t.slip,t.checked,m.leverage,m.margin,m.notional,m.liq_estimate
        FROM paper_signals s JOIN paper_trades t USING(id) LEFT JOIN paper_margin m USING(id)
        WHERE t.status IN ('OPEN','TP1_PARTIAL') ORDER BY t.filled_at,s.id""").fetchall()


def unrealized(item,venue):
    _,_,side,_,_,qty,entry,mark,_,_,_,_,fee,slip,*_ = item
    if venue!="paper" or side not in (-1,1) or None in (qty,entry,mark,fee,slip):
        return None
    mark = D(mark)*(1-side*D(slip))
    return D(qty)*(side*(mark-D(entry))-mark*D(fee))


def position(db, now, venue, mode, raw):
    items = positions(db)
    if not items:
        return card(mode,"Posisi","Belum ada posisi terbuka.",[],[[("Refresh","ui:positions")],HOME])
    index = index_of(raw,len(items))
    item = items[index]
    key,symbol,side,state,qty,left,entry,mark,sl,tp1,tp2,risk,_,_,checked,lev,margin,notional,liq = item
    direction = {1:"LONG",-1:"SHORT"}.get(side,"N/A")
    net = unrealized(item,venue)
    margin_left = D(margin)*D(left)/D(qty) if margin and left and qty and D(qty)>0 else None
    roe = net/margin_left if net is not None and margin_left else None
    tp = [D(v) for v, in db.execute("SELECT pnl FROM paper_fills WHERE trade_id=? AND kind='TP1'",(key,))]
    age = f"{now-checked}s" if checked and now>=checked else "N/A"
    rows = [pnl("uPnL net estimasi",net),
            row("ROE / margin sisa",f"{roe:+.2%}" if roe is not None else "N/A"),
            row("Leverage saat fill",f"CROSS {lev}x" if lev is not None else "N/A"),
            row("Margin awal / sisa",f"{fmt(margin)} / {fmt(margin_left)}"),
            row("Notional awal",fmt(notional)),
            row("Qty sisa / awal",f"{price(left)} / {price(qty)}"),
            row("Entry / mark",f"{price(entry)} / {price(mark)}"),
            row("SL",price(sl)),row("TP1 / TP2",f"{price(tp1)} / {price(tp2)}"),
            row("Likuidasi estimasi",price(liq)),row("Risiko awal USDT",fmt(risk)),
            pnl("TP1 net tercatat",sum(tp,D(0)) if tp else None),row("Umur quote",age)]
    return card(mode,f"{symbol}  {direction}",f"{state}  /  {index+1} dari {len(items)}  /  USDT",rows,
                [nav("positions",index,len(items)),[("Detail",f"ui:position_detail {key} {index}")],HOME])


def closed(db,left,right):
    trades = {}
    for key,symbol,at,amount in db.execute("""SELECT t.id,s.symbol,t.closed_at,f.pnl
        FROM paper_trades t JOIN paper_signals s USING(id) LEFT JOIN paper_fills f ON f.trade_id=t.id
        WHERE t.status='CLOSED' AND t.closed_at>=? AND t.closed_at<?
        ORDER BY t.closed_at,t.id,f.stamp""",(left,right)):
        if amount is None:
            continue
        if key not in trades:
            trades[key] = [symbol,at,D(0)]
        if amount is not None:
            trades[key][2] += D(amount)
    return trades


def performance(trades):
    curve = [D(0)]
    gross_win = gross_loss = peak = dd = D(0)
    wins = 0
    for _,_,net in trades:
        wins += net>0
        gross_win += max(D(0),net)
        gross_loss += max(D(0),-net)
        curve.append(curve[-1]+net)
        peak = max(peak,curve[-1])
        dd = max(dd,peak-curve[-1])
    count = len(curve)-1
    step = max(1,len(curve)//120)
    chart = curve[::step]
    if (len(curve)-1)%step:
        chart.append(curve[-1])
    return (pnl("Net P&L",curve[-1]) if count else row("Net P&L","N/A"),
            pnl("Profit",gross_win if count else None),pnl("Loss",-gross_loss if count else None),
            row("Win rate",f"{wins/count:.1%}" if count else "N/A"),row("Closed trades",count),
            row("Profit factor",fmt(gross_win/gross_loss,2) if gross_loss else "∞" if gross_win else "N/A"),
            row("Max drawdown",fmt(dd if count else None))),chart if count else []


def history(db, mode, raw, day=None):
    where,args = "",()
    if day:
        start = datetime(day.year,day.month,day.day,tzinfo=WITA).timestamp()
        where,args = "WHERE t.status='CLOSED' AND closed_at>=? AND closed_at<?",(start,start+DAY)
    count = db.execute("SELECT count(*) FROM paper_trades t "+where,args).fetchone()[0]
    page = index_of(raw,(count+4)//5)
    items = db.execute("""SELECT t.id,s.symbol,s.side,t.status,t.closed_at
        FROM paper_trades t JOIN paper_signals s USING(id) """+where+
        " ORDER BY "+("t.closed_at" if day else "s.sent_at")+" DESC,t.id DESC LIMIT 5 OFFSET ?",
        (*args,page*5)).fetchall()
    rows,links = [],[]
    for i,(key,symbol,side,status,_) in enumerate(items):
        name = f"{i+1}  {symbol}  "+{1:"LONG",-1:"SHORT"}.get(side,"")
        recorded = db.execute("SELECT 1 FROM paper_fills WHERE trade_id=? LIMIT 1",(key,)).fetchone()
        rows.append(pnl(name,ledger(db,key) if recorded else None) if status=="CLOSED" else row(name,status))
        links.append((str(i+1),f"ui:trade {key}"))
    command = f"day {day.isoformat()}" if day else "history"
    back = [("‹ Bulan",f"ui:calendar {str(day)[:7]}")] if day else HOME
    controls = ([links] if links else [])+[nav(command,page,(count+4)//5),back]
    if day:
        controls.append(HOME)
    if day:
        day_trades = closed(db,*args)
        day_net = sum((t[2] for t in day_trades.values()),D(0)) if day_trades else None
        rows.insert(0,pnl("Net tanggal",day_net))
    return card(mode,"Riwayat",f"{day.isoformat()} WITA  /  {count} closed" if day else
                f"{count} catatan  /  halaman {page+1}",rows,controls)


def calendar_view(db,mode,now,arg):
    current = datetime.fromtimestamp(now,WITA).date().replace(day=1)
    first = date.fromisoformat(arg+"-01") if arg else current
    previous = (first-timedelta(days=1)).replace(day=1)
    following = (first+timedelta(days=32)).replace(day=1)
    at = lambda d: datetime(d.year,d.month,d.day,tzinfo=WITA).timestamp()
    totals = defaultdict(lambda:D(0))
    for _,stamp,net in closed(db,at(first),at(following)).values():
        totals[datetime.fromtimestamp(stamp,WITA).day] += net
    weeks = monthcalendar(first.year,first.month)
    month = [[(d,fmt(totals[d],2,True) if d in totals else None) for d in week] for week in weeks]
    buttons = [[(str(d),f"ui:day {first:%Y-%m}-{d:02d} 0") if d else ("·","ui:noop") for d in week]
               for week in weeks]
    buttons += [[("‹",f"ui:calendar {previous:%Y-%m}"),("Bulan ini","ui:calendar"),
                 ("›",f"ui:calendar {following:%Y-%m}")],HOME]
    return card(mode,"Kalender P&L",f"{first:%Y-%m}  /  WITA  /  net closed",
                [pnl("Net bulan",sum(totals.values(),D(0))) if totals else row("Net bulan","N/A")],buttons,month=month)


def show(db,now,arg="menu"):
    bits = arg.split()
    command,*args = bits or ["menu"]
    venue = signal_queue.get(db,"venue",["paper"])[0]
    mode = f"{venue.upper()} MODE"
    try:
        if command=="menu":
            return card(mode,"WickWatch","Pusat kendali",[],MENU)
        if command=="positions":
            return position(db,now,venue,mode,args[0] if args else "0")
        if command=="position_detail" and len(args)==2:
            return View(f"<b>{mode}</b>\n"+trade_detail(db,args[0]),
                        [[("‹ Posisi",f"ui:positions {args[1]}")],HOME])
        if command=="trade" and len(args)==1:
            return View(f"<b>{mode}</b>\n"+trade_detail(db,args[0]),[HOME])
        if command=="history":
            return history(db,mode,args[0] if args else "0")
        if command=="day" and len(args)==2:
            return history(db,mode,args[1],date.fromisoformat(args[0]))
        if command=="calendar":
            return calendar_view(db,mode,now,args[0] if args else "")
        if command=="strategy_stats" and len(args)==1 and args[0] in PERIODS:
            return View(strategy_stats(db,now,args[0]),
                        [[(p,f"ui:strategy_stats {p}") for p in PERIODS],HOME])
        if command=="stats" and len(args)==2 and args[0] in PERIODS:
            window,raw = args
            trades = closed(db,now-PERIODS[window]*DAY if PERIODS[window] else 0,now+1)
            symbols = [None,*sorted({x[0] for x in trades.values()})]
            page = index_of(raw,len(symbols))
            stats,curve = performance(x for x in trades.values() if not page or x[0]==symbols[page])
            filters = [(p,f"ui:stats {p} 0") for p in PERIODS]
            return card(mode,"Statistik",f"{window.upper()}  /  {symbols[page] or 'Semua aset'}  /  net closed",stats,
                        [filters,nav(f"stats {window}",page,len(symbols),f"{page+1}/{len(symbols)}"),
                         [("Per strategi",f"ui:strategy_stats {window}")],HOME],curve=curve)
        if command=="dashboard":
            items = positions(db)
            if venue=="paper":
                cash = balance(db,now)
                marks = [unrealized(item,venue) for item in items]
                net = sum(marks,D(0)) if None not in marks else None
                equity = cash+net if net is not None else None
                anchor = value(signal_queue.get(db,daily_equity_key(db,now)))
                dd = max(D(0),anchor-equity) if None not in (anchor,equity) else None
                rows = [row("Equity USDT",fmt(equity)),row("Saldo ledger",fmt(cash)),
                        pnl("uPnL posisi",net),row("Drawdown WITA",fmt(dd))]
            else:
                account = signal_queue.get(db,"venue_balance",{})
                rows = [row("Equity USDT",fmt(account.get("equity"))),
                        row("Tersedia USDT",fmt(account.get("available")))]
                if account.get("stamp"):
                    rows.append(row("Umur snapshot",f"{max(0,now-account['stamp'])}s"))
            rows.append(row("Posisi terbuka",len(items)))
            return card(mode,"Dashboard","USDT",rows,
                        [[("Posisi","ui:positions"),("Strategi","ui:strategy_stats all"),("Refresh","ui:dashboard")],HOME])
        if command=="settings":
            buttons = [[("Terapkan Profil $15","cfg:apply15"),("Pengaturan","cfg:home")]] if venue=="paper" else []
            if buttons and signal_queue.get(db,PENDING_PROFILE):
                buttons.append([("Batalkan profil tertunda","cfg:cancel15")])
            return card(mode,"Pengaturan","Profil efektif dan parameter CRT",[],
                        buttons+[[("Strategies","cfg:strategies"),("Detail risiko","ui:risk")],HOME])
        if command=="health":
            health = signal_queue.get(db,"health",{})
            fresh = 0<=now-health.get("worker",0)<=30
            ws = health.get("ws",{})
            pending = db.execute("SELECT count(*) FROM execution_events WHERE consumed_at IS NULL").fetchone()[0]
            rows = [row("Worker","Aktif" if fresh else "Stale / belum aktif"),
                    row("WS book / trades",("Online" if ws.get("public") else "Offline")+" / "+
                        ("Online" if ws.get("market") else "Offline")),row("Antrean",pending)]
            return card(mode,"Health","Feed dan eksekusi",rows,
                        [[("Detail","ui:health_detail"),("Refresh","ui:health")],HOME])
        if command in ("risk","health_detail"):
            return View(reply(db,now,"risk" if command=="risk" else "health",""),[HOME])
    except (ValueError,OverflowError):
        return View("Halaman tidak tersedia.",[HOME])
    return View("Kembali ke menu WickWatch.",[HOME])
