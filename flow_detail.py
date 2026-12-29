"""Bounded-memory reconciliation against a Binance USD-M daily aggTrades ZIP."""
import argparse
import csv
from decimal import Decimal as D
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

from context_replay import read, epoch
from strategy import DAY, STEP


def reconcile(rows,bars):
    volumes = {b.end:[D(0),D(0)] for b in bars}
    previous = None
    for row in rows:
        if not row[0].isdigit():
            continue
        trade_id, qty, stamp, maker = int(row[0]),D(row[2]),int(row[5]),row[6].lower()
        if previous and trade_id==previous[0]:
            if row!=previous[1]:
                raise ValueError("Conflicting aggregate trade duplicate")
            continue
        if previous and (trade_id!=previous[0]+1 or stamp<int(previous[1][5])):
            raise ValueError(f"Trade gap or ordering error at {trade_id}")
        if maker not in ("true","false") or not qty.is_finite() or qty<=0:
            raise ValueError("Invalid aggregate trade")
        previous = trade_id,row
        end = (stamp//(STEP*1000)+1)*STEP
        if end not in volumes:
            raise ValueError("Aggregate trade outside candle coverage")
        volumes[end][maker=="true"] += qty
    if previous is None:
        raise ValueError("Empty trade archive")
    return [{"end":b.end,"buy_error":str(volumes[b.end][0]-b.taker_buy),
              "sell_error":str(volumes[b.end][1]-(b.volume-b.taker_buy))}
            for b in bars]


if __name__=="__main__":
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("date")
    parser.add_argument("zip",type=Path)
    args = parser.parse_args()
    at = epoch(args.date)
    bars = read(args.zip.parent,args.symbol,at,at+DAY,"15m")
    with ZipFile(args.zip) as z, z.open(args.zip.stem+".csv") as stream:
        result = reconcile(csv.reader(TextIOWrapper(stream)),bars)
    print(json.dumps(dict(symbol=args.symbol,date=args.date,bars=len(result),
                          exact=sum(D(r["buy_error"])==D(r["sell_error"])==0 for r in result),
                          differences=[r for r in result if D(r["buy_error"]) or D(r["sell_error"])])))
