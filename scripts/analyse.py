"""
scripts/analyse.py  —  On-demand analysis triggered by OpenClaw.
Called when you WhatsApp: "analyse RELIANCE" / "check INFY"

Usage: python scripts/analyse.py RELIANCE
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dotenv import load_dotenv; load_dotenv()

import config
from data.feed import get_groww_client, MarketFeed
from signals.technical import TechnicalSignals
from agent.brain import TradingBrain

def analyse(symbol: str):
    groww   = get_groww_client(config.GROWW_TOTP_TOKEN, config.GROWW_TOTP_SECRET)
    feed    = MarketFeed(groww)
    sig     = TechnicalSignals()
    brain   = TradingBrain(capital=config.CAPITAL)

    df      = feed.get_ohlcv(symbol, interval_mins=5, days=3)
    df      = sig.compute(df)
    quote   = feed.get_quote_summary(symbol)
    summary = sig.summarize(df, symbol, quote=quote)
    text    = brain.analyse_text(summary)

    print(f"\n📊 *{symbol}*  ₹{summary['close']}")
    print(f"   RSI {summary['rsi']} ({summary['rsi_zone']})"
          f" | MACD {summary['macd_trend']}"
          f" | VWAP {summary['price_vs_vwap']}"
          f" | Vol {summary['volume_ratio']}x")
    print(f"   Day Δ {quote['day_change_pct']:+.2f}%"
          f" | IV {quote['iv']:.1f}%"
          f" | OI {quote['oi']:,}")
    print(f"\n🤖 {text}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python scripts/analyse.py SYMBOL")
        sys.exit(1)
    analyse(sys.argv[1].upper())
