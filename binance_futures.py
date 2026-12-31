"""Small allowlisted USDⓈ-M transport. Mutations are never retried here."""

import hashlib
import hmac
import json
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class BinanceError(RuntimeError):
    def __init__(self, code, *, unknown=False):
        self.code, self.unknown = code, unknown
        super().__init__(f"Binance request status {code}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


ENDPOINTS = {
    "time": ("GET","/fapi/v1/time","public"),
    "book": ("GET","/fapi/v1/ticker/bookTicker","public"),
    "ticker": ("GET","/fapi/v2/ticker/price","public"),
    "info": ("GET","/fapi/v1/exchangeInfo","public"),
    "klines": ("GET","/fapi/v1/klines","public"),
    "agg_trades": ("GET","/fapi/v1/aggTrades","public"),
    "funding_history": ("GET","/fapi/v1/fundingRate","public"),
    "account": ("GET","/fapi/v3/account","signed"),
    "config": ("GET","/fapi/v1/accountConfig","signed"),
    "symbol": ("GET","/fapi/v1/symbolConfig","signed"),
    "commission": ("GET","/fapi/v1/commissionRate","signed"),
    "brackets": ("GET","/fapi/v1/leverageBracket","signed"),
    "leverage": ("POST","/fapi/v1/leverage","signed"),
    "funding": ("GET","/fapi/v1/premiumIndex","public"),
    "positions": ("GET","/fapi/v3/positionRisk","signed"),
    "open": ("GET","/fapi/v1/openOrders","signed"),
    "algos": ("GET","/fapi/v1/openAlgoOrders","signed"),
    "order": ("POST","/fapi/v1/order","signed"),
    "query": ("GET","/fapi/v1/order","signed"),
    "protect": ("POST","/fapi/v1/algoOrder","signed"),
    "query_algo": ("GET","/fapi/v1/algoOrder","signed"),
    "cancel_algo": ("DELETE","/fapi/v1/algoOrder","signed"),
    "trades": ("GET","/fapi/v1/userTrades","signed"),
    "income": ("GET","/fapi/v1/income","signed"),
    "listen": ("POST","/fapi/v1/listenKey","key"),
    "keepalive": ("PUT","/fapi/v1/listenKey","key"),
    "permissions": ("GET","/sapi/v1/account/apiRestrictions","signed"),
}


class FuturesREST:
    def __init__(self, mode, opener=None):
        self.mode = mode
        self.open = opener or build_opener(NoRedirect()).open
        self.offset = 0
        self.synced = 0
        self.cooldown = 0
        self.lock = threading.RLock()
        self.last = 0

    def call(self, endpoint, **params):
        with self.lock:
            method,path,auth = ENDPOINTS[endpoint]
            if self.mode.name == "live" and method != "GET":
                raise BinanceError("LIVE_LOCKED")
            if endpoint == "permissions" and self.mode.name != "live":
                raise BinanceError("VENUE_MISMATCH")
            if time.monotonic() < self.cooldown:
                raise BinanceError("COOLDOWN")
            if auth == "signed" and time.monotonic()-self.synced >= 30:
                start = time.time_ns()//1_000_000
                server = self.call("time")["serverTime"]
                end = time.time_ns()//1_000_000
                if end-start > 1500:
                    raise BinanceError("CLOCK_RTT")
                self.offset = server-(start+end)//2
                self.synced = time.monotonic()
            delay = .1-(time.monotonic()-self.last)
            if delay > 0:
                time.sleep(delay)
            if auth == "signed":
                params.update(timestamp=time.time_ns()//1_000_000+self.offset,recvWindow=3000)
            query = urlencode(params)
            if auth == "signed":
                sig = hmac.new(self.mode.secret.encode(),query.encode(),hashlib.sha256).hexdigest()
                query += "&signature="+sig
            headers = {"X-MBX-APIKEY":self.mode.key} if auth != "public" else {}
            host = "https://api.binance.com" if endpoint == "permissions" else self.mode.rest
            req = Request(host+path+("?" + query if query else ""),headers=headers,method=method)
            self.last = time.monotonic()
            try:
                with self.open(req,timeout=5) as response:
                    return json.load(response)
            except HTTPError as exc:
                if exc.code in (418,429):
                    raw = exc.headers.get("Retry-After","")
                    self.cooldown = time.monotonic()+(int(raw) if raw.isdecimal() else 60)
                try:
                    code = int(json.load(exc).get("code",exc.code))
                except (ValueError,TypeError,AttributeError):
                    code = exc.code
                if code == -1021:
                    self.synced = 0
                raise BinanceError(code,unknown=exc.code>=500 or code in (-1006,-1007)) from None
            except (OSError, URLError, ValueError):
                raise BinanceError("TRANSPORT",unknown=True) from None
