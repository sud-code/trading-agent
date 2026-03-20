"""risk/manager.py  —  All risk gates in one place."""

import os
from datetime import datetime


class RiskManager:
    def __init__(self, capital, max_risk_pct=0.02, max_daily_loss_pct=0.05,
                 min_confidence=0.65, max_trades=10, pause_flag="/tmp/groww_trading_paused"):
        self.capital        = capital
        self.max_risk_pct   = max_risk_pct
        self.max_daily_loss = capital * max_daily_loss_pct
        self.min_confidence = min_confidence
        self.max_trades     = max_trades
        self.pause_flag     = pause_flag
        self.daily_loss     = 0.0
        self.trades_today   = 0

    def approve(self, decision: dict) -> tuple[bool, str]:
        if os.path.exists(self.pause_flag):
            return False, "⏸ Trading paused by user"

        if not self._is_market_hours():
            return False, f"Outside market hours ({datetime.now().strftime('%H:%M')} IST)"

        if self.daily_loss >= self.max_daily_loss:
            return False, f"Daily loss limit hit ₹{self.daily_loss:.0f} / ₹{self.max_daily_loss:.0f}"

        if self.trades_today >= self.max_trades:
            return False, f"Max {self.max_trades} trades/day reached"

        conf = decision.get("confidence", 0)
        if conf < self.min_confidence:
            return False, f"Confidence {conf:.0%} < {self.min_confidence:.0%} threshold"

        if not decision.get("stop_loss"):
            return False, "No stop-loss provided"

        # Risk amount check
        entry  = decision.get("price") or decision.get("close") or 0
        sl     = decision.get("stop_loss", 0)
        qty    = decision.get("quantity", 0)
        if entry and sl and qty:
            risk    = abs(entry - sl) * qty
            max_r   = self.capital * self.max_risk_pct
            if risk > max_r:
                return False, f"Trade risk ₹{risk:.0f} > max ₹{max_r:.0f}"

        # Reward:risk ≥ 2:1
        target = decision.get("target", 0)
        if entry and sl and target:
            r = abs(entry - sl)
            if r > 0 and abs(target - entry) / r < 2.0:
                return False, f"R:R {abs(target-entry)/r:.1f}:1 — need ≥ 2:1"

        return True, "OK"

    def record_trade(self, pnl: float = 0.0):
        self.trades_today += 1
        if pnl < 0:
            self.daily_loss += abs(pnl)

    def reset_daily(self):
        self.daily_loss = self.trades_today = 0
        print(f"[Risk] Daily counters reset {datetime.now().strftime('%Y-%m-%d')}")

    def status(self) -> dict:
        return {
            "daily_loss":    f"₹{self.daily_loss:.0f} / ₹{self.max_daily_loss:.0f}",
            "loss_pct_used": f"{self.daily_loss/self.max_daily_loss*100:.1f}%",
            "trades_today":  f"{self.trades_today} / {self.max_trades}",
            "paused":        os.path.exists(self.pause_flag),
            "market_hours":  self._is_market_hours(),
        }

    @staticmethod
    def _is_market_hours() -> bool:
        now = datetime.now()
        if now.weekday() >= 5:
            return False
        h, m = now.hour, now.minute
        return ((h > 9) or (h == 9 and m >= 15)) and \
               ((h < 15) or (h == 15 and m <= 25))
