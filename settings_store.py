"""Persisted runtime settings for PAPER/DEMO/LIVE control plane.

CRT strategy parameters are intentionally NOT configurable here.
"""
from __future__ import annotations

import json
import os
from decimal import Decimal as D, InvalidOperation
from datetime import datetime, timezone

import signal_queue
from contextlib import nullcontext

SETTINGS_KEY = "paper_settings"
SETTINGS_VERSION = 1
PENDING_PROFILE = "paper_profile_pending"

# Legacy env defaults (compat). Used only when no persisted setting exists and
# no owner env override is provided for that field.
LEGACY = {
    "capital": "100",
    "risk_fraction": "0.01",
    "maker_fee": "0.0002",
    "taker_fee": "0.0005",
    "slippage": "0.0002",
    "funding_8h": "0",
    "total_risk": "0.03",
    "daily_loss": "0.03",
    "depth_fraction": "0.25",
    "latency_seconds": "1",
    "entry_model": "market",
}

# New PAPER profile defaults (applied on first initialization when env not set).
CONTEXT_MODES = ("session_mode","reaction_mode","strength_mode","news_mode","flow_mode")
WINDOW_FIELDS = ("asia_window","london_window","new_york_window")
DEFAULTS = {
    **dict.fromkeys(CONTEXT_MODES,"SHADOW"),
    "asia_window":"Asia/Tokyo,09:00,17:00",
    "london_window":"Europe/London,08:00,16:30",
    "new_york_window":"America/New_York,09:30,16:00",
    "capital": "15",
    "margin_mode": "CROSS",
    "max_margin_per_trade": "0.40",
    "min_leverage": "20",
    "max_leverage": "50",
    "max_positions": "1",
    "risk_fraction": "0.01",
    "total_risk": "0.01",
    "daily_loss": "0.02",
    "entry_model": "market",
    "maker_fee": "0.0002",
    "taker_fee": "0.0005",
    "slippage": "0.0002",
    "funding_8h": "0",
    "depth_fraction": "0.25",
    "latency_seconds": "1",
    "liquidation_buffer": "0.02",
    "maintenance_margin_rate": "0.005",
    "maintenance_amount": "0",
    "atr_mode": "SHADOW",
    "atr_period": "14",
    "atr_timeframe": "15m",
    "atr_threshold": "1",
}

ENV_MAP = {
    "capital": "PAPER_CAPITAL",
    "risk_fraction": "PAPER_RISK",
    "maker_fee": "PAPER_MAKER",
    "taker_fee": "PAPER_TAKER",
    "slippage": "PAPER_SLIPPAGE",
    "funding_8h": "PAPER_FUNDING_8H",
    "total_risk": "PAPER_TOTAL_RISK",
    "daily_loss": "PAPER_DAILY_LOSS",
    "depth_fraction": "PAPER_DEPTH_FRACTION",
    "latency_seconds": "PAPER_LATENCY_SECONDS",
    "entry_model": "PAPER_ENTRY_MODEL",
    "max_margin_per_trade": "PAPER_MAX_MARGIN_PER_TRADE",
    "min_leverage": "PAPER_MIN_LEVERAGE",
    "max_leverage": "PAPER_MAX_LEVERAGE",
    "max_positions": "PAPER_MAX_POSITIONS",
    "liquidation_buffer": "PAPER_LIQUIDATION_BUFFER",
    "maintenance_margin_rate": "PAPER_MAINTENANCE_MARGIN_RATE",
    "maintenance_amount": "PAPER_MAINTENANCE_AMOUNT",
    "atr_mode": "PAPER_ATR_MODE",
    "atr_period": "PAPER_ATR_PERIOD",
    "atr_timeframe": "PAPER_ATR_TIMEFRAME",
    "atr_threshold": "PAPER_ATR_THRESHOLD",
}

DECIMAL_FIELDS = {
    "capital","max_margin_per_trade","risk_fraction","total_risk","daily_loss",
    "maker_fee","taker_fee","slippage","funding_8h","depth_fraction","latency_seconds",
    "liquidation_buffer","maintenance_margin_rate","maintenance_amount","atr_threshold",
}
INT_FIELDS = {"min_leverage","max_leverage","max_positions","atr_period"}
ENUM_FIELDS = {
    **dict.fromkeys(CONTEXT_MODES,{"OFF","SHADOW"}),
    "margin_mode": {"CROSS"},
    "entry_model": {"market","limit_ioc"},
    "atr_mode": {"OFF","SHADOW","PAPER_FILTER"},
    "atr_timeframe": {"15m","4h"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings_audit(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 stamp INTEGER NOT NULL,
 actor TEXT NOT NULL,
 scope TEXT NOT NULL,
 key TEXT NOT NULL,
 old_value TEXT,
 new_value TEXT,
 reason TEXT);
CREATE INDEX IF NOT EXISTS settings_audit_stamp ON settings_audit(stamp,id);
"""

def _dec(value, name):
    try:
        v = D(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"Invalid {name}")
    if not v.is_finite():
        raise ValueError(f"Invalid {name}")
    return v

def _env_raw(name):
    env = ENV_MAP.get(name)
    if not env:
        return None
    raw = os.getenv(env)
    if raw is None or raw.strip() == "":
        return None
    return raw.strip()

def _canon_decimal(raw, name):
    d = _dec(raw, name)
    # canonical plain string (no exponent)
    s = format(d.normalize(), 'f')
    # normalize -0
    if s == '-0':
        s = '0'
    # keep at least one decimal for values like 0E-1? normalize handles; trim ugly cases
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    if s == '':
        s = '0'
    return s

def _coerce(name, raw):
    if name in WINDOW_FIELDS:
        return str(raw)
    if name in INT_FIELDS:
        v = _dec(raw, name)
        if v != v.to_integral_value():
            raise ValueError(f"Invalid {name}")
        return int(v)
    if name in ENUM_FIELDS:
        v = str(raw).strip()
        if name == "margin_mode":
            v = v.upper()
        if name == "entry_model":
            v = v.lower()
        if name == "atr_mode" or name in CONTEXT_MODES:
            v = v.upper()
        if v not in ENUM_FIELDS[name]:
            raise ValueError(f"Invalid {name}")
        return v
    return _canon_decimal(raw, name)

def validate(settings):
    s = dict(DEFAULTS)
    s.update(settings or {})
    out = {}
    for k in DEFAULTS:
        out[k] = _coerce(k, s[k])
    if D(out["capital"]) <= 0: raise ValueError("Invalid capital")
    if not (0 < D(out["risk_fraction"]) <= 1): raise ValueError("Invalid risk_fraction")
    if not (0 < D(out["total_risk"]) <= 1): raise ValueError("Invalid total_risk")
    if not (0 < D(out["daily_loss"]) <= 1): raise ValueError("Invalid daily_loss")
    for k in ("maker_fee","taker_fee","slippage","maintenance_margin_rate"):
        if not (0 <= D(out[k]) < 1): raise ValueError(f"Invalid {k}")
    if not -1 < D(out["funding_8h"]) < 1: raise ValueError("Invalid funding_8h")
    if D(out["maintenance_amount"]) < 0: raise ValueError("Invalid maintenance_amount")
    if D(out["depth_fraction"]) <= 0 or D(out["depth_fraction"]) > 1: raise ValueError("Invalid depth_fraction")
    if D(out["latency_seconds"]) < 0: raise ValueError("Invalid latency_seconds")
    if D(out["max_margin_per_trade"]) <= 0: raise ValueError("Invalid max_margin_per_trade")
    if D(out["liquidation_buffer"]) < 0 or D(out["liquidation_buffer"]) >= 1: raise ValueError("Invalid liquidation_buffer")
    if int(out["min_leverage"]) < 1 or int(out["max_leverage"]) < 1 or int(out["min_leverage"]) > int(out["max_leverage"]):
        raise ValueError("Invalid leverage range")
    if int(out["max_leverage"]) > 125: raise ValueError("Invalid max_leverage")
    if int(out["max_positions"]) < 1 or int(out["max_positions"]) > 20: raise ValueError("Invalid max_positions")
    if not 2 <= out["atr_period"] <= 28: raise ValueError("Invalid atr_period (2–28)")
    if D(out["atr_threshold"]) not in (D(".5"),D(".75"),D(1),D("1.5")):
        raise ValueError("Invalid atr_threshold")
    if D(out["risk_fraction"]) > D(out["total_risk"]):
        raise ValueError("risk_fraction exceeds total_risk")
    return out

def _has_history(db):
    for table in ("paper_fills","paper_trades","paper_signals","decisions","deliveries","execution_events"):
        try:
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                return True
        except Exception:
            continue
    return False

def _initial_settings(now=None, *, profile="runtime", db=None):
    # Runtime: honor owner-configured env values; else new profile defaults for fresh DB.
    # Legacy compat: preserve old defaults when history exists and no env override.
    out = dict(DEFAULTS)
    use_legacy_base = profile == "legacy" or (db is not None and _has_history(db) and profile != "force_new")
    base = LEGACY if use_legacy_base else DEFAULTS
    for name in out:
        raw = _env_raw(name)
        if raw is not None:
            out[name] = raw
        else:
            out[name] = base.get(name, DEFAULTS[name])
    out = validate(out)
    out["_version"] = SETTINGS_VERSION
    out["_initialized_at"] = int(now if now is not None else datetime.now(timezone.utc).timestamp())
    out["_capital_epoch"] = out["_initialized_at"]
    out["_capital_origin"] = "env" if _env_raw("capital") is not None else ("legacy" if use_legacy_base else "default")
    out["_profile"] = "legacy" if use_legacy_base else "paper15"
    return out

def ensure(db, now=None, *, profile="runtime"):
    with (nullcontext() if db.in_transaction else db):
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        current = signal_queue.get(db, SETTINGS_KEY)
        if current is None:
            current = _initial_settings(now, profile=profile, db=db)
            signal_queue.set_value(db, SETTINGS_KEY, current)
        else:
            merged = dict(DEFAULTS)
            merged.update(current)
            merged = validate(merged)
            for k,v in current.items():
                if k.startswith('_'):
                    merged[k] = v
            merged.setdefault('_version', SETTINGS_VERSION)
            if merged != current:
                signal_queue.set_value(db, SETTINGS_KEY, merged)
            current = merged
        return current

def init_runtime(db, now=None):
    """Create settings row on first runtime boot. Honors env; fresh DB gets new profile."""
    return ensure(db, now, profile="runtime")

def load(db, now=None):
    return ensure(db, now)

def get(db, name, default=None, now=None):
    return ensure(db, now).get(name, default)

def cashflow_epoch(profile):
    if "_cashflow_epoch" in profile:
        return int(profile["_cashflow_epoch"])
    return int(profile["_capital_epoch"]) if profile.get("_capital_origin") == "owner" else -1


def update(db, changes, *, actor="owner", reason="telegram:/setting", now=None):
    now = int(now if now is not None else datetime.now(timezone.utc).timestamp())
    with (nullcontext() if db.in_transaction else db):
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        current = ensure(db, now)
        new = dict(current)
        applied = {}
        for k, v in (changes or {}).items():
            if k not in DEFAULTS:
                raise ValueError(f"Unknown setting: {k}")
            if k in WINDOW_FIELDS:
                from crt_context import window
                try:
                    next(window(str(v),now))
                except (LookupError,ValueError,OSError):
                    raise ValueError("Gunakan Zona/IANA,HH:MM,HH:MM dengan batas 15 menit") from None
            new[k] = v
        new = validate(new)
        for k,v in current.items():
            if k.startswith('_') and k not in ('_version',):
                new.setdefault(k, v)
        new['_version'] = SETTINGS_VERSION
        # capital epoch tracking (no history reset)
        if str(new['capital']) != str(current.get('capital')):
            if db.execute("SELECT 1 FROM paper_trades WHERE status IN ('OPEN','TP1_PARTIAL') LIMIT 1").fetchone():
                raise ValueError("Tutup semua posisi PAPER sebelum mengubah modal")
            new['_cashflow_epoch'] = cashflow_epoch(current)
            new['_capital_epoch'] = now
            new['_capital_origin'] = 'owner'
        for k in DEFAULTS:
            if str(new[k]) != str(current.get(k)):
                applied[k] = {"old": current.get(k), "new": new[k]}
                db.execute("INSERT INTO settings_audit(stamp,actor,scope,key,old_value,new_value,reason) VALUES (?,?,?,?,?,?,?)",
                           (now, actor, "paper", k, str(current.get(k)), str(new[k]), reason))
        if applied:
            if "capital" in applied:
                from paper import daily_equity_key
                old_key = daily_equity_key(db,now)
                anchor = signal_queue.get(db,old_key)
                killed = signal_queue.get(db,"daily_kill") == old_key
            signal_queue.set_value(db, SETTINGS_KEY, new)
            if "capital" in applied:
                new_key = daily_equity_key(db,now)
                if anchor is not None:
                    basis_key = ":".join(old_key.split(":")[:2])+":loss_basis"
                    if signal_queue.get(db,basis_key) is None:
                        signal_queue.set_value(db,basis_key,anchor)
                    signal_queue.set_value(db,new_key,D(anchor)+D(new["capital"])-D(current["capital"]))
                if killed:
                    signal_queue.set_value(db,"daily_kill",new_key)
        return new, applied

def reset_defaults(db, *, actor="owner", reason="telegram:/setting reset", now=None):
    with (nullcontext() if db.in_transaction else db):
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if signal_queue.get(db,"venue",["paper"])[0] != "paper":
            raise ValueError("Profil ini hanya untuk PAPER")
        if db.execute("SELECT 1 FROM paper_trades WHERE status IN ('OPEN','TP1_PARTIAL') LIMIT 1").fetchone():
            signal_queue.set_value(db,PENDING_PROFILE,actor)
            return None
        result = update(db,DEFAULTS,actor=actor,reason=reason,now=now)
        signal_queue.set_value(db,PENDING_PROFILE,None)
        return result


def apply_pending_profile(db,now):
    if not signal_queue.get(db,PENDING_PROFILE):
        return
    if db.execute("SELECT 1 FROM paper_trades WHERE status IN ('OPEN','TP1_PARTIAL') LIMIT 1").fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        actor = signal_queue.get(db,PENDING_PROFILE)
        if actor:
            reset_defaults(db,actor=actor,now=now)


def legacy_settings():
    # Exact legacy env behavior for compatibility/tests.
    def _s(name, default):
        value = D(os.getenv("PAPER_" + name, default))
        if not value.is_finite():
            raise ValueError(f"Invalid PAPER_{name}")
        return value
    capital, risk = _s("CAPITAL", LEGACY['capital']), _s("RISK", LEGACY['risk_fraction'])
    maker, taker = _s("MAKER", LEGACY['maker_fee']), _s("TAKER", LEGACY['taker_fee'])
    slip, funding = _s("SLIPPAGE", LEGACY['slippage']), _s("FUNDING_8H", LEGACY['funding_8h'])
    if capital <= 0 or not 0 < risk <= 1 or not all(0 <= x < 1 for x in (maker, taker, slip)):
        raise ValueError("Invalid paper risk or cost settings")
    return capital, risk, maker, taker, slip, funding

def legacy_limits():
    def _s(name, default):
        value = D(os.getenv("PAPER_" + name, default))
        if not value.is_finite():
            raise ValueError(f"Invalid PAPER_{name}")
        return value
    values = (_s("TOTAL_RISK", LEGACY['total_risk']), _s("DAILY_LOSS", LEGACY['daily_loss']),
              _s("DEPTH_FRACTION", LEGACY['depth_fraction']), _s("LATENCY_SECONDS", LEGACY['latency_seconds']))
    if not all(0 < x <= 1 for x in values[:3]) or values[3] < 0:
        raise ValueError("Invalid paper execution limits")
    return values

def _stored(db):
    return signal_queue.get(db, SETTINGS_KEY)

def paper_settings(db=None, now=None):
    if db is None:
        return legacy_settings()
    s = _stored(db)
    if s is None:
        return legacy_settings()
    s = validate(s)
    return (D(s['capital']), D(s['risk_fraction']), D(s['maker_fee']), D(s['taker_fee']), D(s['slippage']), D(s['funding_8h']))

def paper_limits(db=None, now=None):
    if db is None:
        return legacy_limits()
    s = _stored(db)
    if s is None:
        return legacy_limits()
    s = validate(s)
    return (D(s['total_risk']), D(s['daily_loss']), D(s['depth_fraction']), D(s['latency_seconds']))

def entry_model(db=None, now=None):
    if db is None:
        mode = os.getenv("PAPER_ENTRY_MODEL", LEGACY['entry_model'])
        if mode not in ("market","limit_ioc"):
            raise ValueError("PAPER_ENTRY_MODEL must be market or limit_ioc")
        return mode
    s = _stored(db)
    if s is None:
        return entry_model(None, now)
    s = validate(s)
    return s['entry_model']

def runtime_config(db=None, now=None):
    """Full config for runtime/UI. Uses stored row when present, else legacy env."""
    if db is None:
        s = dict(DEFAULTS)
        # reflect legacy env where present
        for name in s:
            raw = _env_raw(name)
            if raw is not None:
                s[name] = raw
            elif name in LEGACY:
                s[name] = LEGACY[name]
        return validate(s)
    s = _stored(db)
    if s is None:
        # not initialized; show legacy-compatible view
        return runtime_config(None, now)
    return ensure(db, now)
