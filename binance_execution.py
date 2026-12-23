"""Exchange-confirmed execution using the same strategy outbox and isolated journal."""

from datetime import datetime
from decimal import Decimal as D
import hashlib
import json
import time

from binance_futures import BinanceError
from realtime import parse_book
from risk import executable_entry, quantize_step
import signal_queue
from strategy import STEP, WITA


SCHEMA = """
CREATE TABLE IF NOT EXISTS venue_orders(
 client_id TEXT PRIMARY KEY, signal_id TEXT, symbol TEXT, role TEXT, request TEXT,
 status TEXT, exchange_id TEXT, response TEXT, stamp INTEGER, UNIQUE(signal_id,role));
CREATE TABLE IF NOT EXISTS venue_events(
 event_id TEXT PRIMARY KEY, stamp INTEGER, event TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS venue_fills(
 symbol TEXT, trade_id TEXT, signal_id TEXT, role TEXT, stamp INTEGER,
 price TEXT, qty TEXT, fee TEXT, fee_asset TEXT, pnl TEXT,
 PRIMARY KEY(symbol,trade_id));
CREATE TABLE IF NOT EXISTS venue_funding(
 transfer_id TEXT PRIMARY KEY, signal_id TEXT, stamp INTEGER, amount TEXT);
"""

TERMINAL = {"FILLED","CANCELED","EXPIRED","EXPIRED_IN_MATCH","REJECTED"}
ALGO_TERMINAL = {"CANCELED","EXPIRED","REJECTED","FINISHED"}


def client_id(mode, key, role):
    return "ww-" + hashlib.sha256(f"{mode}:{key}:{role}".encode()).hexdigest()[:27]


class BinanceExecution:
    def __init__(self, mode, api, stream=None, clock=time.time):
        self.mode, self.api, self.stream = mode, api, stream
        self.clock = clock
        self.permission_check = 0

    def accept(self, db, key, symbol, now, decision):
        return signal_queue.publish(db,key,symbol,now,decision,venue_fee=self.mode.fee)

    def notice(self, db, key, event, note):
        db.execute("INSERT OR IGNORE INTO execution_notices(id,trade_id,event,note) VALUES (?,?,?,?)",
                   (f"venue:{key}:{event}",key,event,note))

    def block(self, db, key, now, reason):
        reason = str(reason)
        with db:
            signal_queue.set_value(db,"venue_block",reason)
            signal_queue.reject(db,key,now,reason)
            self.notice(db,key,"BLOCKED",reason)

    def account(self, db):
        cfg = self.api.call("config")
        if (cfg.get("canTrade") is not True or cfg.get("dualSidePosition") is not False
                or cfg.get("multiAssetsMargin") is not False
                or (cfg.get("uid") is not None and str(cfg["uid"]) != self.mode.account)):
            raise BinanceError("ACCOUNT_CONFIG")
        if self.mode.name == "live" and time.monotonic() >= self.permission_check:
            flags = self.api.call("permissions")
            if (flags.get("enableFutures") is not True or flags.get("enableWithdrawals") is not False
                    or flags.get("ipRestrict") is not True):
                raise BinanceError("API_PERMISSIONS")
            self.permission_check = time.monotonic()+60
        account = self.api.call("account")
        positions = {p["symbol"]: D(p["positionAmt"]) for p in self.api.call("positions")
                     if D(p["positionAmt"]) != 0}
        regular = self.api.call("open")
        algos = self.api.call("algos")
        known_orders = {r[0] for r in db.execute("SELECT client_id FROM venue_orders")}
        known_exchange = {r[0] for r in db.execute(
            "SELECT exchange_id FROM venue_orders WHERE exchange_id IS NOT NULL")}
        known_exchange.update(str(json.loads(r[0]).get("actualOrderId")) for r in db.execute(
            "SELECT response FROM venue_orders WHERE response IS NOT NULL AND role IN ('SL','TP1','TP2')"))
        managed = {r[0] for r in db.execute(
            "SELECT o.symbol FROM venue_orders o JOIN paper_trades t ON t.id=o.signal_id "
            "WHERE o.role='ENTRY' AND t.status IN ('WAIT_FILL','OPEN','TP1_PARTIAL')")}
        if (set(positions)-managed
                or any(o.get("clientOrderId") not in known_orders and str(o.get("orderId")) not in known_exchange
                       for o in regular)
                or any(o.get("clientAlgoId") not in known_orders for o in algos)):
            raise BinanceError("UNKNOWN_POSITION_OR_ORDER")
        return account, positions, regular, algos

    def order(self, db, key, symbol, role, params, now, *, replace_missing=False):
        algo = role in ("SL","TP1","TP2")
        cid = client_id(self.mode.name,key,role)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if role == "ENTRY" and (signal_queue.get(db,"paused",False) or signal_queue.get(db,"venue_block")
                    or db.execute("SELECT 1 FROM execution_events WHERE signal_id=? "
                                  "AND kind IN ('INVALIDATED','EXPIRED')",(key,)).fetchone()):
                raise BinanceError("ENTRY_BLOCKED")
            inserted = db.execute("INSERT OR IGNORE INTO venue_orders VALUES (?,?,?,?,?,'INTENT',NULL,NULL,?)",
                                  (cid,key,symbol,role,json.dumps(params),now)).rowcount
        if not inserted:
            old = db.execute("SELECT status,response FROM venue_orders WHERE client_id=?",(cid,)).fetchone()
            if old[0] == "REJECTED":
                raise BinanceError("PREVIOUS_REJECTION")
            if replace_missing and old[0] == "MISSING":
                # Caller confirmed exchange has no record for this id. Reuse same client id (idempotent).
                with db:
                    db.execute("UPDATE venue_orders SET status='INTENT',exchange_id=NULL,response=?,stamp=? "
                               "WHERE client_id=?",(json.dumps(params),now,cid))
            else:
                return self.lookup(db,cid,symbol,algo)
        try:
            data = (self.api.call("protect",clientAlgoId=cid,**params) if algo else
                    self.api.call("order",newClientOrderId=cid,**params))
        except BinanceError as exc:
            if exc.unknown:
                return self.lookup(db,cid,symbol,algo)
            with db:
                db.execute("UPDATE venue_orders SET status='REJECTED' WHERE client_id=?",(cid,))
            raise
        return self.log_order(db,cid,data,algo)

    def lookup(self, db, cid, symbol, algo=False, *, allow_missing=False, missing_status="MISSING"):
        try:
            data = (self.api.call("query_algo",clientAlgoId=cid) if algo else
                    self.api.call("query",symbol=symbol,origClientOrderId=cid))
        except BinanceError as exc:
            # -2013 means the order/algo id is definitively absent for the queried account.
            if allow_missing and exc.code == -2013:
                with db:
                    db.execute("UPDATE venue_orders SET status=?,response=? WHERE client_id=?",
                               (missing_status,json.dumps({"code":-2013}),cid))
                return None
            raise
        return self.log_order(db,cid,data,algo)

    def log_order(self, db, cid, data, algo):
        id_key,status_key = ("algoId","algoStatus") if algo else ("orderId","status")
        with db:
            db.execute("UPDATE venue_orders SET status=?,exchange_id=?,response=? WHERE client_id=?",
                       (data[status_key],str(data[id_key]),json.dumps(data),cid))
        return data

    def budget(self, db, account, now):
        asset = next(a for a in account["assets"] if a["asset"] == "USDT")
        equity = D(asset["marginBalance"])
        available = D(asset["availableBalance"])
        today = datetime.fromtimestamp(now,WITA).date().isoformat()
        key = f"venue_equity:{today}"
        with db:
            initial = D(signal_queue.get(db,key,str(equity)))
            signal_queue.set_value(db,key,initial)
            if equity <= initial*(1-self.mode.daily_loss):
                signal_queue.set_value(db,"venue_daily_kill",today)
            signal_queue.set_value(db,"venue_balance",{"equity":equity,"available":available,"stamp":now})
        if signal_queue.get(db,"venue_daily_kill") == today:
            raise BinanceError("DAILY_LOSS")
        return equity*self.mode.risk, min(available,equity*self.mode.exposure)

    def advance(self, db, symbol, now, decision, bars, quote, live=None, rules=None):
        self.recover(db,symbol,now,rules)
        if signal_queue.get(db,"paused",False) or signal_queue.get(db,"venue_block"):
            return []
        if self.stream is not None and not self.stream.connected:
            return []
        if not rules or not decision.message:
            return []
        row = db.execute("SELECT s.id,s.sent_at,s.side,e.payload FROM paper_signals s "
                         "JOIN paper_trades t ON t.id=s.id JOIN execution_events e ON e.signal_id=s.id "
                         "AND e.kind='ENTRY_READY' WHERE s.symbol=? AND t.status='WAIT_FILL'",
                         (symbol,)).fetchone()
        if not row:
            return []
        key,at,side,payload = row
        original = json.loads(payload)
        if original["signal_timestamp"] <= self.mode.activated or at <= self.mode.activated:
            with db:
                signal_queue.terminate_pending(db,key,"CANCELLED",now,"SIGNAL_BEFORE_ACTIVATION")
            return []
        setup = decision.setup
        if (original["reclaim_timestamp"] != setup.confirmed or D(original["stop_loss"]) != setup.stop
                or D(original["tp1"]) != decision.levels.mid or
                D(original["tp2"]) != (decision.levels.high if side == 1 else decision.levels.low)):
            with db:
                signal_queue.terminate_pending(db,key,"CANCELLED",now,"CRT_LEVELS_CHANGED")
            return []
        setup = setup._replace(entry_min=max(setup.entry_min,D(original["entry_min"])),
                               entry_max=min(setup.entry_max,D(original["entry_max"])),
                               expires=min(setup.expires,original["valid_until"]))
        try:
            account,positions,regular,algos = self.account(db)
            budget,cash = self.budget(db,account,now)
            if positions or regular or algos:
                return []  # one managed position per dedicated account
            config = self.api.call("symbol",symbol=symbol)
            if len(config)!=1 or int(config[0]["leverage"]) > self.mode.leverage:
                raise BinanceError("LEVERAGE_LIMIT")
            if D(self.api.call("commission",symbol=symbol)["takerCommissionRate"]) > self.mode.fee:
                raise BinanceError("TAKER_FEE_LIMIT")
            # The worker quote must still be fresh after account checks. Revalidate the venue book.
            candle_start = now//STEP*STEP
            veto = self.api.call("klines",symbol=symbol,interval="15m",startTime=candle_start*1000,limit=1)[0]
            quote = parse_book(self.api.call("book",symbol=symbol))
            now = int(self.clock())
            if (veto[0] != candle_start*1000 or now//STEP*STEP != candle_start
                    or (D(veto[3]) <= setup.stop or D(veto[2]) >= D(original["tp1"]) if side==1
                        else D(veto[2]) >= setup.stop or D(veto[3]) <= D(original["tp1"]))):
                with db:
                    signal_queue.reject(db,key,now,"LIVE_CANDLE_VETO",quote)
                    signal_queue.terminate_pending(db,key,"CANCELLED",now,"LIVE_CANDLE_VETO")
                return []
            checked = executable_entry(quote,now,setup,D(original["tp2"]),rules.tick,rules=rules,
                                       risk_budget=budget,cash=cash,model="limit_ioc",venue_fee=self.mode.fee)
            exit_quote = quote.bid if side == 1 else quote.ask
            if (checked.reason != "OK" or side*(exit_quote-setup.stop)<=0
                    or side*(exit_quote-D(original["tp1"]))>=0):
                with db:
                    signal_queue.reject(db,key,now,checked.reason if checked.reason!="OK" else "EXIT_LEVEL_TOUCHED",quote)
                return []
            if quote.time <= at:
                return []
            result = self.order(db,key,symbol,"ENTRY",dict(symbol=symbol,side="BUY" if side==1 else "SELL",
                type="LIMIT",timeInForce="IOC",price=format(checked.price,"f"),
                quantity=format(checked.quantity,"f"),newOrderRespType="RESULT"),now)
            self.protect_entry(db,key,symbol,side,result,original,rules,now)
        except (BinanceError,KeyError,IndexError,ValueError,StopIteration) as exc:
            if isinstance(exc,BinanceError) and exc.code == "DAILY_LOSS":
                with db:
                    signal_queue.terminate_pending(db,key,"REJECTED",now,"DAILY_LOSS")
            else:
                self.block(db,key,now,exc.code if isinstance(exc,BinanceError) else "VENUE_DATA_INVALID")
        return []

    def protect_entry(self, db, key, symbol, side, result, signal, rules, now):
        if result["status"] not in TERMINAL:
            raise BinanceError("IOC_UNCONFIRMED",unknown=True)
        qty = D(result["executedQty"])
        if qty == 0:
            with db:
                db.execute("UPDATE venue_orders SET status='NO_FILL' WHERE signal_id=? AND role='ENTRY'",(key,))
                signal_queue.terminate_pending(db,key,"MISSED",now,"IOC_NO_FILL")
            return
        entry = D(result["avgPrice"])
        stop = D(signal["stop_loss"])
        risk = qty*(side*(entry-stop)+self.mode.fee*(entry+stop))
        with db:
            db.execute("UPDATE paper_trades SET status='OPEN',entry=?,qty=?,remaining=?,filled_at=?,"
                       "risk=?,mark=?,checked=?,taker=?,slip='0',rate='0' WHERE id=? AND status='WAIT_FILL'",
                       (str(entry),str(qty),str(qty),int(result.get("updateTime",now*1000))//1000,
                        str(risk),str(entry),now,str(self.mode.fee),key))
        exit_side = "SELL" if side==1 else "BUY"
        base = dict(symbol=symbol,side=exit_side,algoType="CONDITIONAL",workingType="CONTRACT_PRICE")
        try:
            protective = self.order(db,key,symbol,"SL",dict(base,type="STOP_MARKET",
                                     triggerPrice=format(stop,"f"),closePosition="true"),now)
            if protective["algoStatus"] not in ("NEW","TRIGGERING","TRIGGERED","FINISHED"):
                raise BinanceError("SL_NOT_ACTIVE")
            if protective["algoStatus"] != "NEW":
                return
        except (BinanceError,KeyError) as exc:
            self.block(db,key,now,"SL_UNCONFIRMED")
            self.emergency(db,key,symbol,side,qty,now)
            return
        half = quantize_step(qty/2,rules.step)
        for role,amount in (("TP1",half),("TP2",qty-half)):
            if amount <= 0:
                continue
            target = quantize_step(D(signal[role.lower()]),rules.tick,up=side==1)
            self.order(db,key,symbol,role,dict(base,type="TAKE_PROFIT_MARKET",
                       triggerPrice=format(target,"f"),quantity=format(amount,"f"),reduceOnly="true"),now)
        with db:
            self.notice(db,key,"PROTECTED","Entry terkonfirmasi, proteksi dan target tercatat.")

    def emergency(self, db, key, symbol, side, expected, now):
        positions = self.api.call("positions")
        size = next((D(p["positionAmt"]) for p in positions if p["symbol"]==symbol),D(0))
        if not size:
            return
        if side*size <= 0 or abs(size)!=expected:
            self.block(db,key,now,"EMERGENCY_MANUAL_REQUIRED")
            return
        try:
            self.order(db,key,symbol,"EMERGENCY",dict(symbol=symbol,side="SELL" if side==1 else "BUY",
                       type="MARKET",reduceOnly="true",quantity=format(abs(size),"f"),
                       newOrderRespType="RESULT"),now)
        except BinanceError:
            self.block(db,key,now,"EMERGENCY_UNCONFIRMED")

    def filled_qty(self, symbol, actual_order_id):
        if not actual_order_id:
            return D(0)
        total = D(0)
        for fill in self.api.call("trades",symbol=symbol,orderId=str(actual_order_id),limit=1000):
            if str(fill.get("orderId")) == str(actual_order_id):
                total += D(str(fill["qty"]))
        return total

    def ensure_protection(self, db, key, symbol, side, signal, remaining, rules, now):
        """Ensure SL/remaining TP exits exist for an already-open verified position."""
        if remaining <= 0:
            return
        exit_side = "SELL" if side == 1 else "BUY"
        base = dict(symbol=symbol,side=exit_side,algoType="CONDITIONAL",workingType="CONTRACT_PRICE")
        orders = {role:(cid,status) for cid,role,status in db.execute(
            "SELECT client_id,role,status FROM venue_orders WHERE signal_id=?",(key,))}
        active_sl = None
        if "SL" in orders:
            cid, _ = orders["SL"]
            sl = self.lookup(db,cid,symbol,True,allow_missing=True)
            if sl is None:
                # SL intent was recorded but exchange has no record: safe to place with same client id.
                pass
            elif sl.get("algoStatus") in ("NEW","TRIGGERING","TRIGGERED"):
                active_sl = sl
            elif sl.get("algoStatus") in ALGO_TERMINAL:
                self.block(db,key,now,"SL_NO_LONGER_ACTIVE")
                self.emergency(db,key,symbol,side,remaining,now)
                return
            else:
                self.block(db,key,now,"SL_STATUS_UNKNOWN")
                return
        if active_sl is None:
            try:
                protective = self.order(db,key,symbol,"SL",dict(base,type="STOP_MARKET",
                                         triggerPrice=format(D(signal["stop_loss"]),"f"),closePosition="true"),
                                         now,replace_missing=True)
            except (BinanceError,KeyError) as exc:
                self.block(db,key,now,exc.code if isinstance(exc,BinanceError) else "SL_UNCONFIRMED")
                self.emergency(db,key,symbol,side,remaining,now)
                return
            if protective["algoStatus"] not in ("NEW","TRIGGERING","TRIGGERED","FINISHED"):
                self.block(db,key,now,"SL_NOT_ACTIVE")
                self.emergency(db,key,symbol,side,remaining,now)
                return
            if protective["algoStatus"] != "NEW":
                return

        qty = D(signal.get("_entry_qty", "0"))
        if qty <= 0:
            qty = remaining
        full_half = quantize_step(qty/2, rules.step)

        tp1_outstanding = D(0)
        place_tp1 = D(0)
        if remaining > full_half:
            tp1 = None
            if "TP1" in orders:
                cid, _ = orders["TP1"]
                tp1 = self.lookup(db,cid,symbol,True,allow_missing=True)
            if tp1 is None:
                # No TP1 order exists at all. Only safe when full position is still open.
                if remaining != qty:
                    self.block(db,key,now,"TP_STATE_UNKNOWN")
                    return
                place_tp1 = full_half
                tp2_amt = quantize_step(full_half, rules.step)
            elif tp1.get("algoStatus") in ("NEW","TRIGGERING","TRIGGERED"):
                actual_id = tp1.get("actualOrderId")
                if actual_id:
                    filled = self.filled_qty(symbol, actual_id)
                else:
                    # No actual order id means no fills can be proven; only safe when nothing has exited.
                    if remaining != qty:
                        self.block(db,key,now,"TP_STATE_UNKNOWN")
                        return
                    filled = D(0)
                tp1_outstanding = max(D(0), full_half - filled)
                if tp1_outstanding > remaining:
                    self.block(db,key,now,"TP_SIZE_MISMATCH")
                    return
                tp2_amt = quantize_step(remaining - tp1_outstanding, rules.step)
            elif tp1.get("algoStatus") in ALGO_TERMINAL:
                actual_id = tp1.get("actualOrderId")
                filled = self.filled_qty(symbol, actual_id) if actual_id else D(0)
                if filled > 0:
                    # TP1 partially/fully filled then terminal. We cannot resize a terminal TP1 in place.
                    # Cover the exact remaining position with TP2 only (SL still active via closePosition).
                    tp1_outstanding = D(0)
                    place_tp1 = D(0)
                    tp2_amt = quantize_step(remaining, rules.step)
                elif remaining == qty:
                    # No fills evidence but full position still open: full TP1 still needed.
                    place_tp1 = full_half
                    tp2_amt = quantize_step(full_half, rules.step)
                else:
                    # Terminal with no provable fills and position already partially reduced: unsafe to guess.
                    self.block(db,key,now,"TP_STATE_UNKNOWN")
                    return
            else:
                self.block(db,key,now,"TP1_STATUS_UNKNOWN")
                return
        else:
            tp2_amt = quantize_step(remaining, rules.step)

        desired = []
        if place_tp1 > 0:
            desired.append(("TP1", quantize_step(place_tp1, rules.step)))
        if tp2_amt > 0:
            desired.append(("TP2", tp2_amt))

        desired_total = sum((a for _,a in desired), D(0)) + tp1_outstanding
        if desired_total != remaining:
            residue = remaining - desired_total
            if abs(residue) < rules.step and desired:
                role, amt = desired[-1]
                adjusted = quantize_step(amt + residue, rules.step)
                if adjusted >= 0 and (sum((a for r,a in desired[:-1]), D(0)) + tp1_outstanding + adjusted) == remaining:
                    desired[-1] = (role, adjusted)
                    desired_total = remaining
            if desired_total != remaining:
                self.block(db,key,now,"TP_SIZE_MISMATCH")
                return

        for role, amount in desired:
            if amount <= 0:
                continue
            if role == "TP1" and "TP1" in orders and tp1_outstanding > 0:
                continue
            if role in orders:
                cid, status = orders[role]
                existing = self.lookup(db,cid,symbol,True,allow_missing=True)
                if existing is None:
                    pass  # definitively absent, safe to recreate with same id
                elif existing.get("algoStatus") in ("NEW","TRIGGERING","TRIGGERED","FINISHED"):
                    continue
                else:
                    # terminal/missing handled above for TP1; TP2 terminal means don't duplicate blindly
                    if role == "TP2" and existing.get("algoStatus") in ALGO_TERMINAL:
                        self.block(db,key,now,"TP_STATE_UNKNOWN")
                        return
                    continue
            target = quantize_step(D(signal[role.lower()]),rules.tick,up=side==1)
            try:
                self.order(db,key,symbol,role,dict(base,type="TAKE_PROFIT_MARKET",
                           triggerPrice=format(target,"f"),quantity=format(amount,"f"),reduceOnly="true"),
                           now,replace_missing=True)
            except BinanceError:
                # TP placement failure is risky but not the same as missing SL.
                self.block(db,key,now,f"{role}_UNCONFIRMED")
                return
    def recover(self, db, symbol, now, rules):
        if not rules:
            return
        rows = db.execute("SELECT s.id,s.side,e.payload,t.status,t.qty,t.remaining FROM paper_signals s "
                          "JOIN paper_trades t USING(id) JOIN execution_events e ON e.signal_id=s.id "
                          "AND e.kind='ENTRY_READY' WHERE s.symbol=? "
                          "AND t.status IN ('WAIT_FILL','OPEN','TP1_PARTIAL') "
                          "AND EXISTS (SELECT 1 FROM venue_orders o WHERE o.signal_id=s.id AND role='ENTRY')",
                          (symbol,)).fetchall()
        for key,side,payload,state,qty_text,remaining_text in rows:
            try:
                signal = json.loads(payload)
                if state == "WAIT_FILL":
                    saved = db.execute("SELECT status FROM venue_orders WHERE signal_id=? AND role='ENTRY'",
                                       (key,)).fetchone()[0]
                    if saved == "REJECTED":
                        with db:
                            signal_queue.terminate_pending(db,key,"REJECTED",now,"ENTRY_REJECTED")
                        continue
                    result = self.lookup(db,client_id(self.mode.name,key,"ENTRY"),symbol,allow_missing=True,missing_status="MISSING_UNCONFIRMED")
                    if result is None:
                        # Entry intent exists but exchange has no record. Only safe to close locally
                        # after verifying account has no position and no open orders for this signal.
                        pos = next((p for p in self.api.call("positions",symbol=symbol)
                                    if p["symbol"]==symbol and D(p["positionAmt"])),None)
                        regular = self.api.call("open")
                        algos = self.api.call("algos")
                        known_orders = {r[0] for r in db.execute("SELECT client_id FROM venue_orders WHERE signal_id=?",(key,))}
                        has_open = any(o.get("clientOrderId") in known_orders for o in regular) or any(
                            o.get("clientAlgoId") in known_orders for o in algos)
                        if pos or has_open:
                            self.block(db,key,now,"ENTRY_STATUS_UNKNOWN")
                            continue
                        if now > int(signal.get("valid_until", now)):
                            with db:
                                db.execute("UPDATE venue_orders SET status='MISSING',response=? WHERE client_id=?",
                                           (json.dumps({"code":-2013,"verified":"flat_no_open_orders"}),client_id(self.mode.name,key,"ENTRY")))
                                signal_queue.terminate_pending(db,key,"EXPIRED",now,"ENTRY_NOT_FOUND_AFTER_EXPIRY")
                                self.notice(db,key,"EXPIRED","Entry IOC tidak tercatat di exchange setelah expiry; posisi flat terverifikasi.")
                        continue
                    self.protect_entry(db,key,symbol,side,result,signal,rules,now)
                    continue
                pos = next((p for p in self.api.call("positions",symbol=symbol)
                            if p["symbol"]==symbol and D(p["positionAmt"])),None)
                qty = D(qty_text)
                remaining = abs(D(pos["positionAmt"])) if pos else D(0)
                if pos and (side*D(pos["positionAmt"]) <= 0 or remaining > qty):
                    raise BinanceError("MANUAL_POSITION_CHANGE")
                orders = db.execute("SELECT client_id,role,status FROM venue_orders WHERE signal_id=?",(key,)).fetchall()
                confirmed_ids = {}

                # If entry filled but we crashed before SL intent row existed, recreate protection from
                # known entry/position state without placing a second entry.
                if not any(role=="SL" for _,role,_ in orders) and pos:
                    signal["_entry_qty"] = str(qty)
                    self.ensure_protection(db,key,symbol,side,signal,remaining,rules,now)
                    orders = db.execute("SELECT client_id,role,status FROM venue_orders WHERE signal_id=?",(key,)).fetchall()

                for cid,role,status in orders:
                    if status == "REJECTED":
                        if role == "SL" and pos:
                            self.block(db,key,now,"SL_REJECTED")
                            self.emergency(db,key,symbol,side,remaining,now)
                        continue
                    is_algo = role in ("TP1","TP2","SL")
                    data = self.lookup(db,cid,symbol,is_algo,allow_missing=True)
                    if data is None:
                        if role == "SL" and pos:
                            signal["_entry_qty"] = str(qty)
                            self.ensure_protection(db,key,symbol,side,signal,remaining,rules,now)
                        continue
                    exchange_id = data.get("actualOrderId") if is_algo else data.get("orderId")
                    if exchange_id:
                        confirmed_ids[str(exchange_id)] = role
                    if role == "SL" and pos and data.get("algoStatus") in ALGO_TERMINAL:
                        self.block(db,key,now,"SL_NO_LONGER_ACTIVE")
                        self.emergency(db,key,symbol,side,remaining,now)
                    if is_algo and not pos and data.get("algoStatus") == "NEW":
                        cancelled = self.api.call("cancel_algo",clientAlgoId=cid)
                        if isinstance(cancelled,dict) and "algoStatus" in cancelled:
                            self.log_order(db,cid,cancelled,True)

                if pos:
                    mark = D(pos["markPrice"])
                    with db:
                        db.execute("UPDATE paper_trades SET status=?,remaining=?,mark=?,checked=? WHERE id=?",
                                   ("TP1_PARTIAL" if remaining<qty else "OPEN",str(remaining),str(mark),now,key))
                    # Ensure missing protection/targets are repaired from actual remaining position.
                    signal["_entry_qty"] = str(qty)
                    self.ensure_protection(db,key,symbol,side,signal,remaining,rules,now)
                    # Refresh confirmed ids after potential repairs.
                    for cid,role,status in db.execute("SELECT client_id,role,status FROM venue_orders WHERE signal_id=?",(key,)):
                        if role in ("TP1","TP2","SL") and status not in ("REJECTED","MISSING","INTENT"):
                            data = db.execute("SELECT response FROM venue_orders WHERE client_id=?",(cid,)).fetchone()
                            if data and data[0]:
                                payload_resp = json.loads(data[0])
                                exchange_id = payload_resp.get("actualOrderId") or payload_resp.get("orderId")
                                if exchange_id:
                                    confirmed_ids[str(exchange_id)] = role
                        elif role == "ENTRY":
                            data = db.execute("SELECT response FROM venue_orders WHERE client_id=?",(cid,)).fetchone()
                            if data and data[0]:
                                payload_resp = json.loads(data[0])
                                exchange_id = payload_resp.get("orderId")
                                if exchange_id:
                                    confirmed_ids[str(exchange_id)] = "ENTRY"

                self.capture(db,key,symbol,side,qty,confirmed_ids,now,closed=not pos)
                if not pos and not (set(confirmed_ids.values())-{"ENTRY"}):
                    self.block(db,key,now,"UNATTRIBUTED_CLOSE")
            except (BinanceError,KeyError,ValueError) as exc:
                # Unknown/transport status must fail closed without retries that could duplicate.
                self.block(db,key,now,exc.code if isinstance(exc,BinanceError) else "RECONCILIATION_ERROR")

    def capture(self, db, key, symbol, side, qty, orders, now, *, closed):
        start = db.execute("SELECT sent_at FROM paper_signals WHERE id=?",(key,)).fetchone()[0]
        # Query by order id so a recent unrelated order cannot hide these fills.
        for order_id,role in orders.items():
            for fill in self.api.call("trades",symbol=symbol,orderId=order_id,limit=1000):
                if str(fill["orderId"]) != order_id:
                    continue
                with db:
                    db.execute("INSERT OR IGNORE INTO venue_fills VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (symbol,str(fill["id"]),key,role,fill["time"],fill["price"],fill["qty"],
                                fill["commission"],fill["commissionAsset"],fill["realizedPnl"]))
        fills = db.execute("SELECT role,stamp,price,qty,fee,fee_asset,pnl FROM venue_fills "
                           "WHERE signal_id=? ORDER BY stamp",(key,)).fetchall()
        entries = sum((D(q) for role,_,_,q,*_ in fills if role=="ENTRY"),D(0))
        exits = sum((D(q) for role,_,_,q,*_ in fills if role!="ENTRY"),D(0))
        if not closed:
            return
        if entries != qty or exits != qty or any(f[5]!="USDT" for f in fills):
            self.block(db,key,now,"UNVERIFIED_FILLS_OR_FEE_ASSET")
            return
        at = max(stamp for _,stamp,*_ in fills)
        for event in self.api.call("income",symbol=symbol,incomeType="FUNDING_FEE",
                                   startTime=start*1000,endTime=at,limit=1000):
            if event["asset"] != "USDT":
                self.block(db,key,now,"UNVERIFIED_FUNDING")
                return
            with db:
                db.execute("INSERT OR IGNORE INTO venue_funding VALUES (?,?,?,?)",
                           (str(event["tranId"]),key,event["time"],event["income"]))
        grouped = {}
        for role,stamp,price,q,cost,_,pnl in fills:
            k = role,stamp//1000
            size,notional,fee,p = grouped.get(k,(D(0),)*4)
            grouped[k] = size+D(q),notional+D(price)*D(q),fee+D(cost),p+D(pnl)-D(cost)
        with db:
            for (role,stamp),(size,notional,fee,pnl) in grouped.items():
                db.execute("INSERT OR IGNORE INTO paper_fills VALUES (?,?,?,?,?,?,?,?)",
                           (key,role,stamp,str(notional/size),str(size),str(fee),"0",str(pnl)))
            funding = {}
            for stamp,amount in db.execute("SELECT stamp,amount FROM venue_funding WHERE signal_id=?",(key,)):
                funding[stamp//1000] = funding.get(stamp//1000,D(0))+D(amount)
            for stamp,amount in funding.items():
                db.execute("INSERT OR IGNORE INTO paper_fills VALUES (?, 'FUNDING',?,'0','0','0',?,?)",
                           (key,stamp,str(-amount),str(amount)))
            db.execute("UPDATE paper_trades SET status='CLOSED',remaining='0',closed_at=?,reason='VENUE_VERIFIED' "
                       "WHERE id=?",(at//1000,key))
            self.notice(db,key,"CLOSED","Posisi dan ledger terverifikasi via Binance.")
