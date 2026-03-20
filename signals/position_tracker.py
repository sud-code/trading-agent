"""
signals/position_tracker.py  —  Persistent position state tracker.

Handles two position types:
  1. Stock positions  (EMA crossover on equity)
  2. Options positions (CE/PE contracts on Nifty/Sensex)

State written to logs/positions.json — survives process restarts.

Stock evaluate() returns:
  "BUY" | "SELL" | "EXIT_LONG" | "EXIT_SHORT" | "HOLD"

Options evaluate_option() returns:
  "ENTER"      — no position open, signal fired, enter now
  "HOLD"       — position open, signal unchanged, keep holding
  "EXIT_FLIP"  — signal reversed (EMA crossover flipped)
  "EXIT_SL"    — premium dropped below stop-loss threshold
  "EXIT_TARGET"— premium hit target
  "EXIT_EXPIRY"— expiry day, time to exit
  "ROLLOVER"   — stored contract has expired, need to re-enter with new week
"""

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

STATE_FILE = Path(__file__).parent.parent / "logs" / "positions.json"


class PositionTracker:
    def __init__(self, state_file: str = str(STATE_FILE)):
        self.state_file = state_file
        self._state: dict[str, dict] = self._load()

    # ══════════════════════════════════════════════════════════════════════════
    # STOCK POSITIONS  (EMA crossover)
    # ══════════════════════════════════════════════════════════════════════════

    def evaluate(
        self,
        symbol:        str,
        ema_crossover: str,
        ema_state:     str,
        close:         float,
        quantity:      int,
    ) -> dict:
        pos       = self._state.get(symbol, {"direction": "flat"})
        direction = pos.get("direction", "flat")

        if direction == "flat":
            if ema_crossover == "BUY":
                self._open(symbol, "long", close, quantity)
                return {"action": "BUY",
                        "reason": f"EMA(10) crossed ABOVE EMA(20) at ₹{close} → long",
                        "strategy": "ema_crossover"}
            if ema_crossover == "SELL":
                self._open(symbol, "short", close, quantity)
                return {"action": "SELL",
                        "reason": f"EMA(10) crossed BELOW EMA(20) at ₹{close} → short",
                        "strategy": "ema_crossover"}
            return {"action": "HOLD", "reason": "Flat — waiting for crossover",
                    "strategy": "ema_crossover"}

        if direction == "long":
            if ema_state == "above":
                entry = pos.get("entry_price", close)
                pnl   = (close - entry) * pos.get("quantity", quantity)
                return {"action": "HOLD",
                        "reason": (f"Holding LONG ₹{entry:.2f} → ₹{close:.2f} | "
                                   f"P&L ₹{pnl:+.0f} | EMA10 still above EMA20"),
                        "strategy": "ema_crossover"}
            entry = pos.get("entry_price", close)
            pnl   = (close - entry) * pos.get("quantity", quantity)
            self._close(symbol)
            return {"action": "EXIT_LONG",
                    "reason": (f"EMA(10) crossed BELOW EMA(20) → exit long | "
                               f"Entry ₹{entry:.2f} Exit ₹{close:.2f} P&L ₹{pnl:+.0f}"),
                    "strategy": "ema_crossover", "pnl": round(pnl, 2)}

        if direction == "short":
            if ema_state == "below":
                entry = pos.get("entry_price", close)
                pnl   = (entry - close) * pos.get("quantity", quantity)
                return {"action": "HOLD",
                        "reason": (f"Holding SHORT ₹{entry:.2f} → ₹{close:.2f} | "
                                   f"P&L ₹{pnl:+.0f} | EMA10 still below EMA20"),
                        "strategy": "ema_crossover"}
            entry = pos.get("entry_price", close)
            pnl   = (entry - close) * pos.get("quantity", quantity)
            self._close(symbol)
            return {"action": "EXIT_SHORT",
                    "reason": (f"EMA(10) crossed ABOVE EMA(20) → exit short | "
                               f"Entry ₹{entry:.2f} Exit ₹{close:.2f} P&L ₹{pnl:+.0f}"),
                    "strategy": "ema_crossover", "pnl": round(pnl, 2)}

        return {"action": "HOLD", "reason": "No action", "strategy": "ema_crossover"}

    # ══════════════════════════════════════════════════════════════════════════
    # OPTIONS POSITIONS  (Nifty/Sensex CE/PE)
    # ══════════════════════════════════════════════════════════════════════════

    def evaluate_option(
        self,
        underlying:      str,    # "NIFTY" or "SENSEX"
        ema_crossover:   str,    # "BUY" | "SELL" | "HOLD"
        ema_state:       str,    # "above" | "below"
        current_ltp:     float,  # current option premium (0 if no position)
        new_contract:    dict,   # from resolve_option_contract()
        sl_pct:          float = 0.50,
        target_pct:      float = 1.00,
        expiry_exit_mins: int  = 60,
    ) -> dict:
        """
        Evaluate what to do with the options position for this underlying.

        Returns dict with:
          action:   ENTER | HOLD | EXIT_FLIP | EXIT_SL | EXIT_TARGET | EXIT_EXPIRY | ROLLOVER
          reason:   human-readable explanation
          contract: the contract to act on (new_contract for ENTER, stored for exits)
        """
        key = f"OPT_{underlying.upper()}"
        pos = self._state.get(key)

        # ── No open position ────────────────────────────────────────────────
        if not pos:
            if ema_crossover in ("BUY", "SELL"):
                option_type = "CE" if ema_crossover == "BUY" else "PE"
                # Only enter if the new contract matches the signal direction
                if new_contract.get("option_type") == option_type:
                    self._open_option(key, new_contract, new_contract.get("ltp", 0))
                    return {
                        "action":   "ENTER",
                        "reason":   (f"EMA {'bullish' if ema_crossover=='BUY' else 'bearish'} → "
                                     f"buying {option_type} {new_contract['trading_symbol']} "
                                     f"@ ₹{new_contract.get('ltp', 0):.2f}"),
                        "contract": new_contract,
                    }
            return {"action": "HOLD", "reason": "Flat — waiting for EMA crossover",
                    "contract": None}

        # ── Have an open position ───────────────────────────────────────────
        stored_symbol  = pos.get("trading_symbol", "")
        stored_expiry  = pos.get("expiry_date", "")
        stored_type    = pos.get("option_type", "")
        entry_premium  = pos.get("entry_premium", 0)
        stored_lots    = pos.get("lots", 1)
        lot_size       = pos.get("lot_size", 1)

        # 1. ROLLOVER — stored contract has expired
        if self._is_expired(stored_expiry):
            self._close_option(key)
            # Auto re-enter with new contract if signal still active
            if (stored_type == "CE" and ema_state == "above") or \
               (stored_type == "PE" and ema_state == "below"):
                self._open_option(key, new_contract, new_contract.get("ltp", 0))
                pnl_approx = 0   # expired worthless or closed near 0 — log separately
                return {
                    "action":   "ROLLOVER",
                    "reason":   (f"Contract {stored_symbol} expired → rolling to "
                                 f"{new_contract['trading_symbol']} @ ₹{new_contract.get('ltp',0):.2f}"),
                    "old_symbol":   stored_symbol,
                    "contract":     new_contract,
                }
            return {"action": "EXIT_EXPIRY",
                    "reason": f"Contract {stored_symbol} expired — closed",
                    "contract": {"trading_symbol": stored_symbol, "lots": stored_lots,
                                 "exchange": pos.get("exchange", "NSE")}}

        # 2. EXPIRY DAY EXIT — exit before close to avoid expiry risk
        if self._is_expiry_day_exit(stored_expiry, expiry_exit_mins):
            self._close_option(key)
            pnl = (current_ltp - entry_premium) * stored_lots * lot_size
            return {
                "action":   "EXIT_EXPIRY",
                "reason":   (f"Expiry day — exiting {stored_symbol} "
                             f"@ ₹{current_ltp:.2f} | P&L ₹{pnl:+.0f}"),
                "contract": {"trading_symbol": stored_symbol, "lots": stored_lots,
                             "exchange": pos.get("exchange", "NSE")},
                "pnl":      round(pnl, 2),
            }

        # 3. SIGNAL FLIP — EMA crossover reversed
        wrong_alignment = (stored_type == "CE" and ema_state == "below") or \
                          (stored_type == "PE" and ema_state == "above")
        if wrong_alignment:
            self._close_option(key)
            pnl = (current_ltp - entry_premium) * stored_lots * lot_size
            return {
                "action":   "EXIT_FLIP",
                "reason":   (f"EMA flipped against {stored_type} position → "
                             f"exit {stored_symbol} @ ₹{current_ltp:.2f} | P&L ₹{pnl:+.0f}"),
                "contract": {"trading_symbol": stored_symbol, "lots": stored_lots,
                             "exchange": pos.get("exchange", "NSE")},
                "pnl":      round(pnl, 2),
            }

        # 4. PREMIUM STOP LOSS — option lost too much value
        if entry_premium > 0:
            premium_change_pct = (current_ltp - entry_premium) / entry_premium
            if premium_change_pct <= -sl_pct:
                self._close_option(key)
                pnl = (current_ltp - entry_premium) * stored_lots * lot_size
                return {
                    "action":   "EXIT_SL",
                    "reason":   (f"Premium SL: down {premium_change_pct:.0%} "
                                 f"(entry ₹{entry_premium:.2f} → now ₹{current_ltp:.2f}) | "
                                 f"P&L ₹{pnl:+.0f}"),
                    "contract": {"trading_symbol": stored_symbol, "lots": stored_lots,
                                 "exchange": pos.get("exchange", "NSE")},
                    "pnl":      round(pnl, 2),
                }

            # 5. PREMIUM TARGET HIT
            if premium_change_pct >= target_pct:
                self._close_option(key)
                pnl = (current_ltp - entry_premium) * stored_lots * lot_size
                return {
                    "action":   "EXIT_TARGET",
                    "reason":   (f"Target hit: up {premium_change_pct:.0%} "
                                 f"(entry ₹{entry_premium:.2f} → now ₹{current_ltp:.2f}) | "
                                 f"P&L ₹{pnl:+.0f}"),
                    "contract": {"trading_symbol": stored_symbol, "lots": stored_lots,
                                 "exchange": pos.get("exchange", "NSE")},
                    "pnl":      round(pnl, 2),
                }

        # 6. HOLD — all checks passed, keep position
        pnl = (current_ltp - entry_premium) * stored_lots * lot_size if entry_premium > 0 else 0
        return {
            "action":   "HOLD",
            "reason":   (f"Holding {stored_type} {stored_symbol} | "
                         f"Entry ₹{entry_premium:.2f} Now ₹{current_ltp:.2f} | "
                         f"Unrealised P&L ₹{pnl:+.0f} | "
                         f"Expiry {stored_expiry}"),
            "contract": {"trading_symbol": stored_symbol, "lots": stored_lots,
                         "exchange": pos.get("exchange", "NSE")},
        }

    # ══════════════════════════════════════════════════════════════════════════
    # State queries
    # ══════════════════════════════════════════════════════════════════════════

    def is_flat(self, symbol: str) -> bool:
        return self._state.get(symbol, {}).get("direction", "flat") == "flat"

    def has_option_position(self, underlying: str) -> bool:
        key = f"OPT_{underlying.upper()}"
        return key in self._state

    def get_option_position(self, underlying: str) -> dict:
        return self._state.get(f"OPT_{underlying.upper()}", {})

    def all_positions(self) -> dict:
        return {k: v for k, v in self._state.items()
                if v.get("direction", "flat") != "flat" or k.startswith("OPT_")}

    def positions_summary(self) -> str:
        lines = []
        for key, pos in self._state.items():
            if key.startswith("OPT_"):
                sym    = pos.get("trading_symbol", key)
                ep     = pos.get("entry_premium", 0)
                lots   = pos.get("lots", 1)
                expiry = pos.get("expiry_date", "")
                otype  = pos.get("option_type", "")
                e      = "🟢" if otype == "CE" else "🔴"
                lines.append(f"  {e} {sym} x{lots} lots @ ₹{ep:.2f} (exp {expiry})")
            elif pos.get("direction", "flat") != "flat":
                direction = pos["direction"].upper()
                entry     = pos.get("entry_price", 0)
                qty       = pos.get("quantity", 0)
                e         = "🟢" if direction == "LONG" else "🔴"
                lines.append(f"  {e} {key} {direction} x{qty} @ ₹{entry:.2f}")
        if not lines:
            return "No open positions"
        return "📌 Open positions:\n" + "\n".join(lines)

    def reset_all(self):
        self._state = {}
        self._save()

    # ══════════════════════════════════════════════════════════════════════════
    # Internals
    # ══════════════════════════════════════════════════════════════════════════

    def _open(self, symbol, direction, price, quantity):
        self._state[symbol] = {
            "direction":   direction,
            "entry_price": price,
            "entry_time":  datetime.now().isoformat(),
            "quantity":    quantity,
            "strategy":    "ema_crossover",
        }
        self._save()

    def _close(self, symbol):
        self._state.pop(symbol, None)
        self._save()

    def _open_option(self, key: str, contract: dict, entry_premium: float):
        self._state[key] = {
            "trading_symbol": contract.get("trading_symbol"),
            "option_type":    contract.get("option_type"),
            "strike":         contract.get("strike"),
            "expiry_date":    contract.get("expiry_date"),
            "underlying":     contract.get("underlying"),
            "exchange":       contract.get("exchange", "NSE"),
            "lots":           contract.get("lots", 1),
            "lot_size":       contract.get("lot_size", 1),
            "entry_premium":  entry_premium,
            "entry_time":     datetime.now().isoformat(),
        }
        self._save()

    def _close_option(self, key: str):
        self._state.pop(key, None)
        self._save()

    @staticmethod
    def _is_expired(expiry_date_str: str) -> bool:
        try:
            return datetime.strptime(expiry_date_str, "%Y-%m-%d").date() < date.today()
        except Exception:
            return False

    @staticmethod
    def _is_expiry_day_exit(expiry_date_str: str, minutes_before_close: int) -> bool:
        """
        True if today is the expiry day AND we're within `minutes_before_close`
        of 3:30 PM IST.

        Uses the stored expiry_date (which came from Groww instruments, already
        holiday-adjusted) -- no weekday assumptions needed.
        """
        try:
            expiry = datetime.strptime(expiry_date_str, "%Y-%m-%d").date()
            if expiry != date.today():
                return False
            now        = datetime.now()
            close_time = now.replace(hour=15, minute=30, second=0, microsecond=0)
            exit_after = close_time - timedelta(minutes=minutes_before_close)
            return now >= exit_after
        except Exception:
            return False

    def _load(self) -> dict:
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file) as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save(self):
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        with open(self.state_file, "w") as f:
            json.dump(self._state, f, indent=2)
