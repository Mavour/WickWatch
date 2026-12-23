"""Environment-only venue selection. No fallback between venues."""

from dataclasses import dataclass, field
from contextlib import contextmanager
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import sqlite3
import time


@dataclass(frozen=True)
class Mode:
    name: str
    database: str
    rest: str = ""
    stream: str = ""
    key: str = field(default="", repr=False)
    secret: str = field(default="", repr=False)
    account: str = ""
    activated: int = 0
    risk: Decimal = Decimal(0)
    exposure: Decimal = Decimal(0)
    daily_loss: Decimal = Decimal(0)
    leverage: int = 0
    fee: Decimal = Decimal(0)


def load(now=None):
    name = os.getenv("EXECUTION_MODE","paper").strip().lower()
    if name == "paper":
        return Mode("paper","telegram.sqlite")
    if name not in ("demo","live"):
        raise ValueError("EXECUTION_MODE must be paper, demo or live")
    prefix = "BINANCE_" + name.upper() + "_"
    key, secret, account = (os.getenv(prefix+suffix,"").strip()
                            for suffix in ("API_KEY","API_SECRET","ACCOUNT_UID"))
    owner = os.getenv("TELEGRAM_CHAT_ID","").strip()
    if not all((key,secret,account)) or not account.isdecimal() or not owner.isdecimal():
        raise ValueError(f"{name}: venue credentials, account UID and owner required")
    other = "BINANCE_LIVE_" if name == "demo" else "BINANCE_DEMO_"
    if key == os.getenv(other+"API_KEY") or secret == os.getenv(other+"API_SECRET"):
        raise ValueError("DEMO and LIVE credentials must be distinct")
    activation = int(os.getenv(prefix+"ACTIVATED_AT","0"))
    current = int(time.time()) if now is None else now
    if not 0 < activation <= current:
        raise ValueError("Explicit activation timestamp required")
    if name == "live" and (os.getenv("LIVE_TRADING_ENABLED") != "true"
            or os.getenv("LIVE_DEMO_VERIFIED") != "true"
            or os.getenv("LIVE_OWNER_APPROVAL") != f"{owner}:{account}:{activation}"):
        raise ValueError("LIVE locked")
    values = [Decimal(os.environ[prefix+suffix]) for suffix in
              ("RISK_FRACTION","EXPOSURE_FRACTION","DAILY_LOSS_FRACTION","TAKER_FEE")]
    leverage = int(os.environ[prefix+"MAX_LEVERAGE"])
    if not all(v.is_finite() and 0 < v <= 1 for v in values[:3]) or not (
            values[3].is_finite() and 0 <= values[3] < 1 and 1 <= leverage <= 125):
        raise ValueError("Invalid venue risk limits")
    rest, stream = (("https://demo-fapi.binance.com","wss://demo-fstream.binance.com") if name == "demo"
                    else ("https://fapi.binance.com","wss://fstream.binance.com"))
    return Mode(name,f"telegram-{name}.sqlite",rest,stream,key,secret,account,activation,
                *values[:3],leverage,values[3])


def bind(db, mode):
    import signal_queue
    identity = [mode.name,mode.account,hashlib.sha256(mode.key.encode()).hexdigest()] if mode.name != "paper" else ["paper",""]
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = signal_queue.get(db,"venue")
        if current and current != identity:
            raise ValueError("Database bound to another venue/account")
        if not current and mode.name != "paper":
            for table in ("paper_signals","execution_events","entry_candidates","decisions","deliveries"):
                if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    raise ValueError("Venue requires an empty unbound database")
        signal_queue.set_value(db,"venue",identity)


def verify_switch(path):
    target = Path(path).resolve()
    for name in ("telegram.sqlite","telegram-demo.sqlite","telegram-live.sqlite"):
        other = target.with_name(name)
        if other == target or not other.is_file():
            continue
        with sqlite3.connect(other.as_uri()+"?mode=ro",uri=True) as db:
            exists = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "paper_trades" in exists and db.execute("SELECT 1 FROM paper_trades WHERE "
                    "status IN ('OPEN','TP1_PARTIAL','PENDING','WAIT_FILL') LIMIT 1").fetchone():
                raise ValueError(f"Open position or pending signal in {name}")
            if "execution_events" in exists and db.execute(
                    "SELECT 1 FROM execution_events WHERE consumed_at IS NULL LIMIT 1").fetchone():
                raise ValueError(f"Outstanding events in {name}")
            if "venue_orders" in exists and db.execute("SELECT 1 FROM venue_orders "
                    "WHERE status IN ('INTENT','NEW','PARTIALLY_FILLED','TRIGGERING','MISSING_UNCONFIRMED') LIMIT 1").fetchone():
                raise ValueError(f"Outstanding venue orders in {name}")


@contextmanager
def worker_lock(path):
    file = Path(path).resolve().with_name("wickwatch-executor.lock")
    with file.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        verify_switch(path)
        yield
