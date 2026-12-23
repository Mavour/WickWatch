"""Account events are an additional confirmation/reconciliation trigger."""

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing

from binance_futures import BinanceError


class AccountStream:
    def __init__(self, mode, api, path, changed):
        self.mode, self.api, self.path, self.changed = mode, api, path, changed
        self.connected = False
        self.stop = threading.Event()

    def record(self, db, event):
        kind = event.get("e")
        if kind not in ("ACCOUNT_UPDATE","ORDER_TRADE_UPDATE","ALGO_UPDATE"):
            return
        payload = event.get("o",{}) if kind != "ACCOUNT_UPDATE" else event.get("a",{})
        text = json.dumps(payload,sort_keys=True)
        key = hashlib.sha256(f"{kind}:{event.get('E')}:{text}".encode()).hexdigest()
        with db:
            db.execute("INSERT OR IGNORE INTO venue_events VALUES (?,?,?,?)",
                       (key,event.get("E",0),kind,text))
        self.changed.set()

    def run(self):
        import websocket
        with closing(sqlite3.connect(self.path,timeout=10)) as db:
            while not self.stop.is_set():
                socket = None
                try:
                    key = self.api.call("listen")["listenKey"]
                    socket = websocket.create_connection(f"{self.mode.stream}/private/ws/{key}",timeout=5)
                    self.connected = True
                    self.changed.set()
                    keepalive = time.monotonic()+1500
                    while not self.stop.is_set():
                        if time.monotonic() >= keepalive:
                            self.api.call("keepalive")
                            keepalive = time.monotonic()+1500
                        try:
                            event = json.loads(socket.recv())
                        except websocket.WebSocketTimeoutException:
                            continue
                        if event.get("e") == "listenKeyExpired":
                            break
                        self.record(db,event)
                except (BinanceError,OSError,sqlite3.OperationalError,ValueError,KeyError,
                        websocket.WebSocketException):
                    # Exceptions can contain a listen key. Do not print them.
                    pass
                finally:
                    self.connected = False
                    self.changed.set()
                    if socket:
                        socket.close()
                self.stop.wait(2)
