"""
execution/orders.py  —  Order placement via Groww API.

Covers both:
  Equity cash orders  (SEGMENT_CASH, PRODUCT_MIS)
  FNO options orders  (SEGMENT_FNO, PRODUCT_NRML)

Always start with paper_trade=True.
"""

from datetime import datetime
from growwapi import GrowwAPI
from monitor.logger import TradeLogger


class OrderManager:
    def __init__(self, groww: GrowwAPI, logger: "TradeLogger", paper_trade: bool = True):
        self.groww       = groww
        self.logger      = logger
        self.paper_trade = paper_trade

    # ── Equity orders ────────────────────────────────────────────────────────

    def place(self, decision: dict) -> dict:
        """Place an equity intraday order (SEGMENT_CASH, PRODUCT_MIS)."""
        if decision.get("action") == "HOLD":
            return {"status": "hold"}
        result = self._paper_eq(decision) if self.paper_trade \
                 else self._live_equity(decision)
        self.logger.log(decision, result)
        return result

    def _paper_eq(self, decision: dict) -> dict:
        print(
            f"  [PAPER EQ] {decision['action']:4s} {decision['trading_symbol']:12s} "
            f"x{decision['quantity']} | SL=Rs{decision.get('stop_loss',0)} "
            f"T=Rs{decision.get('target',0)} | {decision.get('confidence',1):.0%} | "
            f"{decision.get('reason','')}"
        )
        return {"status": "paper",
                "order_id": f"PAPER-EQ-{datetime.now().strftime('%H%M%S')}"}

    def _live_equity(self, decision: dict) -> dict:
        resp = self.groww.place_order(
            trading_symbol   = decision["trading_symbol"],
            quantity         = decision["quantity"],
            validity         = self.groww.VALIDITY_DAY,
            exchange         = self.groww.EXCHANGE_NSE,
            segment          = self.groww.SEGMENT_CASH,
            product          = self.groww.PRODUCT_MIS,
            order_type       = self.groww.ORDER_TYPE_MARKET
                               if decision.get("order_type", "MARKET") == "MARKET"
                               else self.groww.ORDER_TYPE_LIMIT,
            transaction_type = self.groww.TRANSACTION_TYPE_BUY
                               if decision["action"] == "BUY"
                               else self.groww.TRANSACTION_TYPE_SELL,
            price            = decision.get("price"),
        )
        oid = resp.get("groww_order_id", "UNKNOWN")
        print(f"  [LIVE EQ] {decision['action']} {decision['trading_symbol']} "
              f"x{decision['quantity']} -> {oid}")
        return {"status": "live", "order_id": oid}

    # ── Options (FNO) orders ─────────────────────────────────────────────────

    def place_option(
        self,
        trading_symbol:   str,
        lots:             int,
        lot_size:         int,
        transaction_type: str,   # "BUY" or "SELL"
        exchange:         str = "NSE",
        reason:           str = "",
    ) -> dict:
        """
        Place an FNO options order.
        Uses SEGMENT_FNO and PRODUCT_NRML (allows overnight hold).
        quantity = lots x lot_size
        Exchange: NSE for Nifty, BSE for Sensex.
        """
        quantity = lots * lot_size

        if self.paper_trade:
            action = "BUY" if transaction_type == "BUY" else "SELL"
            print(
                f"  [PAPER OPT] {action} {trading_symbol} "
                f"x{lots} lots ({quantity} qty) | {reason}"
            )
            result = {"status": "paper",
                      "order_id": f"PAPER-OPT-{datetime.now().strftime('%H%M%S')}"}
        else:
            groww_exchange = (self.groww.EXCHANGE_NSE
                              if exchange.upper() == "NSE"
                              else self.groww.EXCHANGE_BSE)
            resp = self.groww.place_order(
                trading_symbol   = trading_symbol,
                quantity         = quantity,
                validity         = self.groww.VALIDITY_DAY,
                exchange         = groww_exchange,
                segment          = self.groww.SEGMENT_FNO,
                product          = self.groww.PRODUCT_NRML,
                order_type       = self.groww.ORDER_TYPE_MARKET,
                transaction_type = self.groww.TRANSACTION_TYPE_BUY
                                   if transaction_type == "BUY"
                                   else self.groww.TRANSACTION_TYPE_SELL,
            )
            oid = resp.get("groww_order_id", "UNKNOWN")
            print(f"  [LIVE OPT] {transaction_type} {trading_symbol} "
                  f"x{lots} lots -> {oid}")
            result = {"status": "live", "order_id": oid}

        self.logger.log({
            "action":         transaction_type,
            "trading_symbol": trading_symbol,
            "quantity":       quantity,
            "stop_loss":      None,
            "target":         None,
            "confidence":     1.0,
            "reason":         reason,
            "segment":        "FNO",
        }, result)
        return result

    # ── Square-off ───────────────────────────────────────────────────────────

    def square_off_all(self):
        """Emergency square-off of all open MIS positions."""
        if self.paper_trade:
            print("[PAPER] Square off -- no live positions")
            return
        positions = self.groww.get_positions() or []
        for pos in positions:
            qty = pos.get("quantity", 0)
            if qty == 0:
                continue
            try:
                self.groww.place_order(
                    trading_symbol   = pos["trading_symbol"],
                    quantity         = abs(qty),
                    validity         = self.groww.VALIDITY_DAY,
                    exchange         = self.groww.EXCHANGE_NSE,
                    segment          = self.groww.SEGMENT_CASH,
                    product          = self.groww.PRODUCT_MIS,
                    order_type       = self.groww.ORDER_TYPE_MARKET,
                    transaction_type = self.groww.TRANSACTION_TYPE_SELL
                                       if qty > 0 else self.groww.TRANSACTION_TYPE_BUY,
                )
                print(f"[SQUARE-OFF] {'SELL' if qty>0 else 'BUY'} "
                      f"{pos['trading_symbol']} x{abs(qty)}")
            except Exception as e:
                print(f"[SQUARE-OFF ERROR] {pos['trading_symbol']}: {e}")
