"""Frozen walk-forward universe. Verify Binance monthly archives before replay."""
from concurrent.futures import ThreadPoolExecutor
from fetch_annual import fetch

UNIVERSE = tuple(s+"USDT" for s in ("XRP","DOGE","ADA","LINK","AVAX","LTC","DOT","SOL"))


def tasks():
    for symbol in UNIVERSE:
        for interval in ("15m","1m","fundingRate"):
            for i in range(8 if interval=="15m" else 11,36):
                yield symbol,interval,f"{2023+i//12}-{1+i%12:02d}"


if __name__=="__main__":
    failed = []
    with ThreadPoolExecutor(6) as pool, open(".venv/walk.sha256","w") as out:
        for name,digest in pool.map(fetch,tasks()):
            if digest:
                print(digest,name,file=out,flush=True)
            else:
                failed.append(name)
    if failed:
        raise SystemExit(f"Missing or invalid archives: {failed}")
