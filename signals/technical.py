"""
signals/technical.py  —  Technical + options signal computation.

Strategies:
  1. EMA Crossover (rule-based, deterministic)
       BUY  when EMA(10) crosses above EMA(20)  — ema10 was below, now above
       SELL when EMA(10) crosses below EMA(20)  — ema10 was above, now below
       Hold position until the reverse crossover fires.

  2. AI Confluence (Claude-evaluated)
       RSI divergence + MACD crossover + volume spike + VWAP position
       Requires MIN_CONFIDENCE ≥ 0.65 to act.
"""
import pandas as pd
import pandas_ta as ta


class TechnicalSignals:
    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        """Add all indicator columns to an OHLCV DataFrame."""
        # Momentum
        df["rsi"]       = ta.rsi(df["close"], length=14)

        # Trend — MACD
        macd            = ta.macd(df["close"], fast=12, slow=26, signal=9)
        df["macd"]      = macd["MACD_12_26_9"]
        df["macd_sig"]  = macd["MACDs_12_26_9"]
        df["macd_hist"] = macd["MACDh_12_26_9"]

        # Trend — EMAs (10 and 20 are the crossover pair; 50 for macro trend)
        df["ema10"]     = ta.ema(df["close"], length=10)
        df["ema20"]     = ta.ema(df["close"], length=20)
        df["ema50"]     = ta.ema(df["close"], length=50)

        # Volatility — Bollinger Bands
        # bb              = ta.bbands(df["close"], length=20, std=2)
        # df["bb_upper"]  = bb["BBU_20_2.0"]
        # df["bb_mid"]    = bb["BBM_20_2.0"]
        # df["bb_lower"]  = bb["BBL_20_2.0"]
        # df["bb_width"]  = (df["bb_upper"] - df["bb_lower"]) / df["bb_mid"]

        # Volume-weighted avg price
        df["vwap"]      = ta.vwap(df["high"], df["low"], df["close"], df["volume"])

        # ATR for stop-loss sizing  (SL = entry ± 1.5 × ATR)
        df["atr"]       = ta.atr(df["high"], df["low"], df["close"], length=14)

        return df

    # ── EMA Crossover Strategy (deterministic) ─────────────────────────────────

    def ema_crossover_signal(self, df: pd.DataFrame) -> str:
        """
        Pure rule-based EMA(10) / EMA(20) crossover.

        Returns:
          "BUY"  — EMA10 just crossed ABOVE EMA20 this candle
                   (prev: ema10 < ema20, current: ema10 > ema20)
          "SELL" — EMA10 just crossed BELOW EMA20 this candle
                   (prev: ema10 > ema20, current: ema10 < ema20)
          "HOLD" — No crossover on this candle

        This signal is the ENTRY trigger.
        Once in a position, use ema_exit_signal() to know when to EXIT.
        """
        if len(df) < 3:
            return "HOLD"

        curr = df.iloc[-1]
        prev = df.iloc[-2]

        ema10_now  = curr["ema10"]
        ema20_now  = curr["ema20"]
        ema10_prev = prev["ema10"]
        ema20_prev = prev["ema20"]

        # Golden cross: EMA10 crosses above EMA20
        if ema10_prev <= ema20_prev and ema10_now > ema20_now:
            return "BUY"

        # Death cross: EMA10 crosses below EMA20
        if ema10_prev >= ema20_prev and ema10_now < ema20_now:
            return "SELL"

        return "HOLD"
    
    def ema_position_state(self, df: pd.DataFrame) -> str:
        """
        Current EMA alignment — used to decide whether to EXIT an open position.

        Returns:
          "above"  — EMA10 is currently above EMA20 (bullish alignment)
                     → hold a LONG position, exit a SHORT position
          "below"  — EMA10 is currently below EMA20 (bearish alignment)
                     → hold a SHORT position, exit a LONG position
        """
        curr = df.iloc[-1]
        return "above" if curr["ema10"] > curr["ema20"] else "below"

    def ema_values(self, df: pd.DataFrame) -> dict:
        """Return current EMA10/20 values and gap for display."""
        curr = df.iloc[-1]
        gap  = curr["ema10"] - curr["ema20"]
        return {
            "ema10":          round(float(curr["ema10"]), 2),
            "ema20":          round(float(curr["ema20"]), 2),
            "ema10_vs_ema20": "above" if gap > 0 else "below",
            "ema_gap":        round(abs(float(gap)), 2),
        }
        
    
    def summarize(self, df: pd.DataFrame, symbol: str,
                  quote: dict = None, pcr: dict = None) -> dict:
        """
        Distil the last candle + context into a flat signal dict.
        Optionally enriched with:
          quote  → from MarketFeed.get_quote_summary()
          pcr    → from MarketFeed.get_pcr()  (for index options)
        """
        r       = df.iloc[-1]
        prev    = df.iloc[-2]
        avg_vol = df["volume"].rolling(20).mean().iloc[-1]

        # RSI divergence (last 10 candles)
        price_new_high  = r["close"] > df["close"].iloc[-10:-1].max()
        price_new_low   = r["close"] < df["close"].iloc[-10:-1].min()
        rsi_new_high    = r["rsi"]   > df["rsi"].iloc[-10:-1].max()
        rsi_new_low     = r["rsi"]   < df["rsi"].iloc[-10:-1].min()
        bearish_div     = price_new_high and not rsi_new_high
        bullish_div     = price_new_low  and not rsi_new_low

        # MACD crossover on this candle
        macd_bull = prev["macd"] < prev["macd_sig"] and r["macd"] > r["macd_sig"]
        macd_bear = prev["macd"] > prev["macd_sig"] and r["macd"] < r["macd_sig"]

        # EMA crossover this candle
        ema_cross = self.ema_crossover_signal(df)
        ema_state = self.ema_position_state(df)
        
        sig = {
            "symbol":          symbol,
            "close":           round(float(r["close"]), 2),
            "atr":             round(float(r["atr"]), 2),

            "rsi":             round(float(r["rsi"]), 2),
            "rsi_zone":        "oversold" if r["rsi"] < 30
                               else "overbought" if r["rsi"] > 70 else "neutral",
            "rsi_divergence":  "bullish" if bullish_div
                               else "bearish" if bearish_div else "none",

            "macd_crossover":  "bullish" if macd_bull
                               else "bearish" if macd_bear else "none",
            "macd_trend":      "bullish" if r["macd"] > r["macd_sig"] else "bearish",

            # EMA 10/20 crossover (new strategy)
            "ema10":            round(float(r["ema10"]), 2),
            "ema20":            round(float(r["ema20"]), 2),
            "ema_crossover":    ema_cross,     # "BUY" | "SELL" | "HOLD"
            "ema10_vs_ema20":   ema_state,     # "above" | "below"

            # EMA macro trend
            "ema_macro_trend":  "uptrend" if r["ema20"] > r["ema50"] else "downtrend",
            
            # "bb_position":     "above_upper" if r["close"] > r["bb_upper"]
            #                    else "below_lower" if r["close"] < r["bb_lower"] else "inside",
            # "bb_squeeze":      bool(r["bb_width"] < 0.015),

            # "price_vs_ema9":   "above" if r["close"] > r["ema9"] else "below",
            "price_vs_vwap":   "above" if r["close"] > r["vwap"] else "below",

            "volume_spike":    bool(r["volume"] > avg_vol * 1.5),
            "volume_ratio":    round(float(r["volume"] / avg_vol), 2) if avg_vol > 0 else 1.0,
        }

        # Enrich with live quote fields if provided
        if quote:
            sig.update({
                "day_change_pct": quote.get("day_change_pct", 0),
                "oi":             quote.get("oi", 0),
                "iv":             quote.get("iv", 0),
                "upper_circuit":  quote.get("upper_circuit", 0),
                "lower_circuit":  quote.get("lower_circuit", 0),
            })

        # Enrich with PCR for index options
        if pcr:
            sig.update({
                "pcr":        pcr.get("pcr", 1.0),
                "pcr_signal": pcr.get("pcr_signal", "neutral"),
            })

        return sig
