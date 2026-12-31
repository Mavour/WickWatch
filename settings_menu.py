"""Owner-only settings views. The Telegram router enforces the owner ID."""

from html import escape
import json
import settings_store as store
import signal_queue
from order_flow import STATES
from donchian import MONDAY, STRATEGIES
import shadow_signals


GROUPS = {
    "flow": ("Order Flow SHADOW",("flow_mode",)),
    "session": ("Session Context",("session_mode",*store.WINDOW_FIELDS)),
    "reaction": ("Reaction Quality",("reaction_mode",)),
    "strength": ("Relative Strength",("strength_mode",)),
    "news": ("News Risk",("news_mode",)),
    "risk": ("Modal dan risiko",("capital","risk_fraction","total_risk","daily_loss")),
    "margin": ("CROSS dan leverage",("margin_mode","max_margin_per_trade","min_leverage",
               "max_leverage","max_positions","liquidation_buffer","maintenance_margin_rate","maintenance_amount")),
    "cost": ("Eksekusi dan biaya",("entry_model","maker_fee","taker_fee","slippage",
             "funding_8h","depth_fraction","latency_seconds")),
    "atr": ("ATR volatility guard",("atr_mode","atr_period","atr_timeframe","atr_threshold")),
}


class View(str):
    def __new__(cls, text, buttons):
        result = super().__new__(cls, text)
        result.buttons = [[{"text":label,"callback_data":data} for label,data in row] for row in buttons]
        return result


def show(db, now, argument="", *, actor="owner"):
    venue = signal_queue.get(db,"venue",["paper"])[0]
    parts = argument.split(maxsplit=1)
    key = parts[0] if parts else ""
    back = [("‹ Pengaturan","cfg:home")]
    if key == "strategies":
        names = {MONDAY:"MONDAY CRT", **{sid:spec.badge for sid,spec in STRATEGIES.items()}}
        args = parts[1].split() if len(parts) == 2 else []
        feedback = ""
        if args:
            if len(args) != 2 or args[0] not in names or args[1] not in ("OFF","SHADOW","PAPER"):
                return "Pilihan strategi tidak dikenal."
            sid, selected = args
            if sid != MONDAY and selected == "PAPER":
                feedback = "PAPER Donchian terkunci. Validasi prospektif 60–90 hari, sampel memadai, net stres positif, PF dan drawdown sehat.\n"
            else:
                with db:
                    signal_queue.set_value(db,f"strategy:{sid}",selected)
        buttons, rows = [], []
        for sid, name in names.items():
            selected = shadow_signals.mode(db,sid)
            rows.append(f"{name} · {venue.upper() if sid == MONDAY and selected == 'PAPER' else selected}")
            buttons.append([(name,"cfg:strategies")])
            buttons.append([(label,f"cfg:strategies {sid} {state}") for label,state in (
                ("OFF","OFF"),("SHADOW","SHADOW"),
                (venue.upper() if sid == MONDAY else "🔒 PAPER","PAPER"))])
        return View("<b>Strategies</b>\n"+feedback+"\n".join(rows),buttons+[back])
    if venue != "paper":
        if key in ("","home"):
            return View(f"<b>{venue.upper()} · Pengaturan</b>",[[("Strategies","cfg:strategies")],[("‹ Menu","ui:menu")]])
        return "Menu ini mengatur PAPER. Konfigurasi venue ada di environment."
    values = store.load(db,now)
    if key in ("","home"):
        return View("<b>PAPER · Pengaturan</b>\nPilih pengaturan risiko atau eksekusi.",
                    [[("Strategies","cfg:strategies")],[("Terapkan Profil $15","cfg:apply15")]]
                    + ([[("Batalkan profil tertunda","cfg:cancel15")]] if signal_queue.get(db,store.PENDING_PROFILE) else [])
                    + [[(name,f"cfg:{group}")] for group,(name,_) in GROUPS.items()]
                    + [[("‹ Menu","ui:menu")]])
    if key == "profile":
        return View("Terapkan profil PAPER $15, CROSS 20×–50×, margin maks $0,40, "
                    "risiko total 1% dan batas rugi harian 2%?",[[("Terapkan","cfg:apply15")],back])
    if key == "apply15":
        try:
            result = store.reset_defaults(db,actor=actor,now=now)
        except ValueError as exc:
            return f"Perubahan ditolak · {escape(str(exc))}"
        return View("Profil PAPER $15 tersimpan." if result else
                    "Profil dijadwalkan setelah posisi PAPER selesai.",[back])
    if key == "cancel15":
        with db:
            signal_queue.set_value(db,store.PENDING_PROFILE,None)
        return View("Jadwal profil dibatalkan.",[back])
    if key in GROUPS:
        name, keys = GROUPS[key]
        body = "\n".join(f"{k} · <code>{escape(str(values[k]))}</code>" for k in keys)
        if key == "flow":
            counts = dict(db.execute("SELECT json_extract(snapshot,'$.flow.status'),count(*) "
                                     "FROM crt_audit WHERE json_type(snapshot,'$.flow')='object' GROUP BY 1"))
            body += "\n" + " · ".join(f"{status} {counts.get(status,0)}" for status in STATES)
        if key == "atr":
            policy = f"{values['atr_mode']}:{values['atr_timeframe']}:{values['atr_period']}:{values['atr_threshold']}"
            rows = db.execute("SELECT snapshot,filtered FROM atr_audit WHERE policy=?",(policy,)).fetchall()
            reasons = [json.loads(raw)["reason"] for raw,_ in rows]
            body += (f"\nSnapshot {len(rows)} · SL sempit {reasons.count('SL_NARROW')}"
                     f" · Tertahan filter {sum(filtered for _,filtered in rows)}"
                     f" · Data belum valid {sum(r not in ('OK','SL_NARROW') for r in reasons)}")
        return View(f"<b>{name}</b>\n{body}", [[(k,f"cfg:{k}")] for k in keys]+[back])
    if key not in store.DEFAULTS:
        return "Pengaturan tidak dikenal. Ketik /setting."
    if len(parts) == 2:
        try:
            values,_ = store.update(db,{key:parts[1]},actor=actor,now=now)
        except ValueError as exc:
            return f"Perubahan ditolak · {escape(str(exc))}"
    body = (f"<b>{key}</b> · <code>{escape(str(values[key]))}</code>\n"
            f"Ubah dengan <code>/setting {key} NILAI</code>")
    choices = store.ENUM_FIELDS.get(key)
    if key == "atr_threshold":
        choices = [".5",".75","1","1.5"]
    if key == "atr_period":
        choices = ["7","14","21","28"]
    if choices:
        return View(body, [[(v,f"cfg:{key} {v}") for v in sorted(choices)],back])
    default = store.DEFAULTS[key]
    return View(body, [[(f"Default {default}",f"cfg:{key} {default}")],back])
