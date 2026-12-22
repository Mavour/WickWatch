"""Telegram views based on the persisted paper ledger."""

from collections import Counter
from datetime import datetime
from decimal import Decimal as D
from html import escape

from paper import balance, ledger
from strategy import DAY, WITA


def stamp(value):
    return datetime.fromtimestamp(value, WITA).strftime("%d/%m %H:%M WITA") if value else "—"


def number(value):
    return f"{D(value):.10g}" if value is not None else "—"


def trade_detail(db, key):
    row = db.execute("""SELECT symbol,side,sent_at,price,stop,tp1,tp2,status,entry,filled_at,
                     closed_at,risk,reason FROM paper_signals JOIN paper_trades USING(id)
                     WHERE id=?""", (key,)).fetchone()
    if not row:
        return "Trade tidak ditemukan. Lihat /trades."
    symbol, side, sent, signal, stop, tp1, tp2, state, entry, filled, closed, risk, reason = row
    direction = {1: "LONG", -1: "SHORT"}.get(side, "—")
    lines = [f"<b>{escape(symbol)} · {direction} · {state}</b>\n<code>{escape(key)}</code>",
             f"Sinyal {stamp(sent)} · {number(signal)} USDT",
             f"Fill {stamp(filled)} · {number(entry)} USDT",
             f"SL {number(stop)} · TP1 {number(tp1)} · TP2 {number(tp2)}",
             f"Selesai {stamp(closed)}" + (f" · {escape(reason)}" if reason else "")]
    net = ledger(db, key)
    if state in ("OPEN", "CLOSED"):
        lines.append(f"Net tercatat {net:+.4f} USDT · {net/D(risk):+.2f}R")
    fills = db.execute("SELECT kind,stamp,price,qty,fee,funding FROM paper_fills WHERE trade_id=? "
                       "ORDER BY stamp,rowid", (key,)).fetchall()
    if fills:
        if len(fills) > 12:
            lines.append(f"{len(fills)-12} catatan awal tersimpan di SQLite.")
        for kind, at, price, qty, fee, funding in fills[-12:]:
            lines.append(f"{stamp(at)} · {kind} · {number(price)} × {number(qty)}"
                         f" · fee {D(fee):.4f} · funding {D(funding):+.4f} USDT")
    return "\n".join(lines)


def metrics(db, rows):
    counts = Counter(r[1] for r in rows)
    closed = [(key, D(risk), ledger(db,key)) for key,state,risk,_,_ in rows if state == "CLOSED"]
    wins = sum(net > 0 for _,_,net in closed)
    losses = sum(net < 0 for _,_,net in closed)
    n = len(closed)
    up = sum(net for _,_,net in closed if net > 0)
    down = -sum(net for _,_,net in closed if net < 0)
    factor = f"{up/down:.2f}" if down else ("∞" if up else "—")
    net = sum((net for _,_,net in closed), D(0))
    realized, peak, drawdown, fees, total_fee = D(0), D(0), D(0), D(0), D(0)
    for _,_,pnl in closed:
        realized += pnl
        peak = max(peak, realized)
        drawdown = max(drawdown, peak-realized)
    for key,state,_,_,_ in rows:
        cost = sum((D(fee) for fee, in db.execute(
            "SELECT fee FROM paper_fills WHERE trade_id=?", (key,))), D(0))
        total_fee += cost
        if state == "CLOSED":
            fees += cost
    return (f"Sinyal {len(rows)-counts['LEGACY']} · Filled {sum(r[3] is not None for r in rows)}"
            f" · Pending {counts['PENDING']}\n"
            f"Cancelled/Missed {counts['CANCELLED']}/{counts['MISSED']} · Open {counts['OPEN']} · Closed {n}\n"
            f"Unverified {counts['UNVERIFIED']} · Legacy {counts['LEGACY']}\n"
            f"W/L/BE {wins}/{losses}/{n-wins-losses} · Win rate {f'{wins/n:.1%}' if n else '—'} (n={n})\n"
            f"Expectancy {f'{sum(p/r for _,r,p in closed)/n:+.2f}R' if n else '—'} · PF {factor}\n"
            f"Fee total {total_fee:.4f} · Fee closed {fees:.4f} USDT\n"
            f"Net {net:+.4f} · Max DD {drawdown:.4f} USDT")


def stats(db, now, window):
    cutoff = now - {"7d": 7, "30d": 30}.get(window, 0)*DAY if window != "all" else 0
    rows = db.execute("""SELECT id,status,risk,filled_at,symbol FROM paper_signals
        JOIN paper_trades USING(id) WHERE COALESCE(sent_at,0)>=?
        ORDER BY closed_at,id""", (cutoff,)).fetchall()
    lines = [f"<b>Statistik paper · {window}</b>\n" + metrics(db, rows)]
    for symbol in sorted({r[4] for r in rows}):
        lines.append(f"<b>{escape(symbol)}</b>\n" + metrics(db, [r for r in rows if r[4] == symbol]))
    lines.append("Periode berdasarkan waktu sinyal. P&amp;L dan drawdown saldo closed dihitung dari trade "
                 "CLOSED terverifikasi. Breakeven masuk sampel tanpa dihitung sebagai win. TP1 pada posisi open belum dihitung.")
    return "\n\n".join(lines)


def reply(db, now, command, arg):
    if command == "trade":
        return trade_detail(db, arg) if arg else "Contoh /trade METUSDT:1797811200. Lihat /trades."
    if command == "stats":
        if arg not in ("", "7d", "30d", "all"):
            return "Gunakan /stats 7d, /stats 30d atau /stats all."
        return stats(db, now, arg or "all")
    if command == "trades":
        lines = ["<b>10 paper trade terakhir</b>"]
        for key,state,entry,stop,risk in db.execute(
            "SELECT id,status,entry,stop,risk FROM paper_trades JOIN paper_signals USING(id) "
            "ORDER BY sent_at DESC,id DESC LIMIT 10"):
            exit_row = db.execute("SELECT price FROM paper_fills WHERE trade_id=? AND kind IN ('TP1','TP2','SL') "
                                  "ORDER BY stamp DESC LIMIT 1", (key,)).fetchone()
            net = ledger(db,key)
            result = f"{net:+.4f} USDT · {net/D(risk):+.2f}R" if state == "CLOSED" else "—"
            lines.append(f"<code>{escape(key)}</code> · {state}\nEntry {number(entry)} · SL {number(stop)}"
                         f" · Exit {number(exit_row[0] if exit_row else None)} · {result}")
        return "\n\n".join(lines + ["Detail dengan /trade ID"])
    cash = balance(db)
    pnl = D(0)
    positions = []
    for key,side,entry,remaining,mark,taker,slip,checked in db.execute(
        "SELECT id,side,entry,remaining,mark,taker,slip,checked FROM paper_trades "
        "JOIN paper_signals USING(id) WHERE status='OPEN'"):
        qty, mark, entry = D(remaining), D(mark), D(entry)
        exit_price = mark*(1-side*D(slip))
        unrealized = qty*(side*(exit_price-entry)-exit_price*D(taker))
        pnl += unrealized
        positions.append(f"<code>{escape(key)}</code> · {unrealized:+.4f} USDT · Quote {stamp(checked)}")
    from risk import settings
    return (f"<b>Paper trading</b>\nSaldo {cash:.4f} · Equity {cash+pnl:.4f} USDT\n"
            f"Realized P&amp;L {cash-settings()[0]:+.4f} · Unrealized {pnl:+.4f} USDT\n"
            f"Posisi open {len(positions)}\n" + "\n".join(positions))
