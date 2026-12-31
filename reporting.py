"""Telegram views based on the persisted paper ledger."""

from collections import Counter
from datetime import datetime
from decimal import Decimal as D
from html import escape
import json

from paper import balance, daily_equity_key, equity, ledger
from risk import MARGIN_FRACTION, STOP_STRESS, limits, settings
import signal_queue
import shadow_signals
from donchian import MONDAY, STRATEGIES, VERSION as DONCHIAN_VERSION
from strategy import DAY, WEEK, WITA


def stamp(value):
    return datetime.fromtimestamp(value, WITA).strftime("%d/%m %H:%M WITA") if value else "—"


def number(value):
    return f"{D(value):.10g}" if value is not None else "—"


def trade_detail(db, key):
    rejection = db.execute("SELECT stamp,reason FROM entry_rejections WHERE id=? "
                           "ORDER BY seq DESC LIMIT 1",(key,)).fetchone()
    row = db.execute("""SELECT symbol,side,sent_at,price,stop,tp1,tp2,status,entry,filled_at,
                     closed_at,risk,reason FROM paper_signals JOIN paper_trades USING(id)
                     WHERE id=?""", (key,)).fetchone()
    week = key.rsplit(":",1)[-1]
    week = int(week) if week.isdecimal() and len(week)<=11 else 0
    incident = db.execute("SELECT a.code,a.stamp,a.payload FROM pre_entry_stop_audit a "
                          "LEFT JOIN paper_signals s ON s.id=? "
                          "WHERE a.symbol=COALESCE(s.symbol,?) AND (a.reclaim=s.confirmed OR "
                          "(s.id IS NULL AND a.reclaim>=? AND a.reclaim<?)) "
                          "ORDER BY a.stamp DESC LIMIT 1",(key,key.split(":")[0],week,week+WEEK)).fetchone()
    stop_note = ""
    if incident:
        code,at,payload = incident
        data = json.loads(payload)
        stop_note = (f"\nAudit {escape(code)} · {stamp(at)} · {escape(data['source'])}"
                     f"\nBid/ask {number(data.get('bid'))} / {number(data.get('ask'))}"
                     f" · Last/mark {number(data.get('last'))} / {number(data.get('mark'))}"
                     f"\nHigh/low {number(data.get('high'))} / {number(data.get('low'))}"
                     f" · SL {number(data.get('stop'))} ({escape(data['working_type'])})")
    if not row:
        if rejection:
            return (f"<b>{signal_queue.get(db,'venue',['paper'])[0].upper()} MODE · {escape(key)}</b>\n"
                    f"Penolakan terakhir {stamp(rejection[0])} · {escape(rejection[1])}"+stop_note)
        return "Trade tidak ditemukan. Lihat /trades."
    symbol, side, sent, signal, stop, tp1, tp2, state, entry, filled, closed, risk, reason = row
    direction = {1: "LONG", -1: "SHORT"}.get(side, "—")
    lines = [f"<b>{escape(symbol)} · {direction} · {state}</b>\n<code>{escape(key)}</code>",
             f"Sinyal {stamp(sent)} · {number(signal)} USDT",
             f"Fill {stamp(filled)} · {number(entry)} USDT",
             f"SL {number(stop)} · TP1 {number(tp1)} · TP2 {number(tp2)}",
             f"Selesai {stamp(closed)}" + (f" · {escape(reason)}" if reason else "")]
    if rejection:
        lines.append(f"Penolakan terakhir {stamp(rejection[0])} · {escape(rejection[1])}")
    margin = db.execute("SELECT leverage,margin,liq_estimate FROM paper_margin WHERE id=?",(key,)).fetchone()
    if margin:
        lines.append(f"CROSS {margin[0]}× · Margin {number(margin[1])} USDT · Liq estimasi {number(margin[2])}")
    atr = db.execute("SELECT policy,snapshot FROM atr_audit WHERE signal_id=? "
                     "ORDER BY stamp DESC,rowid DESC LIMIT 1",(key,)).fetchone()
    if atr:
        info = json.loads(atr[1])
        value = info.get(info["timeframe"])
        suffix = f" · SL {D(value['sl_atr']):.2f} ATR" if value else ""
        lines.append(f"ATR {escape(atr[0])} · {escape(info['reason'])}{suffix}")
    if signal_queue.get(db,"venue",["paper"])[0] != "paper":
        for role,cid,exchange,state in db.execute(
                "SELECT role,client_id,exchange_id,status FROM venue_orders WHERE signal_id=? ORDER BY rowid",(key,)):
            lines.append(f"{role} · {escape(exchange or cid)} · {escape(state)}")
        attempt = db.execute("SELECT stamp FROM venue_orders WHERE signal_id=? AND role='ENTRY'",
                             (key,)).fetchone()
        if attempt and sent and filled:
            lines.append(f"Latensi sinyal ke fill {max(0,filled-sent)}s · Intent {stamp(attempt[0])}")
    net = ledger(db, key)
    if state in ("OPEN", "TP1_PARTIAL", "CLOSED"):
        lines.append(f"Net tercatat {net:+.4f} USDT" + (f" · {net/D(risk):+.2f}R" if risk and D(risk)>0 else ""))
    fills = db.execute("SELECT kind,stamp,price,qty,fee,funding FROM paper_fills WHERE trade_id=? "
                       "ORDER BY stamp,rowid", (key,)).fetchall()
    if fills:
        if len(fills) > 12:
            lines.append(f"{len(fills)-12} catatan awal tersimpan di SQLite.")
        for kind, at, price, qty, fee, funding in fills[-12:]:
            lines.append(f"{stamp(at)} · {kind} · {number(price)} × {number(qty)}"
                         f" · fee {D(fee):.4f} · funding {D(funding):+.4f} USDT")
    return "\n".join(lines)+stop_note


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
            f" · Pending {counts['PENDING']+counts['WAIT_FILL']}\n"
            f"Cancelled {counts['CANCELLED']} · Expired/Missed {counts['EXPIRED']+counts['MISSED']} "
            f"· Rejected {counts['REJECTED']} · Open {counts['OPEN']+counts['TP1_PARTIAL']} · Closed {n}\n"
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
    rejects = db.execute("SELECT count(DISTINCT id) FROM entry_rejections WHERE stamp>=?",(cutoff,)).fetchone()[0]
    lines = [f"<b>Statistik · {window}</b>"]
    venue = signal_queue.get(db,"venue",["paper"])[0].upper()
    lines.append(f"<b>MONDAY CRT · {venue} · {signal_queue.VERSION}</b>\n" + metrics(db, rows)
                 + f"\nKandidat dengan penolakan {rejects}")
    for sid, spec in STRATEGIES.items():
        (signals, fills, rejected, n), closed, fees, carry, stress_cost = shadow_signals.results(db,sid,cutoff)
        up = sum(p for p,_ in closed if p > 0)
        down = -sum(p for p,_ in closed if p < 0)
        pf = f"{up/down:.2f}" if down else ("∞" if up else "—")
        net, peak, dd = D(0), D(0), D(0)
        for pnl,_ in closed:
            net += pnl
            peak = max(peak,net)
            dd = max(dd,peak-net)
        wr = f"{sum(p>0 for p,_ in closed)/n:.1%}" if n else "—"
        exp = f"{sum(p/r for p,r in closed)/n:+.2f}R" if n else "—"
        lines.append(f"<b>{spec.badge} · SHADOW · {DONCHIAN_VERSION}</b>\n"
                     f"Sinyal {signals} · Fill {fills} · Rejected {rejected or 0} · Closed {n or 0}\n"
                     f"Net {net:+.4f} · Max DD {dd:.4f} USDT · Win {wr} · PF {pf} · Expectancy {exp}\n"
                     f"Fee {fees:.4f} · Funding {carry:+.4f} USDT\n"
                     f"Net stres estimasi {net-stress_cost:+.4f} USDT (fill yang sama)")
    lines.append("P&amp;L dan drawdown memakai trade closed. Biaya termasuk entry yang masih terbuka.")
    return "\n\n".join(lines)


def fmt_drawdown(anchor,equity):
    return f"{max(D(0),D(anchor)-equity):.4f}" if anchor is not None else "N/A"


def reply(db, now, command, arg):
    venue = signal_queue.get(db,"venue",["paper"])[0]
    label = f"{venue.upper()} MODE"
    if command in ("pause","resume"):
        paused = command == "pause"
        with db:
            signal_queue.set_value(db,"paused",paused)
        block = signal_queue.get(db,"venue_block")
        return (f"<b>{label} · Entry dijeda</b>\nPosisi terbuka tetap dipantau." if paused else
                f"<b>{label} · Entry dilanjutkan sesuai batas risiko</b>\n" +
                (f"Blokir keselamatan tetap aktif · {escape(str(block))}" if block
                 else "Batas risiko harian tetap berlaku."))
    if command == "risk":
        if venue != "paper":
            from execution_mode import load
            mode = load()
            account = signal_queue.get(db,"venue_balance",{})
            current = (f"\nEquity {number(account['equity'])} · Free {number(account['available'])}"
                       f" · Margin awal {number(account.get('initial_margin'))}"
                       f" · Cap {number(account.get('cap'))} USDT\nSnapshot {stamp(account['stamp'])}"
                       if account else "")
            return (f"<b>{label} · Risiko</b>\nRisiko per trade dan total {mode.risk:.2%}"
                    f" · Margin {mode.exposure:.2%} dari equity\n"
                    f"Rugi harian {mode.daily_loss:.2%} · CROSS 20–{mode.leverage}× · Maks 1 posisi"
                    f" · Stres SL {STOP_STRESS:.2%}" + current)
        total,daily,depth,latency = limits(db, now)
        from settings_store import runtime_config
        from risk import _paper_runtime
        import config
        profile = _paper_runtime(db,now)
        indicators = runtime_config(db,now)
        capital,risk,maker,fee,slip,funding = settings(db, now)
        funding_note = "asumsi 0" if not funding else f"asumsi {funding:+.4%}/8 jam"
        shadow = ", ".join(f"{name} {indicators[name+'_mode']}"
                           for name in ("atr","flow","reaction","session","strength","news"))
        current = equity(db,now)
        return (f"<b>PAPER MODE · Risiko</b>\nModal {capital:f} · Saldo {balance(db,now):.4f}"
                f" · Equity {current:.4f} USDT\n"
                f"Risiko per posisi {min(risk,D('.01')):.2%} · Total {min(total,D('.01')):.2%}"
                f" · Batas rugi harian {min(daily,D('.02')):.2%}\n"
                f"Latensi {latency:f}s · Maksimum {depth:.0%} kedalaman bid/ask\n"
                f"{profile['margin_mode']} {profile['min_leverage']}–{profile['max_leverage']}×"
                f" · Margin max {max(D(0),current)*MARGIN_FRACTION:.4f} USDT"
                f" ({MARGIN_FRACTION:.2%}) · Maks 1 posisi\n"
                f"Buffer liq {D(profile['liquidation_buffer']):.2%} · MMR model {D(profile['maintenance_margin_rate']):.3%}"
                f" · Maintenance amount {profile['maintenance_amount']}\n"
                f"{profile['entry_model']} · Maker {maker:.3%} · Taker {fee:.3%} · Slippage {slip:.3%}\n"
                f"Funding {funding_note}\n"
                f"CRT Senin UTC · 4H / 15m · min {config.MIN_R}R · Zona {D(config.BAND):.1%}\n"
                f"Retest {config.RETEST_SECONDS//3600} jam · Expiry {config.ENTRY_SECONDS//60} menit"
                f" · Spread maks {D(config.MAX_SPREAD):.1%}\n"
                f"ATR {indicators['atr_period']} / {indicators['atr_timeframe']} / {indicators['atr_threshold']}×\n{shadow}")
    if command == "health":
        health = signal_queue.get(db,"health",{})
        pending = db.execute("SELECT COUNT(*) FROM execution_events WHERE consumed_at IS NULL").fetchone()[0]
        status = "aktif" if 0 <= now-health.get("worker",0) <= 30 else "belum aktif / stale"
        source = health.get("source","—")
        book_stamp = health.get("last_quote",0)
        last = f"{now-book_stamp}s" if book_stamp else "—"
        ws = health.get("ws",{})
        extra = (f"\nUser stream {'online' if health.get('account_ws') else 'offline'} · "
                 f"Blokir {escape(str(signal_queue.get(db,'venue_block','—')))}" if venue != "paper" else "")
        return (f"<b>{label} · Health</b>\nWorker {status} · Queue {pending}\n"
                f"WS book {'online' if ws.get('public') else 'offline'} · trades "
                f"{'online' if ws.get('market') else 'offline'}\n"
                f"Sumber {source} · Umur quote {last} · Error {health.get('error','—')}" + extra)
    if command == "trade":
        return trade_detail(db, arg) if arg else "Contoh /trade METUSDT:1797811200. Lihat /trades."
    if command == "stats":
        if arg not in ("", "7d", "30d", "all"):
            return "Gunakan /stats 7d, /stats 30d atau /stats all."
        return stats(db, now, arg or "all")
    if command == "trades":
        lines = [f"<b>{label} · 10 trade terakhir</b>"]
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
    if venue != "paper":
        positions = [f"<code>{escape(key)}</code> · {state} · Sisa {number(qty)} · Mark {number(mark)}"
                     for key,state,qty,mark in db.execute("SELECT id,status,remaining,mark FROM paper_trades "
                                                        "WHERE status IN ('OPEN','TP1_PARTIAL')")]
        account = signal_queue.get(db,"venue_balance",{})
        summary = (f"Saldo tersedia {account['available']} · Equity {account['equity']} USDT\n"
                   f"Snapshot {stamp(account['stamp'])}\n") if account and command == "paper" else ""
        return f"<b>{label}</b>\n"+summary+("\n".join(positions) or "Belum ada posisi terkonfirmasi.")
    cash = balance(db)
    pnl = D(0)
    positions = []
    for key,side,entry,remaining,mark,taker,slip,checked in db.execute(
        "SELECT id,side,entry,remaining,mark,taker,slip,checked FROM paper_trades "
        "JOIN paper_signals USING(id) WHERE status IN ('OPEN','TP1_PARTIAL')"):
        qty, mark, entry = D(remaining), D(mark), D(entry)
        exit_price = mark*(1-side*D(slip))
        unrealized = qty*(side*(exit_price-entry)-exit_price*D(taker))
        pnl += unrealized
        positions.append(f"<code>{escape(key)}</code> · {unrealized:+.4f} USDT · Quote {stamp(checked)}")
    if command == "positions":
        return "<b>PAPER MODE · Posisi</b>\n" + ("\n".join(positions) or "Belum ada posisi open.")
    anchor = signal_queue.get(db,daily_equity_key(db,now))
    drawdown = fmt_drawdown(anchor,cash+pnl)
    return (f"<b>PAPER MODE · Portfolio</b>\nSaldo {cash:.4f} · Equity {cash+pnl:.4f} USDT\n"
            f"Cashflow ledger {cash-settings(db, now)[0]:+.4f} · Unrealized {pnl:+.4f} USDT\n"
            f"Drawdown dari awal hari {drawdown} USDT\n"
            f"Posisi open {len(positions)}\n" + "\n".join(positions))
