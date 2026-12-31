"""Exchange-confirmed execution using the same strategy outbox and isolated journal."""

from datetime import datetime
from decimal import Decimal as D, InvalidOperation
import hashlib
import json
import time

from binance_futures import BinanceError
from market_data import stop_observations
from realtime import parse_book
from risk import STOP_STRESS, _buffer_ok, adjusted, executable_entry, quantize_step
import signal_queue
from strategy import Bar, SL_WORKING_TYPE, STEP, WITA, pre_entry_stop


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
ALGO_ACTIVE = {"NEW","TRIGGERING","TRIGGERED"}


def client_id(mode, key, role):
    return "ww-" + hashlib.sha256(f"{mode}:{key}:{role}".encode()).hexdigest()[:27]


def split_targets(qty, step):
    first = quantize_step(qty/2, step)
    return first, qty-first


class BinanceExecution:
    def __init__(self, mode, api, stream=None, clock=time.time):
        self.mode, self.api, self.stream = mode, api, stream
        self.clock = clock
        self.permission_check = 0

    def accept(self, db, key, symbol, now, decision):
        return signal_queue.publish(db,key,symbol,now,decision,venue_fee=self.mode.fee)

    def notice(self, db, key, event, note, **data):
        signal_queue.notice(db,f"venue:{key}:{event}",key,event,note,**data)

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
                or (self.mode.managed and cfg.get("uid") is None)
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
        if self.mode.name == "live":
            raise BinanceError("LIVE_LOCKED")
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

    def budget(self, db, account, now, *, enforce=True):
        asset = next(a for a in account["assets"] if a["asset"] == "USDT")
        equity = D(asset["marginBalance"])
        available = D(asset["availableBalance"])
        local = datetime.fromtimestamp(now,WITA)
        today = local.date().isoformat()
        key = f"venue_equity:{today}"
        flow = D(0)
        if self.mode.managed:
            start = int(local.replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
            events = self.api.call("income",startTime=start*1000,limit=1000)
            if len(events) >= 1000:
                raise BinanceError("CASHFLOW_HISTORY_INCOMPLETE")
            transfers = {"TRANSFER","CROSS_COLLATERAL_TRANSFER","INTERNAL_TRANSFER","AUTO_EXCHANGE",
                         "DEPOSIT","WITHDRAW","WELCOME_BONUS"}
            flow = sum((D(e["income"]) for e in events if e["asset"] == "USDT"
                        and e["incomeType"] in transfers),D(0))
        with db:
            initial = D(signal_queue.get(db,key,str(equity)))
            signal_queue.set_value(db,key,initial)
            flow_key = f"{key}:cashflow"
            initial_flow = D(signal_queue.get(db,flow_key,str(flow)))
            signal_queue.set_value(db,flow_key,initial_flow)
            # External transfers should move the comparison equity without changing the day's loss allowance.
            if equity <= 0 or initial+flow-initial_flow-equity >= abs(initial)*self.mode.daily_loss:
                signal_queue.set_value(db,"venue_daily_kill",today)
            signal_queue.set_value(db,"venue_balance",{"equity":equity,"available":available,"stamp":now,
                                   "wallet":asset.get("walletBalance"),"cap":equity*self.mode.exposure,
                                   "initial_margin":asset.get("initialMargin")})
        if enforce and signal_queue.get(db,"venue_daily_kill") == today:
            raise BinanceError("DAILY_LOSS")
        return equity*self.mode.risk, min(available,equity*self.mode.exposure)

    def advance(self, db, symbol, now, decision, bars, quote, live=None, rules=None):
        self.recover(db,symbol,now,rules)
        if (not signal_queue.monday_enabled(db) or signal_queue.get(db,"paused",False)
                or signal_queue.get(db,"venue_block")):
            return []
        if self.stream is not None and not self.stream.connected:
            return []
        if not rules or not decision.message:
            return []
        if db.execute("SELECT 1 FROM venue_orders WHERE status IN "
                      "('INTENT','MISSING_UNCONFIRMED','NEW','PARTIALLY_FILLED','TRIGGERING','TRIGGERED') "
                      "LIMIT 1").fetchone():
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
            if len(config)!=1:
                raise BinanceError("LEVERAGE_LIMIT")
            actual = config[0]
            fee = D(self.api.call("commission",symbol=symbol)["takerCommissionRate"])
            venue_risk = None
            if self.mode.managed:
                if actual["marginType"].upper() not in {"CROSS","CROSSED"}:
                    raise BinanceError("CROSS_REQUIRED")
                brackets = self.api.call("brackets",symbol=symbol)
                tier = brackets[0] if isinstance(brackets,list) else brackets
                bracket = tier["brackets"][0]
                if tier["symbol"] != symbol or D(str(bracket["notionalFloor"])) != 0:
                    raise BinanceError("BRACKET_UNVERIFIED")
                cap = min(D(str(bracket["notionalCap"]))*min(D(1),D(str(tier.get("notionalCoef",1)))),
                          D(actual["maxNotionalValue"]))
                funding = D(self.api.call("funding",symbol=symbol)["lastFundingRate"])
                venue_risk = dict(_dynamic_margin=True,min_leverage=20,
                                  max_leverage=min(50,int(bracket["initialLeverage"])),
                                  liquidation_buffer=".02", maintenance_margin_rate=bracket["maintMarginRatio"],
                                  maintenance_amount=bracket["cum"], notional_cap=cap,funding_8h=funding)
            elif int(actual["leverage"]) > self.mode.leverage:
                raise BinanceError("LEVERAGE_LIMIT")
            if not 0 <= fee <= self.mode.fee:
                raise BinanceError("TAKER_FEE_LIMIT")
            # The worker quote must still be fresh after account checks. Revalidate the venue book.
            candle_start = now//STEP*STEP
            first = setup.retest if self.mode.managed else candle_start
            slots = list(range(first,candle_start+1,STEP))
            candles = self.api.call("klines",symbol=symbol,interval="15m",startTime=first*1000,limit=len(slots))
            quote = parse_book(self.api.call("book",symbol=symbol))
            now = int(self.clock())
            if ([row[0] for row in candles] != [slot*1000 for slot in slots]
                    or now//STEP*STEP != candle_start):
                with db:
                    signal_queue.reject(db,key,now,"CONTRACT_CANDLE_UNSYNCED",quote)
                return []
            contract_bars = [("VENUE_CONTRACT_KLINE", Bar(slot+STEP,D(row[2]),D(row[3]),
                              D(row[4]) if len(row)>4 else None)) for slot,row in zip(slots,candles)]
            if any(not 0 < bar.low <= bar.high for _,bar in contract_bars):
                raise BinanceError("VENUE_DATA_INVALID")
            stop_code, evidence = pre_entry_stop(setup,now,quote,contract_bars)
            if stop_code:
                snapshot = (stop_observations(self.api.call,symbol) if self.mode.managed and not db.execute(
                    "SELECT 1 FROM pre_entry_stop_audit WHERE symbol=? AND reclaim=? AND code=?",
                    (symbol,setup.confirmed,stop_code)).fetchone() else None)
                with db:
                    signal_queue.entry_stop_audit(db,symbol,now,decision._replace(code=stop_code,stop_evidence=evidence),
                                                  quote,market_data=snapshot,quotes_source="VENUE_REST")
                    signal_queue.reject(db,key,now,stop_code,quote)
                    if stop_code == "PRE_ENTRY_SL":
                        signal_queue.terminate_pending(db,key,"CANCELLED",now,stop_code)
                return []
            if any((bar.high >= D(original["tp1"]) if side==1 else bar.low <= D(original["tp1"]))
                   for _,bar in contract_bars):
                with db:
                    signal_queue.reject(db,key,now,"LIVE_CANDLE_VETO",quote)
                    signal_queue.terminate_pending(db,key,"CANCELLED",now,"LIVE_CANDLE_VETO")
                return []
            checked = executable_entry(quote,now,setup,D(original["tp2"]),rules.tick,rules=rules,
                                       risk_budget=budget,cash=cash,model="limit_ioc",venue_fee=fee,
                                       venue_risk=venue_risk,tp1=D(original["tp1"]),
                                       equity=budget/self.mode.risk)
            exit_quote = quote.bid if side == 1 else quote.ask
            if checked.reason != "OK" or side*(exit_quote-D(original["tp1"]))>=0:
                with db:
                    signal_queue.reject(db,key,now,checked.reason if checked.reason!="OK" else "EXIT_LEVEL_TOUCHED",quote)
                return []
            if quote.time <= at:
                return []
            if venue_risk:
                if int(actual["leverage"]) != checked.leverage:
                    reply = self.api.call("leverage",symbol=symbol,leverage=checked.leverage)
                    if int(reply["leverage"]) != checked.leverage:
                        raise BinanceError("LEVERAGE_UNCONFIRMED")
                    return []  # require a fresh account, symbol config and quote before entry
                with db:
                    signal_queue.set_value(db,f"venue_sizing:{key}",dict(
                        leverage=checked.leverage,margin=checked.margin,liq=checked.liq_price,
                        loss=checked.loss_per_unit, fee=fee, funding=funding))
                    notice = db.execute("SELECT note FROM execution_notices WHERE id=?",(key,)).fetchone()
                    if notice:
                        note = (f"\nCROSS {checked.leverage}× · margin {checked.margin:.4f} USDT"
                                f" · risiko stres {checked.quantity*checked.loss_per_unit:.4f} USDT"
                                f" · taker aktual {fee:.4%}")
                        message, chart = notice[0].rsplit("\n",1)
                        db.execute("UPDATE execution_notices SET done=0,note=? WHERE id=?",
                                   (f"{message}{note}\n{chart}",key))
            result = self.order(db,key,symbol,"ENTRY",dict(symbol=symbol,side="BUY" if side==1 else "SELL",
                type="LIMIT",timeInForce="IOC",price=format(checked.price,"f"),
                quantity=format(checked.quantity,"f"),newOrderRespType="RESULT"),now)
            self.protect_entry(db,key,symbol,side,result,original,rules,now)
        except (BinanceError,KeyError,IndexError,ValueError,TypeError,InvalidOperation,StopIteration) as exc:
            if isinstance(exc,BinanceError) and exc.code == "DAILY_LOSS":
                with db:
                    signal_queue.terminate_pending(db,key,"REJECTED",now,"DAILY_LOSS")
            else:
                self.block(db,key,now,exc.code if isinstance(exc,BinanceError) else "VENUE_DATA_INVALID")
        return []

    def protect_entry(self, db, key, symbol, side, result, signal, rules, now):
        qty = D(result["executedQty"])
        stop = D(signal["stop_loss"])
        exit_side = "SELL" if side==1 else "BUY"
        base = dict(symbol=symbol,side=exit_side,algoType="CONDITIONAL",workingType=SL_WORKING_TYPE)
        stop_order = dict(base,type="STOP_MARKET",triggerPrice=format(stop,"f"),closePosition="true")
        if result["status"] not in TERMINAL:
            if qty > 0:
                try:
                    protective = self.order(db,key,symbol,"SL",stop_order,now)
                    if protective["algoStatus"] not in ALGO_ACTIVE:
                        raise BinanceError("SL_NOT_ACTIVE")
                except (BinanceError,KeyError):
                    self.block(db,key,now,"SL_UNCONFIRMED")
                    self.emergency(db,key,symbol,side,qty,now)
                    return
            raise BinanceError("IOC_UNCONFIRMED",unknown=True)
        if qty == 0:
            with db:
                db.execute("UPDATE venue_orders SET status='NO_FILL' WHERE signal_id=? AND role='ENTRY'",(key,))
                signal_queue.terminate_pending(db,key,"MISSED",now,"IOC_NO_FILL")
            return
        entry = D(result["avgPrice"])
        sizing = signal_queue.get(db,f"venue_sizing:{key}")
        fee = D(sizing["fee"]) if sizing else self.mode.fee
        worst_stop = adjusted(stop,-side,STOP_STRESS) if sizing else stop
        risk = qty*(side*(entry-worst_stop)+fee*(entry+worst_stop))
        if sizing:
            risk = max(risk,qty*D(sizing["loss"]))
        with db:
            db.execute("UPDATE paper_trades SET status='OPEN',entry=?,qty=?,remaining=?,filled_at=?,"
                       "risk=?,mark=?,checked=?,taker=?,slip='0',rate='0' WHERE id=? AND status='WAIT_FILL'",
                       (str(entry),str(qty),str(qty),int(result.get("updateTime",now*1000))//1000,
                        str(risk),str(entry),now,str(fee),key))
            if sizing:
                db.execute("INSERT OR IGNORE INTO paper_margin VALUES (?,?,?,?,?)",
                           (key,sizing["leverage"],str(entry*qty/sizing["leverage"]),str(entry*qty),sizing["liq"]))
            self.notice(db,key,"FILLED","Fill entry dikonfirmasi Binance.",fill_price=entry,fill_qty=qty,
                        partial=result["status"] != "FILLED",
                        stamp=int(result.get("updateTime",now*1000))//1000)
        try:
            protective = self.order(db,key,symbol,"SL",stop_order,now)
            if protective["algoStatus"] not in ("NEW","TRIGGERING","TRIGGERED","FINISHED"):
                raise BinanceError("SL_NOT_ACTIVE")
            if protective["algoStatus"] != "NEW":
                return
        except (BinanceError,KeyError) as exc:
            self.block(db,key,now,"SL_UNCONFIRMED")
            self.emergency(db,key,symbol,side,qty,now)
            return
        if sizing:
            pos = next((p for p in self.api.call("positions",symbol=symbol)
                        if p["symbol"] == symbol and D(p["positionAmt"])),None)
            if not pos:
                return  # reconciliation verifies the close and cancels remaining orders
            liq = D(pos["liquidationPrice"])
            if not (liq == 0 and side == 1) and not _buffer_ok(entry,worst_stop,side,liq,D(".02")):
                self.block(db,key,now,"ACTUAL_LIQUIDATION_BUFFER")
                self.emergency(db,key,symbol,side,qty,now)
                return
            with db:
                db.execute("UPDATE paper_margin SET liq_estimate=? WHERE id=?",(str(liq),key))
        for role,amount in zip(("TP1","TP2"),split_targets(qty,rules.step)):
            if amount <= 0:
                continue
            if amount < rules.minimum:
                self.block(db,key,now,"TP_BELOW_MIN_QTY_SL_ONLY")
                return
            target = quantize_step(D(signal[role.lower()]),rules.tick,up=side==1)
            self.order(db,key,symbol,role,dict(base,type="TAKE_PROFIT_MARKET",
                       triggerPrice=format(target,"f"),quantity=format(amount,"f"),reduceOnly="true"),now)
        with db:
            self.notice(db,key,"PROTECTED","Entry terkonfirmasi, proteksi dan target tercatat.")

    def emergency(self, db, key, symbol, side, expected, now):
        try:
            attempts = db.execute(
                "SELECT client_id,role,status,request FROM venue_orders WHERE signal_id=? "
                "AND (role='EMERGENCY' OR role GLOB 'EMERGENCY:*') ORDER BY rowid DESC",(key,)
            ).fetchall()
            if attempts:
                cid, _, status, request = attempts[0]
                if status == "REJECTED":
                    raise BinanceError("EMERGENCY_MANUAL_REQUIRED")
                previous = self.lookup(db,cid,symbol)
                if previous["status"] not in TERMINAL:
                    raise BinanceError("EMERGENCY_UNCONFIRMED")
            positions = self.api.call("positions")
            size = next((D(p["positionAmt"]) for p in positions if p["symbol"]==symbol),D(0))
            if not size:
                return
            if side*size <= 0 or abs(size) != expected:
                raise BinanceError("EMERGENCY_MANUAL_REQUIRED")
            if attempts and D(json.loads(request)["quantity"])-D(previous["executedQty"]) != abs(size):
                raise BinanceError("EMERGENCY_RESIDUAL_UNCONFIRMED")
            if attempts and (D(previous["executedQty"]) <= 0 or len(attempts) >= 5):
                raise BinanceError("EMERGENCY_MANUAL_REQUIRED")
            role = "EMERGENCY" if not attempts else f"EMERGENCY:{len(attempts)+1}"
            self.order(db,key,symbol,role,dict(symbol=symbol,side="SELL" if side==1 else "BUY",
                       type="MARKET",reduceOnly="true",quantity=format(abs(size),"f"),
                       newOrderRespType="RESULT"),now)
        except BinanceError as exc:
            self.block(db,key,now,exc.code if isinstance(exc.code,str) and
                       exc.code.startswith("EMERGENCY_") else "EMERGENCY_UNCONFIRMED")

    def filled_qty(self, symbol, actual_order_id):
        if not actual_order_id or str(actual_order_id) == "0":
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
        base = dict(symbol=symbol,side=exit_side,algoType="CONDITIONAL",workingType=SL_WORKING_TYPE)
        orders = {role:(cid,status) for cid,role,status in db.execute(
            "SELECT client_id,role,status FROM venue_orders WHERE signal_id=?",(key,))}
        if "EMERGENCY" in orders:
            self.emergency(db,key,symbol,side,remaining,now)
            return
        active_sl = None
        if "SL" in orders:
            cid, status = orders["SL"]
            if status == "REJECTED":
                self.emergency(db,key,symbol,side,remaining,now)
                return
            sl = self.lookup(db,cid,symbol,True,allow_missing=True)
            if sl is None and any(o.get("clientAlgoId") == cid for o in self.api.call("algos")):
                self.block(db,key,now,"SL_UNCONFIRMED")
                return
            if sl is None:
                pass
            elif sl.get("algoStatus") == "NEW":
                active_sl = sl
            elif sl.get("algoStatus") in ALGO_ACTIVE:
                actual = sl.get("actualOrderId")
                if actual and str(actual) != "0":
                    exit_order = self.api.call("query",symbol=symbol,orderId=str(actual))
                    if exit_order["status"] in TERMINAL:
                        self.block(db,key,now,"SL_NO_LONGER_ACTIVE")
                        self.emergency(db,key,symbol,side,remaining,now)
                return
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

        qty = D(signal.get("_entry_qty", remaining))
        first, second = split_targets(qty,rules.step)
        exits = {}
        outstanding = D(0)
        filled_total = D(0)
        for role, planned in (("TP1",first),("TP2",second)):
            if role not in orders:
                continue
            cid, status = orders[role]
            if status == "REJECTED":
                exits[role] = status
                continue
            data = self.lookup(db,cid,symbol,True,allow_missing=True,missing_status="MISSING_UNCONFIRMED")
            if data is None:
                self.block(db,key,now,f"{role}_STATUS_UNKNOWN")
                return
            status = data["algoStatus"]
            if status not in ALGO_ACTIVE | ALGO_TERMINAL:
                self.block(db,key,now,f"{role}_STATUS_UNKNOWN")
                return
            done = self.filled_qty(symbol,data.get("actualOrderId"))
            amount = D(data.get("quantity",planned))
            if not 0 <= done <= amount:
                self.block(db,key,now,"TP_SIZE_MISMATCH")
                return
            filled_total += done
            if status in ALGO_ACTIVE:
                outstanding += amount-done
            exits[role] = status

        if remaining != qty-filled_total or outstanding > remaining or remaining % rules.step:
            self.block(db,key,now,"TP_SIZE_MISMATCH")
            return
        uncovered = remaining-outstanding
        desired = []
        if "TP1" not in exits and "TP2" not in exits and first:
            desired.append(("TP1",first))
            uncovered -= first
        if "TP2" not in exits and uncovered > 0:
            desired.append(("TP2",uncovered))
            uncovered = D(0)
        if uncovered:
            self.block(db,key,now,"TP_TERMINAL_RESIDUAL_SL_ONLY")
        for role, amount in desired:
            target = quantize_step(D(signal[role.lower()]),rules.tick,up=side==1)
            if amount < rules.minimum:
                self.block(db,key,now,"TP_BELOW_MIN_QTY_SL_ONLY")
                return
            try:
                self.order(db,key,symbol,role,dict(base,type="TAKE_PROFIT_MARKET",
                           triggerPrice=format(target,"f"),quantity=format(amount,"f"),reduceOnly="true"),now)
            except BinanceError:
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
                if pos:
                    signal["_entry_qty"] = str(qty)
                    self.ensure_protection(db,key,symbol,side,signal,remaining,rules,now)
                orders = db.execute("SELECT client_id,role,status FROM venue_orders WHERE signal_id=?",(key,)).fetchall()
                confirmed_ids = {}

                for cid,role,status in orders:
                    if status == "REJECTED":
                        continue
                    is_algo = role in ("TP1","TP2","SL")
                    data = self.lookup(db,cid,symbol,is_algo,allow_missing=True,
                                       missing_status="MISSING_UNCONFIRMED")
                    if data is None:
                        continue
                    if is_algo and not pos and data.get("algoStatus") == "NEW":
                        cancelled = self.api.call("cancel_algo",clientAlgoId=cid)
                        if cancelled.get("algoStatus") in ALGO_TERMINAL:
                            data = self.log_order(db,cid,cancelled,True)
                        else:
                            data = self.lookup(db,cid,symbol,True)
                        if data["algoStatus"] not in ALGO_TERMINAL:
                            raise BinanceError("CANCEL_UNCONFIRMED")
                    elif not pos and ((is_algo and data["algoStatus"] not in ALGO_TERMINAL)
                                      or (not is_algo and data["status"] not in TERMINAL)):
                        raise BinanceError("EXIT_TERMINAL_UNCONFIRMED")
                    exchange_id = data.get("actualOrderId") if is_algo else data.get("orderId")
                    if exchange_id and str(exchange_id) != "0":
                        confirmed_ids[str(exchange_id)] = role

                if pos:
                    mark = D(pos["markPrice"])
                    with db:
                        db.execute("UPDATE paper_trades SET status=?,remaining=?,mark=?,checked=? WHERE id=?",
                                   ("TP1_PARTIAL" if remaining<qty else "OPEN",str(remaining),str(mark),now,key))
                self.capture(db,key,symbol,side,qty,confirmed_ids,now,closed=not pos)
                if not pos and not (set(confirmed_ids.values())-{"ENTRY"}):
                    self.block(db,key,now,"UNATTRIBUTED_CLOSE")
            except (BinanceError,KeyError,ValueError,TypeError,InvalidOperation) as exc:
                # Unknown/transport status must fail closed without retries that could duplicate.
                self.block(db,key,now,exc.code if isinstance(exc,BinanceError) else "RECONCILIATION_ERROR")

    def capture(self, db, key, symbol, side, qty, orders, now, *, closed):
        start = db.execute("SELECT sent_at FROM paper_signals WHERE id=?",(key,)).fetchone()[0]
        # Query by order id so a recent unrelated order cannot hide these fills.
        new_fills = []
        for order_id,role in orders.items():
            for fill in self.api.call("trades",symbol=symbol,orderId=order_id,limit=1000):
                if str(fill["orderId"]) == order_id:
                    new_fills.append((role,fill))
        with db:
            batches = {}
            for role,fill in new_fills:
                inserted = db.execute("INSERT OR IGNORE INTO venue_fills VALUES (?,?,?,?,?,?,?,?,?,?)",
                                      (symbol,str(fill["id"]),key,role,fill["time"],fill["price"],fill["qty"],
                                       fill["commission"],fill["commissionAsset"],fill["realizedPnl"])).rowcount
                if inserted and role in {"TP1","TP2","SL"}:
                    batches.setdefault(role,[]).append(fill)
            for role,batch in batches.items():
                size = sum((D(f["qty"]) for f in batch),D(0))
                price = sum((D(f["price"])*D(f["qty"]) for f in batch),D(0))/size
                net = (sum((D(f["realizedPnl"])-D(f["commission"]) for f in batch),D(0))
                       if all(f["commissionAsset"]=="USDT" for f in batch) else None)
                last = max(batch,key=lambda f:(f["time"],str(f["id"])))
                self.notice(db,key,f"{role}:{last['id']}","Fill exit dikonfirmasi Binance.",
                            fill_price=price,fill_qty=size,pnl=net,partial=not closed,stamp=last["time"]//1000)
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
