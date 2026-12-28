"""Verify and cache the fixed 12-month CRT study in the local .venv folder."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import sleep
from urllib.request import urlopen
from zipfile import ZipFile

from context_replay import SYMBOLS


def fetch(task):
    symbol,interval,date = task
    freq = "monthly" if len(date)==7 else "daily"
    if interval=="fundingRate":
        directory = f"fundingRate/{symbol}"
    else:
        directory = f"klines/{symbol}/{interval}"
    name = f"{symbol}-{interval}-{date}.zip"
    target = Path(".venv")/name
    url = f"https://data.binance.vision/data/futures/um/{freq}/{directory}/{name}"
    for attempt in range(3):
        try:
            if target.exists():
                data = target.read_bytes()
            else:
                with urlopen(url,timeout=45) as response:
                    data = response.read()
            with urlopen(url+".CHECKSUM",timeout=30) as response:
                digest = response.read().decode().split()[0]
            if sha256(data).hexdigest()!=digest:
                raise ValueError("checksum mismatch")
            with ZipFile(BytesIO(data)) as z:
                if z.testzip() is not None:
                    raise ValueError("bad zip")
            if not target.exists():
                target.write_bytes(data)
            return name,digest
        except Exception as exc:
            if attempt==2 or getattr(exc,"code",None)==404:
                print(name,exc,flush=True)
                return name,None
            sleep(2)


if __name__=="__main__":
    tasks = []
    for interval in ("15m","1m"):
        dates = [f"2026-12-{i:02d}" for i in range(26,0,-1)]
        dates += ["2025-12"] + [f"2026-{i:02d}" for i in range(1,12)]
        if interval=="15m":
            dates.append("2025-11")
        tasks.extend((symbol,interval,date) for date in dates for symbol in SYMBOLS)
    failures = []
    with ThreadPoolExecutor(6) as pool, open(".venv/annual.sha256","w") as out:
        for name,digest in pool.map(fetch,tasks):
            if digest:
                print(digest,name,file=out,flush=True)
            else:
                failures.append(name)
    if failures:
        raise SystemExit(f"{len(failures)} archives missing or invalid")
