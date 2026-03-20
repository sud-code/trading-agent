"""
scripts/options_scan.py  —  Scan Nifty/BankNifty option chain.
Calculates PCR, Max Pain, and top OI strikes.
Called by OpenClaw: "scan options" / "nifty options"

Usage: python scripts/options_scan.py NIFTY 2025-06-26
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dotenv import load_dotenv; load_dotenv()

import config
from data.feed import get_groww_client, MarketFeed

def scan_options(underlying: str, expiry_date: str):
    groww = get_groww_client(config.GROWW_TOTP_TOKEN, config.GROWW_TOTP_SECRET)
    feed  = MarketFeed(groww)

    print(f"\n📊 {underlying} Options — Expiry {expiry_date}")

    # PCR
    pcr_data   = feed.get_pcr(underlying, expiry_date)
    max_pain   = feed.get_max_pain(underlying, expiry_date)
    spot_price = pcr_data["underlying_ltp"]

    print(f"   Spot:      ₹{spot_price:,.0f}")
    print(f"   Max Pain:  ₹{max_pain:,.0f}")
    print(f"   PCR:       {pcr_data['pcr']:.3f}  ({pcr_data['pcr_signal'].upper()})")
    print(f"   Call OI:   {pcr_data['total_call_oi']:,}")
    print(f"   Put OI:    {pcr_data['total_put_oi']:,}")

    # Top 5 OI strikes
    chain   = feed.get_option_chain(underlying, expiry_date)
    strikes = chain.get("strikes", {})
    sorted_by_total_oi = sorted(
        strikes.items(),
        key=lambda x: x[1].get("CE", {}).get("open_interest", 0)
                    + x[1].get("PE", {}).get("open_interest", 0),
        reverse=True,
    )[:5]

    print(f"\n   Top 5 OI strikes:")
    print(f"   {'Strike':>8}  {'CE LTP':>8}  {'CE OI':>10}  {'PE LTP':>8}  {'PE OI':>10}  {'IV':>6}")
    for strike, data in sorted_by_total_oi:
        ce   = data.get("CE", {})
        pe   = data.get("PE", {})
        iv   = ce.get("greeks", {}).get("iv", 0)
        atm  = "◀ ATM" if abs(int(strike) - spot_price) < 100 else ""
        print(f"   {strike:>8}  {ce.get('ltp',0):>8.1f}  {ce.get('open_interest',0):>10,}  "
              f"{pe.get('ltp',0):>8.1f}  {pe.get('open_interest',0):>10,}  {iv:>5.1f}% {atm}")

    print(f"\n💡 Signal: PCR {pcr_data['pcr_signal'].upper()} | "
          f"Max Pain ₹{max_pain:,.0f} vs Spot ₹{spot_price:,.0f} "
          f"({'above' if max_pain > spot_price else 'below'} spot)")

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python scripts/options_scan.py UNDERLYING EXPIRY_DATE")
        print("Example: python scripts/options_scan.py NIFTY 2025-06-26")
        sys.exit(1)
    scan_options(sys.argv[1].upper(), sys.argv[2])
