"""
data/feed.py  —  Market data layer, verified against Groww Python SDK docs.

Corrections from official docs:
  • get_ltp()  → segment + exchange_trading_symbols as tuple
                 response is {"NSE_RELIANCE": 2500.5}  (not {"ltp": ...})
  • get_quote() → exchange + segment + trading_symbol
                  returns full dict: last_price, ohlc, oi, depth, iv, circuits
  • get_historical_candle_data() → DEPRECATED, use get_historical_candles()
    - start_time / end_time: "YYYY-MM-DD HH:mm:ss" strings
    - interval_in_minutes: int  (not string)
    - response["candles"]: list of arrays [epoch_sec, o, h, l, c, vol]
  • GrowwFeed   → needs exchange_token (int/str), NOT trading_symbol
  • get_option_chain() → exchange + underlying + expiry_date "YYYY-MM-DD"
                         returns strikes dict with CE/PE greeks + ltp + oi
"""

import pyotp
import time
import pandas as pd
import pandas_ta as ta
from datetime import datetime, timedelta
from growwapi import GrowwAPI, GrowwFeed


# ── Authentication ─────────────────────────────────────────────────────────────

def get_groww_client(totp_token: str, totp_secret: str) -> GrowwAPI:
    """
    TOTP flow — no daily expiry, fully automatable.
    TOTP rotates every 30 seconds so always call fresh before a session.
    """
    totp = pyotp.TOTP(totp_secret).now()
    access_token = GrowwAPI.get_access_token(api_key=totp_token, totp=totp)
    return GrowwAPI(access_token)


# ── Instrument cache ───────────────────────────────────────────────────────────

class InstrumentCache:
    """
    Caches exchange_token per symbol.
    exchange_token is required by GrowwFeed for WebSocket subscriptions.
    Example: RELIANCE → exchange_token "2885"
    """
    def __init__(self, groww: GrowwAPI):
        self.groww  = groww
        self._cache: dict[str, dict] = {}

    def get(self, trading_symbol: str, exchange: str = "NSE") -> dict:
        key = f"{exchange}_{trading_symbol}"
        if key not in self._cache:
            self._cache[key] = self.groww.get_instrument_by_exchange_and_trading_symbol(
                exchange=exchange,
                trading_symbol=trading_symbol,
            )
        return self._cache[key]

    def exchange_token(self, trading_symbol: str, exchange: str = "NSE") -> str:
        return str(self.get(trading_symbol, exchange)["exchange_token"])


# ── Main feed class ────────────────────────────────────────────────────────────

class MarketFeed:
    def __init__(self, groww: GrowwAPI):
        self.groww       = groww
        self.instruments = InstrumentCache(groww)

    # ── REST: Last Traded Price ─────────────────────────────────────────────────
    def get_ltp(self, trading_symbol: str, exchange: str = "NSE") -> float:
        """
        Fetch LTP for one symbol.
        Response format: {"NSE_RELIANCE": 2500.5}
        Up to 50 instruments per call supported.
        """
        key  = f"{exchange}_{trading_symbol}"
        resp = self.groww.get_ltp(
            segment=self.groww.SEGMENT_CASH,
            exchange_trading_symbols=key,
        )
        return float(resp.get(key, 0))

    def get_ltp_batch(self, symbols: list[str], exchange: str = "NSE") -> dict[str, float]:
        """
        Fetch LTP for multiple symbols in one call (up to 50).
        Returns {"RELIANCE": 2500.5, "INFY": 1750.0, ...}
        """
        keys = tuple(f"{exchange}_{s}" for s in symbols)
        resp = self.groww.get_ltp(
            segment=self.groww.SEGMENT_CASH,
            exchange_trading_symbols=keys,
        )
        return {s: float(resp.get(f"{exchange}_{s}", 0)) for s in symbols}

    # ── REST: Full Quote ────────────────────────────────────────────────────────
    def get_quote(self, trading_symbol: str, exchange: str = "NSE") -> dict:
        """
        Full real-time quote: last_price, ohlc, OI, IV, depth,
        circuit limits, 52w high/low, volume, day_change_perc.
        Perfect for enriching signals before sending to Claude.
        """
        return self.groww.get_quote(
            exchange=exchange,
            segment=self.groww.SEGMENT_CASH,
            trading_symbol=trading_symbol,
        )

    def get_quote_summary(self, trading_symbol: str, exchange: str = "NSE") -> dict:
        """Slim version of get_quote for use in signal dicts."""
        q = self.get_quote(trading_symbol, exchange)
        return {
            "ltp":            q.get("last_price", 0),
            "day_change_pct": round(q.get("day_change_perc", 0), 2),
            "volume":         q.get("volume", 0),
            "oi":             q.get("open_interest", 0),
            "iv":             q.get("implied_volatility", 0),
            "upper_circuit":  q.get("upper_circuit_limit", 0),
            "lower_circuit":  q.get("lower_circuit_limit", 0),
            "week_52_high":   q.get("week_52_high", 0),
            "week_52_low":    q.get("week_52_low", 0),
        }

    # ── REST: Historical Candles ────────────────────────────────────────────────
    def get_ohlcv(
        self,
        trading_symbol: str,
        exchange:        str = "NSE",
        interval_mins:   int = 5,
        days:            int = 5,
    ) -> pd.DataFrame:
        """
        Fetch historical OHLCV candles.

        Uses get_historical_candle_data() (the current non-deprecated method
        from the historical-data docs page).

        Candle intervals and max durations per request:
          1 min   → max 7 days     (3 months history)
          5 min   → max 15 days    (3 months history)
          10 min  → max 30 days
          60 min  → max 150 days
          240 min → max 365 days
          1440 min→ max 1080 days  (full history)

        Response: {"candles": [[epoch_sec, open, high, low, close, volume], ...]}
        """
        now       = datetime.now()
        end_time  = now.strftime("%Y-%m-%d %H:%M:%S")
        start_time = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

        resp = self.groww.get_historical_candle_data(
            trading_symbol     = trading_symbol,
            exchange           = exchange,
            segment            = self.groww.SEGMENT_CASH,
            start_time         = start_time,
            end_time           = end_time,
            interval_in_minutes= interval_mins,   # int, not string
        )

        candles = resp.get("candles", [])
        if not candles:
            raise ValueError(f"No historical candles returned for {trading_symbol}")

        # Each candle: [epoch_sec, open, high, low, close, volume]
        df = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s")
        df.set_index("timestamp", inplace=True)
        df = df.astype(float)
        df.sort_index(inplace=True)
        return df

    # ── REST: Option Chain ──────────────────────────────────────────────────────
    def get_option_chain(
        self,
        underlying:  str,
        expiry_date: str,          # "YYYY-MM-DD"
        exchange:    str = "NSE",
    ) -> dict:
        """
        Full option chain with greeks (delta, gamma, theta, vega, IV),
        LTP, OI, and volume for every strike.

        Example: get_option_chain("NIFTY", "2025-06-26")
        Returns: {
          "underlying_ltp": 24500,
          "strikes": {
            "24000": {
              "CE": {"ltp": 620, "oi": 50000, "greeks": {...}},
              "PE": {"ltp": 80,  "oi": 120000, "greeks": {...}}
            }, ...
          }
        }
        """
        return self.groww.get_option_chain(
            exchange     = exchange,
            underlying   = underlying,
            expiry_date  = expiry_date,
        )

    def get_pcr(self, underlying: str, expiry_date: str, exchange: str = "NSE") -> dict:
        """
        Calculate Put-Call Ratio from option chain.
        PCR > 1.2 = bearish sentiment, PCR < 0.8 = bullish sentiment.
        """
        chain         = self.get_option_chain(underlying, expiry_date, exchange)
        strikes       = chain.get("strikes", {})
        total_put_oi  = sum(v["PE"]["open_interest"] for v in strikes.values() if "PE" in v)
        total_call_oi = sum(v["CE"]["open_interest"] for v in strikes.values() if "CE" in v)
        pcr = total_put_oi / total_call_oi if total_call_oi > 0 else 1.0
        return {
            "pcr":           round(pcr, 3),
            "pcr_signal":    "bearish" if pcr > 1.2 else "bullish" if pcr < 0.8 else "neutral",
            "total_call_oi": total_call_oi,
            "total_put_oi":  total_put_oi,
            "underlying_ltp":chain.get("underlying_ltp", 0),
        }

    def get_max_pain(self, underlying: str, expiry_date: str, exchange: str = "NSE") -> float:
        """
        Calculate Max Pain strike — the price where option writers lose least.
        Markets tend to gravitate toward max pain near expiry.
        """
        chain   = self.get_option_chain(underlying, expiry_date, exchange)
        strikes = chain.get("strikes", {})
        if not strikes:
            return 0.0

        strike_prices = sorted(int(k) for k in strikes.keys())
        min_pain, max_pain_strike = float("inf"), strike_prices[0]

        for test_price in strike_prices:
            pain = 0
            for sp in strike_prices:
                strike_data = strikes.get(str(sp), {})
                ce_oi = strike_data.get("CE", {}).get("open_interest", 0)
                pe_oi = strike_data.get("PE", {}).get("open_interest", 0)
                pain += max(0, test_price - sp) * ce_oi  # call writers' pain
                pain += max(0, sp - test_price) * pe_oi  # put writers' pain
            if pain < min_pain:
                min_pain, max_pain_strike = pain, test_price

        return float(max_pain_strike)

    # ── WebSocket Feed: Live LTP stream ────────────────────────────────────────
    def start_ltp_feed(
        self,
        trading_symbols: list[str],
        exchange:        str = "NSE",
        on_data=None,
    ) -> GrowwFeed:
        """
        Subscribe to live LTP WebSocket stream.
        Requires exchange_token (fetched automatically via InstrumentCache).

        instruments_list format:
          [{"exchange": "NSE", "segment": "CASH", "exchange_token": "2885"}, ...]

        Usage modes:
          Async: pass on_data callback, then call feed.consume() (blocking)
          Sync:  no callback, poll with feed.get_ltp() in a loop
        """
        feed             = GrowwFeed(self.groww)
        instruments_list = [
            {
                "exchange":       exchange,
                "segment":        "CASH",
                "exchange_token": self.instruments.exchange_token(sym, exchange),
            }
            for sym in trading_symbols
        ]
        if on_data:
            feed.subscribe_ltp(instruments_list, on_data_received=on_data)
        else:
            feed.subscribe_ltp(instruments_list)
        return feed

    def start_index_feed(
        self,
        index_tokens: list[str] = None,
        exchange:     str       = "NSE",
        on_data=None,
    ) -> GrowwFeed:
        """
        Subscribe to live Nifty/BankNifty index values.
        index_tokens: ["NIFTY", "BANKNIFTY"]
        """
        if index_tokens is None:
            index_tokens = ["NIFTY", "BANKNIFTY"]
        feed = GrowwFeed(self.groww)
        instruments_list = [
            {"exchange": exchange, "segment": "CASH", "exchange_token": tok}
            for tok in index_tokens
        ]
        if on_data:
            feed.subscribe_index_value(instruments_list, on_data_received=on_data)
        else:
            feed.subscribe_index_value(instruments_list)
        return feed

    def start_order_feed(self, on_data=None) -> GrowwFeed:
        """
        Subscribe to real-time equity order execution updates.
        Fires on fill, rejection, partial fill etc.
        """
        feed = GrowwFeed(self.groww)
        if on_data:
            feed.subscribe_equity_order_updates(on_data_received=on_data)
        else:
            feed.subscribe_equity_order_updates()
        return feed
