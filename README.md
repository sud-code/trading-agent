# 🤖 Groww AI Trading Agent

An AI-powered intraday trading agent for Indian equities and options using
**Groww API + Claude (Anthropic) + OpenClaw (WhatsApp)** — runs 24/7 on your Mac.

---

## Architecture

```
WhatsApp (your number)
       │
       ▼
OpenClaw Gateway  ←── running on your Mac as a launchd daemon
       │
       ├── Cron every 5 min (9:15–3:25 IST, Mon–Fri)
       │       └── main.py --cycle
       │               ├── data/feed.py        ← Groww REST: OHLCV + quote + option chain
       │               ├── signals/technical.py ← RSI, MACD, BB, VWAP, ATR
       │               ├── agent/brain.py       ← Claude decides BUY/SELL/HOLD
       │               ├── risk/manager.py      ← approve / reject
       │               └── execution/orders.py  ← Groww order placement
       │
       ├── WhatsApp "analyse RELIANCE"  → scripts/analyse.py RELIANCE
       ├── WhatsApp "nifty options …"  → scripts/options_scan.py
       ├── WhatsApp "pause trading"    → touch /tmp/groww_trading_paused
       ├── WhatsApp "status"           → main.py --status
       └── WhatsApp "p&l"              → monitor/logger.py
```

---

## Project structure

```
groww-trading-agent/
├── config.py                        # all config: capital, watchlist, flags
├── main.py                          # entry point + scheduler
├── requirements.txt
├── .env.example                     # copy to .env and fill in credentials
├── .gitignore
│
├── data/
│   └── feed.py                      # Groww REST + WebSocket feed
│
├── signals/
│   └── technical.py                 # RSI, MACD, BB, VWAP, ATR, divergence
│
├── agent/
│   └── brain.py                     # Claude decision engine
│
├── risk/
│   └── manager.py                   # position sizing, daily loss limit
│
├── execution/
│   └── orders.py                    # Groww order placement + square-off
│
├── monitor/
│   └── logger.py                    # SQLite trade log + P&L summary
│
├── scripts/
│   ├── analyse.py                   # on-demand stock analysis (WhatsApp)
│   └── options_scan.py              # Nifty/BankNifty PCR + max pain
│
└── .openclaw/
    ├── openclaw.json                # OpenClaw gateway config + cron
    └── workspace/
        └── skills/
            └── trading/
                └── SKILL.md         # teaches OpenClaw how to handle WhatsApp commands
```

---

## Setup (step by step)

### Step 1 — Clone and install Python deps

```bash
git clone https://github.com/YOUR_USERNAME/groww-trading-agent
cd groww-trading-agent
pip install -r requirements.txt
```

### Step 2 — Groww TOTP credentials (no daily expiry)

1. Go to **https://groww.in/trade-api/api-keys**
2. Click the **dropdown arrow** next to "Generate API key"
3. Click **"Generate TOTP token"**
4. Copy the **TOTP token** and **TOTP secret**

> ⚠️ Do NOT use the regular API Key + Secret flow — it requires daily browser
> approval and will break overnight automation on your Mac.

### Step 3 — Set environment variables

```bash
cp .env.example .env
# Edit .env and fill in your values:
#   GROWW_TOTP_TOKEN=...
#   GROWW_TOTP_SECRET=...
#   ANTHROPIC_API_KEY=...
```

Add to `~/.zshrc` for persistence:
```bash
export GROWW_TOTP_TOKEN="your_token"
export GROWW_TOTP_SECRET="your_secret"
export ANTHROPIC_API_KEY="your_anthropic_key"
source ~/.zshrc
```

### Step 4 — Test in paper trade mode

```bash
python main.py --cycle    # run one cycle right now (paper trade)
python main.py --status   # check risk status and trade log
python main.py            # start the full scheduler loop
```

You should see output like:
```
🤖 Groww AI Trading Agent [📄 PAPER]
   Capital:   ₹50,000
   Watchlist: RELIANCE, HDFCBANK, INFY, TCS, ICICIBANK, WIPRO, SBIN

[09:20:00] ── cycle ──
  RELIANCE     HOLD | RSI=52 MACD=bullish VWAP=above Vol=0.9x | conf=48%
  HDFCBANK     BUY  | RSI=29 MACD=bullish VWAP=above Vol=2.3x | conf=82%
  [PAPER] BUY  HDFCBANK     x3 | SL=₹1,640 T=₹1,720 | 82% | RSI oversold + MACD bull cross + vol spike
```

### Step 5 — Install OpenClaw (for WhatsApp)

```bash
# Install OpenClaw
npm install -g openclaw@latest

# Copy config files
cp -r .openclaw/* ~/.openclaw/

# Edit ~/.openclaw/openclaw.json
# Replace +91XXXXXXXXXX with your actual WhatsApp number

# Run the onboarding wizard (links your WhatsApp)
openclaw onboard --install-daemon
```

OpenClaw will install itself as a **launchd daemon** — it starts automatically
on login and restarts if it crashes.

### Step 6 — Wire the cron to run main.py

The `.openclaw/openclaw.json` cron section already has this:
```json
{
  "schedule": "*/5 9-15 * * 1-5",
  "message": "system.run: python3 ~/groww-trading-agent/main.py --cycle"
}
```

This triggers every 5 minutes during NSE market hours Mon–Fri. OpenClaw's
`system.run` executes the Python script and Claude reads the output, then
messages you on WhatsApp if a trade fires.

### Step 7 — Go live (only after 2+ weeks paper trading)

Once you've seen consistent paper trade results with positive expectancy:

```python
# config.py
PAPER_TRADE = False   # ← flip this
```

---

## WhatsApp commands

Once OpenClaw is running, send these to your own WhatsApp number:

| Command | What happens |
|---|---|
| `status` | Open positions + risk status |
| `p&l` | Today's trades + total P&L |
| `pause trading` | Stops auto-trading immediately |
| `resume trading` | Resumes auto-trading |
| `run scan` | Triggers one market cycle right now |
| `analyse RELIANCE` | On-demand chart analysis |
| `nifty options 2025-06-26` | PCR, max pain, top OI strikes |
| `square off` | Closes all open positions |
| `show watchlist` | Lists current watchlist |
| `what mode` | Paper or live? |

---

## Groww API notes (key facts)

- **Authentication**: TOTP flow (`pyotp.TOTP(secret).now()`) — no expiry, fully automated
- **Historical candles**: `get_historical_candle_data()` — `interval_in_minutes` as int,
  `start_time`/`end_time` as `"YYYY-MM-DD HH:mm:ss"`. Response `candles` is a list of
  `[epoch_sec, open, high, low, close, volume]` arrays
- **LTP**: `get_ltp(segment, exchange_trading_symbols="NSE_RELIANCE")` → `{"NSE_RELIANCE": 2500.5}`
- **Quote**: `get_quote(exchange, segment, trading_symbol)` → full dict with OI, IV, circuits
- **Option chain**: `get_option_chain(exchange, underlying, expiry_date)` → all strikes with
  CE/PE greeks (delta, gamma, theta, vega, IV), LTP, OI
- **Feed**: `GrowwFeed` requires `exchange_token` (int), not trading_symbol
- **Rate limits**: Orders 10/s, 250/min | Live data 10/s, 300/min | Other 20/s, 500/min

---

## Risk management defaults

| Parameter | Default | Where to change |
|---|---|---|
| Capital | ₹50,000 | `config.py → CAPITAL` |
| Max risk per trade | 2% | `config.py → MAX_RISK_PCT` |
| Daily loss limit | 5% | `risk/manager.py` |
| Min confidence | 65% | `config.py → MIN_CONFIDENCE` |
| Max trades/day | 10 | `config.py → MAX_TRADES_PER_DAY` |
| Stop loss distance | 1.5 × ATR | `agent/brain.py` system prompt |
| Min reward:risk | 2:1 | `risk/manager.py` |

---

## Paper trading checklist before going live

- [ ] Run for at least 10 full trading days in paper mode
- [ ] Win rate ≥ 50% on at least 30 paper trades
- [ ] Average R:R achieved ≥ 1.8:1
- [ ] No single day hitting the 5% loss limit
- [ ] WhatsApp commands all working correctly
- [ ] Square-off at 3:15 PM confirmed working
- [ ] Comfortable reading and understanding every trade Claude takes
