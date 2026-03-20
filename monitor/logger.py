"""monitor/logger.py  —  SQLite trade log."""

import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "logs" / "trades.db"


class TradeLogger:
    def __init__(self, db_path=str(DB_PATH)):
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as c:
            c.execute("""CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT, action TEXT, symbol TEXT, quantity INTEGER,
                stop_loss REAL, target REAL, confidence REAL,
                reason TEXT, status TEXT, order_id TEXT, pnl REAL DEFAULT 0
            )""")

    def log(self, decision: dict, result: dict):
        with sqlite3.connect(self.db_path) as c:
            c.execute("""INSERT INTO trades
                (ts,action,symbol,quantity,stop_loss,target,confidence,reason,status,order_id)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (datetime.now().isoformat(),
                 decision.get("action"), decision.get("trading_symbol"),
                 decision.get("quantity"), decision.get("stop_loss"),
                 decision.get("target"), decision.get("confidence"),
                 decision.get("reason"), result.get("status"), result.get("order_id")))

    def today_summary(self) -> str:
        today = datetime.now().strftime("%Y-%m-%d")
        with sqlite3.connect(self.db_path) as c:
            rows = c.execute(
                "SELECT action,symbol,quantity,stop_loss,target,confidence,status,pnl "
                "FROM trades WHERE ts LIKE ? ORDER BY ts DESC",
                (f"{today}%",)).fetchall()
        if not rows:
            return f"No trades today ({today})"
        lines = [f"📊 Trades {today} ({len(rows)} total)"]
        total = 0.0
        for action, sym, qty, sl, tgt, conf, status, pnl in rows:
            e = "🟢" if action == "BUY" else "🔴"
            p = "📄" if status == "paper" else "💰"
            total += pnl or 0
            lines.append(f"{e}{p} {action} {sym} x{qty} | SL={sl} T={tgt} "
                         f"| {conf:.0%} | P&L ₹{pnl or 0:.0f}")
        lines.append(f"\n💰 Total P&L: ₹{total:.0f}")
        return "\n".join(lines)


if __name__ == "__main__":
    print(TradeLogger().today_summary())
