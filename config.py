import os
from dotenv import load_dotenv

load_dotenv()

# GROWW_TOTP_TOKEN  = os.getenv("GROWW_TOTP_TOKEN")
# GROWW_TOTP_SECRET = os.getenv("GROWW_TOTP_SECRET")
# ── Anthropic / Claude ────────────────────────────────────────────────────────
# ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")

# ── Capital & risk ────────────────────────────────────────────────────────────
CAPITAL             = 30_000
MAX_RISK_PCT        = 0.02
MAX_DAILY_LOSS_PCT  = 0.05
MIN_CONFIDENCE      = 0.65
MAX_TRADES_PER_DAY  = 10

# ── SAFETY ────────────────────────────────────────────────────────────────────
PAPER_TRADE = True   # always start True

# ══════════════════════════════════════════════════════════════════════════════
# TRADING MODE SWITCHES  ←  flip these to turn each mode on/off
# All three can be True simultaneously — they run independently each cycle.
# ══════════════════════════════════════════════════════════════════════════════
TRADE_STOCKS         = False    # equity cash intraday (watchlist below)
TRADE_NIFTY_OPTIONS  = True   # Nifty 50 weekly CE/PE options (NSE)
TRADE_SENSEX_OPTIONS = True   # Sensex weekly CE/PE options (BSE)

# ── Stock watchlist ───────────────────────────────────────────────────────────
WATCHLIST = [
    "RELIANCE", "HDFCBANK", "INFY",
    "TCS", "ICICIBANK", "WIPRO", "SBIN",
]

# ── Options config ────────────────────────────────────────────────────────────
# ITM_STRIKES: how many strikes in-the-money to buy
#   1 = one strike ITM  (e.g. Nifty at 24500 → CALL 24450, PUT 24550)
#   2 = two strikes ITM (e.g. Nifty at 24500 → CALL 24400, PUT 24600)
ITM_STRIKES = 1

# Max lots to buy per options signal (1 lot = 65 for Nifty, 20 for Sensex)
OPTIONS_MAX_LOTS = 1

# Exit premium if it loses this fraction of entry premium (stop loss on option)
OPTION_SL_PCT = 0.50     # exit if premium drops 50%

# Exit premium if it gains this fraction (target on option)
OPTION_TARGET_PCT = 1.00  # exit if premium doubles (100% gain)

# Minutes before expiry close to force-exit on expiry day (safety)
EXPIRY_EXIT_MINUTES_BEFORE_CLOSE = 30  # exit by 3:00 PM on expiry day

# ── Index specs (strike interval + lot size) ──────────────────────────────────
# Expiry dates are fetched LIVE from Groww's instruments data each cycle --
# no weekday is hardcoded here. Holiday shifts are handled automatically.
#
# FYI current schedule (2025):
#   Nifty  -> Tuesday  (NSE changed from Thursday in 2023)
#   Sensex -> Thursday (BSE)
# But the code never relies on this -- always reads from instruments.
#
# lot_size: also read live from instruments. Values below are safe fallbacks
# if the instruments fetch fails (rare).
INDEX_SPECS = {
    "NIFTY": {
        "exchange":        "NSE",
        "strike_interval": 50,
        "lot_size":        65,    # fallback only -- live value used in practice
        "segment":         "CASH",
    },
    "SENSEX": {
        "exchange":        "BSE",
        "strike_interval": 100,
        "lot_size":        20,    # fallback only
        "segment":         "CASH",
    },
}

# ── Pause flag ────────────────────────────────────────────────────────────────
PAUSE_FLAG = "/tmp/groww_trading_paused"
