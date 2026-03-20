"""
data/options_helper.py  --  Everything options-specific.

Expiry dates are fetched LIVE from Groww's instruments data, not calculated
from weekday rules. This means:
  - Holiday shifts (SEBI moves expiry from Tue to Mon) are handled automatically
  - Correct as long as Groww's instruments CSV is up to date (it is)
  - No manual intervention needed week to week, year to year

Current weekly expiry schedule (as of 2025):
  Nifty  -> Tuesday  (was Thursday until 2023, changed by NSE)
  Sensex -> Thursday (BSE)
  But we NEVER hardcode these -- we always read from instruments.

How it works:
  ExpiryCache fetches get_all_instruments() once, filters FNO options for
  the underlying, extracts sorted unique expiry dates, and caches for 4 hours.
  get_nearest_expiry() picks the nearest date that is still tradeable.
"""

import time
import pandas as pd
from datetime import date, datetime, timedelta
from typing import Optional
from growwapi import GrowwAPI


# ============================================================================
# Expiry cache -- fetches from instruments, caches for CACHE_TTL_HOURS
# ============================================================================

CACHE_TTL_HOURS = 4   # re-fetch instruments every 4 hours

class ExpiryCache:
    """
    Maintains a cached list of upcoming expiry dates per underlying,
    sourced from Groww's live instruments data.

    Usage:
        cache = ExpiryCache(groww)
        expiry = cache.get_nearest(underlying="NIFTY", exchange="NSE")
        all_expiries = cache.get_all(underlying="NIFTY", exchange="NSE")
    """

    def __init__(self, groww: GrowwAPI):
        self.groww      = groww
        self._cache: dict[str, list[str]] = {}   # underlying -> [sorted expiry strings]
        self._fetched_at: float = 0.0

    def _is_stale(self) -> bool:
        return (time.time() - self._fetched_at) > CACHE_TTL_HOURS * 3600

    def _refresh(self):
        """
        Fetch all instruments and extract FNO option expiry dates.
        Instruments DataFrame columns include:
          exchange, trading_symbol, underlying_symbol, instrument_type,
          segment, expiry_date, strike_price, lot_size, ...
        """
        try:
            df = self.groww.get_all_instruments()

            # Filter: FNO options only (CE and PE), with a valid expiry_date
            fno = df[
                (df["segment"] == "FNO") &
                (df["instrument_type"].isin(["CE", "PE"])) &
                (df["expiry_date"].notna())
            ].copy()

            # Parse expiry_date to actual date objects
            fno["expiry_date"] = pd.to_datetime(fno["expiry_date"], errors="coerce").dt.date

            today = date.today()

            self._cache = {}
            for underlying in fno["underlying_symbol"].dropna().unique():
                subset  = fno[fno["underlying_symbol"] == underlying]
                expiries = sorted(
                    {str(d) for d in subset["expiry_date"].dropna() if d >= today}
                )
                if expiries:
                    self._cache[underlying.upper()] = expiries

            self._fetched_at = time.time()
            print(f"  [ExpiryCache] Refreshed -- "
                  f"{sum(len(v) for v in self._cache.values())} expiry dates "
                  f"across {len(self._cache)} underlyings")

        except Exception as e:
            print(f"  [ExpiryCache] Refresh failed: {e}")
            # Keep stale cache rather than crash -- better than nothing

    def get_all(self, underlying: str, exchange: str = "NSE") -> list[str]:
        """
        Return all upcoming expiry dates for this underlying, sorted ascending.
        Dates are strings in 'YYYY-MM-DD' format.
        """
        if self._is_stale():
            self._refresh()
        return self._cache.get(underlying.upper(), [])

    def get_nearest(self, underlying: str, exchange: str = "NSE") -> Optional[str]:
        """
        Return the nearest upcoming expiry date that is still tradeable.

        Tradeability rule:
          - Future dates:  always tradeable
          - Today:         tradeable only if time < 2:30 PM IST
                           (options stop being meaningful after that)
          - Past dates:    not tradeable

        Returns None if no valid expiry found (should not happen in practice).
        """
        expiries = self.get_all(underlying, exchange)
        now      = datetime.now()
        today    = date.today()

        # Cutoff: if it's past 2:30 PM, today's expiry is no longer usable
        past_cutoff = (now.hour > 14) or (now.hour == 14 and now.minute >= 30)

        for expiry_str in expiries:
            expiry = datetime.strptime(expiry_str, "%Y-%m-%d").date()
            if expiry > today:
                return expiry_str          # future -- always valid
            if expiry == today and not past_cutoff:
                return expiry_str          # today but before 2:30 PM
            # else: today after cutoff or past date -- keep looking

        return None   # all expiries exhausted -- very unlikely

    def get_next_after(self, underlying: str, current_expiry: str,
                       exchange: str = "NSE") -> Optional[str]:
        """
        Return the expiry date immediately after `current_expiry`.
        Used for rollover: when current contract expires, what's next?
        """
        expiries = self.get_all(underlying, exchange)
        try:
            idx = expiries.index(current_expiry)
            if idx + 1 < len(expiries):
                return expiries[idx + 1]
        except ValueError:
            pass
        # current_expiry not in list (already passed) -- return nearest
        return self.get_nearest(underlying, exchange)

    def force_refresh(self):
        """Force an immediate re-fetch (call this at market open)."""
        self._fetched_at = 0.0
        self._refresh()


# ============================================================================
# Standalone get_nearest_expiry -- convenience wrapper for main.py
# ============================================================================

# Module-level cache instance (shared across calls within one process)
_cache_instance: Optional[ExpiryCache] = None


def get_expiry_cache(groww: GrowwAPI) -> ExpiryCache:
    """Get or create the module-level expiry cache."""
    global _cache_instance
    if _cache_instance is None:
        _cache_instance = ExpiryCache(groww)
    else:
        # Update groww client reference (auth token rotates)
        _cache_instance.groww = groww
    return _cache_instance


def get_nearest_expiry(groww: GrowwAPI, underlying: str, exchange: str = "NSE") -> str:
    """
    Top-level convenience function.
    Returns nearest tradeable expiry as 'YYYY-MM-DD'.
    Raises RuntimeError if none found.
    """
    cache  = get_expiry_cache(groww)
    result = cache.get_nearest(underlying, exchange)
    if result is None:
        raise RuntimeError(
            f"No upcoming expiry found for {underlying}. "
            f"Check if FNO trading is suspended or instruments are stale."
        )
    return result


def get_all_expiries(groww: GrowwAPI, underlying: str, exchange: str = "NSE") -> list[str]:
    """Return all upcoming expiry dates for the underlying."""
    return get_expiry_cache(groww).get_all(underlying, exchange)


def force_refresh_expiry_cache(groww: GrowwAPI):
    """Call at 9:15 AM market open to ensure fresh expiry data."""
    get_expiry_cache(groww).force_refresh()


def expiry_has_passed(expiry_date_str: str) -> bool:
    """Returns True if a stored contract's expiry date is in the past."""
    try:
        return datetime.strptime(expiry_date_str, "%Y-%m-%d").date() < date.today()
    except Exception:
        return False


# ============================================================================
# ITM strike calculation
# ============================================================================

def get_itm_strike(
    spot:             float,
    option_type:      str,   # "CE" or "PE"
    strike_interval:  int,
    itm_count:        int = 1,
) -> int:
    """
    Calculate the ITM strike price.

    For CALL (CE): ITM = strike BELOW spot (you profit if spot stays above)
        ATM = round(spot / interval) * interval
        1 ITM CE = ATM - 1*interval
        2 ITM CE = ATM - 2*interval

    For PUT (PE): ITM = strike ABOVE spot (you profit if spot stays below)
        1 ITM PE = ATM + 1*interval
        2 ITM PE = ATM + 2*interval

    Example -- Nifty spot = 24,520, interval = 50:
        ATM = 24,500
        1 ITM CE = 24,450  (delta ~0.55-0.65, reasonably priced)
        1 ITM PE = 24,550  (delta ~-0.55-0.65)
        2 ITM CE = 24,400  (delta ~0.65-0.75, more expensive, higher delta)
    """
    atm = round(spot / strike_interval) * strike_interval
    if option_type.upper() == "CE":
        return int(atm - itm_count * strike_interval)
    else:
        return int(atm + itm_count * strike_interval)


# ============================================================================
# Live contract resolver
# ============================================================================

def resolve_option_contract(
    groww:       GrowwAPI,
    underlying:  str,        # "NIFTY" or "SENSEX"
    expiry_date: str,        # "YYYY-MM-DD" -- from get_nearest_expiry()
    strike:      int,
    option_type: str,        # "CE" or "PE"
    exchange:    str = "NSE",
) -> dict:
    """
    Resolves the exact option contract from Groww's live option chain.

    Returns a dict with trading_symbol, lot_size, ltp, oi, iv, delta,
    strike, option_type, expiry_date, underlying, underlying_ltp, exchange.

    If the exact strike is not in the chain (can happen near market open
    when chain is incomplete), falls back to nearest available strike.
    """
    chain = groww.get_option_chain(
        exchange    = exchange,
        underlying  = underlying,
        expiry_date = expiry_date,
    )

    underlying_ltp = chain.get("underlying_ltp", 0)
    strikes        = chain.get("strikes", {})

    if not strikes:
        raise ValueError(
            f"Empty option chain for {underlying} expiry {expiry_date}. "
            f"Market may be pre-open or chain not yet loaded."
        )

    strike_key = str(strike)
    if strike_key not in strikes:
        # Nearest available strike fallback
        available  = sorted(int(k) for k in strikes.keys())
        nearest    = min(available, key=lambda s: abs(s - strike))
        print(f"  [options] Strike {strike} not in chain, using nearest {nearest}")
        strike_key = str(nearest)
        strike     = nearest

    strike_data  = strikes.get(strike_key, {})
    option_data  = strike_data.get(option_type.upper(), {})

    if not option_data:
        raise ValueError(
            f"No {option_type} data for {underlying} {strike} exp {expiry_date}"
        )

    trading_symbol = option_data.get("trading_symbol", "")
    lot_size       = _get_lot_size(groww, trading_symbol, exchange)

    return {
        "trading_symbol": trading_symbol,
        "lot_size":       lot_size,
        "ltp":            option_data.get("ltp", 0),
        "oi":             option_data.get("open_interest", 0),
        "iv":             option_data.get("greeks", {}).get("iv", 0),
        "delta":          option_data.get("greeks", {}).get("delta", 0),
        "strike":         strike,
        "option_type":    option_type.upper(),
        "expiry_date":    expiry_date,
        "underlying":     underlying,
        "underlying_ltp": underlying_ltp,
        "exchange":       exchange,
    }


def get_option_ltp(
    groww:          GrowwAPI,
    trading_symbol: str,
    exchange:       str = "NSE",
) -> float:
    """
    Fetch current LTP of an options contract via REST (SEGMENT_FNO).
    Response: {"NSE_NIFTY25JUN24450CE": 185.5}
    """
    key  = f"{exchange}_{trading_symbol}"
    resp = groww.get_ltp(
        segment                  = groww.SEGMENT_FNO,
        exchange_trading_symbols = key,
    )
    return float(resp.get(key, 0))


def _get_lot_size(groww: GrowwAPI, trading_symbol: str, exchange: str) -> int:
    """Fetch lot size from instruments for an FNO contract."""
    try:
        instr = groww.get_instrument_by_exchange_and_trading_symbol(
            exchange       = exchange,
            trading_symbol = trading_symbol,
        )
        return int(instr.get("lot_size", 1))
    except Exception:
        return 1
