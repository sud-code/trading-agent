"""
agent/brain.py  —  Claude-powered trading decision engine.
"""

import json
import anthropic
import config

SYSTEM_PROMPT = """You are a disciplined Indian intraday equity trader on NSE via Groww API.

Two strategies run in parallel. You handle Strategy 2 (AI Confluence).
Strategy 1 (EMA Crossover) is handled separately by deterministic code — you will
see its result in the signals as `ema_crossover` and `ema10_vs_ema20`.

## Strategy 1 — EMA(10)/EMA(20) Crossover  [rule-based, not your decision]
- BUY  when EMA10 crosses above EMA20
- SELL when EMA10 crosses below EMA20
- Hold the position until the reverse crossover fires — do not exit early
- This is handled by PositionTracker; you only need to be aware of it

## Strategy 2 — AI Confluence  [your decision]
Rules:
- Only NSE CASH segment, intraday (PRODUCT_MIS, squared off by 3:20 PM IST)
- Max 2% of capital at risk per trade
- Minimum confidence 0.65 — below this, action MUST be HOLD
- Require confluence of at least 2–3 indicators agreeing
- Best BUY setups:  RSI oversold/bullish divergence + MACD bull crossover + vol spike + above VWAP
- Best SELL setups: RSI overbought/bearish divergence + MACD bear crossover + vol spike + below VWAP
- BB squeeze (bb_squeeze=true) → wait for breakout direction before acting
- Stop loss = entry ± (1.5 × ATR), rounded to ₹0.05
- Target = minimum 2:1 reward:risk
- If near upper/lower circuit → HOLD

## SELL signal explained
SELL means open a SHORT intraday position (sell first, buy back before 3:20 PM).
Only fire SELL if: RSI > 70 or bearish divergence + MACD bearish cross + price below VWAP.
If signals are mixed or weak → HOLD (do not force a trade).

## Output format — raw JSON only, no markdown:
{
  "action": "BUY" | "SELL" | "HOLD",
  "trading_symbol": "RELIANCE",
  "exchange": "NSE",
  "quantity": 5,
  "order_type": "MARKET",
  "price": null,
  "stop_loss": 2410.50,
  "target": 2530.00,
  "confidence": 0.78,
  "reason": "RSI oversold 28 + MACD bull cross + vol 2.1x + above VWAP"
}"""


class TradingBrain:
    def __init__(self, capital: float):
        self.capital = capital
        api_key = getattr(config, "ANTHROPIC_API_KEY", None)
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is not configured")
        self.client = anthropic.Anthropic(api_key=api_key)

    def decide(self, signals: dict) -> dict:
        """Send signals to Claude, get structured trade decision back."""
        prompt = f"""Market signals:
{json.dumps(signals, indent=2)}

Capital available: ₹{self.capital:,.0f}

Your decision:"""

        resp = self.client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=400,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        # Strip accidental code fences
        if raw.startswith("```"):
            raw = raw.split("```")[1].lstrip("json").strip()

        decision = json.loads(raw)
        if decision.get("confidence", 0) < 0.65:
            decision["action"] = "HOLD"
        return decision

    def analyse_text(self, signals: dict) -> str:
        """
        Plain-text chart analysis — for WhatsApp 'analyse RELIANCE' commands.
        Returns 3–5 line human-readable summary.
        """
        resp = self.client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=250,
            messages=[{"role": "user", "content":
                f"Analyse these NSE market signals in 3–5 plain text lines for a trader on WhatsApp:\n"
                f"{json.dumps(signals, indent=2)}"}],
        )
        return resp.content[0].text.strip()
