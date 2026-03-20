"""
main.py  --  Groww AI Trading Agent.

Three modes toggled via config.py:
  TRADE_STOCKS         -- equity cash intraday (EMA crossover + AI)
  TRADE_NIFTY_OPTIONS  -- buy Nifty CE/PE based on EMA crossover on Nifty index
  TRADE_SENSEX_OPTIONS -- buy Sensex CE/PE based on EMA crossover on Sensex index

Options contracts auto-resolve each cycle:
  - Nearest weekly expiry computed programmatically (no code changes needed)
  - ITM strike selected from live option chain
  - Rollover handled automatically when old contract expires

Usage:
  python main.py            # start scheduler loop
  python main.py --cycle    # run one cycle and exit (OpenClaw cron)
  python main.py --status   # print positions + risk + P&L
"""

import sys, os, json, schedule, time
from datetime import datetime
from dotenv import load_dotenv
load_dotenv()

import config
from data.feed import get_groww_client, MarketFeed
from data.options_helper import (
    get_nearest_expiry, get_itm_strike,
    resolve_option_contract, get_option_ltp,
    force_refresh_expiry_cache,
)
from signals.technical import TechnicalSignals
from signals.position_tracker import PositionTracker
from agent.brain import TradingBrain
from risk.manager import RiskManager
from execution.orders import OrderManager
from monitor.logger import TradeLogger

# -- Shared singletons -------------------------------------------------------
sig_engine = TechnicalSignals()
tracker    = PositionTracker()
brain      = TradingBrain(capital=config.CAPITAL)
risk       = RiskManager(
    capital            = config.CAPITAL,
    max_risk_pct       = config.MAX_RISK_PCT,
    max_daily_loss_pct = 0.05,
    min_confidence     = config.MIN_CONFIDENCE,
    max_trades         = config.MAX_TRADES_PER_DAY,
    pause_flag         = config.PAUSE_FLAG,
)
logger = TradeLogger()


def _init_groww():
    return get_groww_client(config.GROWW_TOTP_TOKEN, config.GROWW_TOTP_SECRET)


def _qty_from_capital(capital, price, atr):
    if atr <= 0 or price <= 0:
        return 1
    qty = int((capital * config.MAX_RISK_PCT) / (1.5 * atr))
    return max(1, min(qty, int(capital / price)))


# ===========================================================================
# STOCK CYCLE
# ===========================================================================

def _run_stock_cycle(feed: MarketFeed, orders: OrderManager):
    for symbol in config.WATCHLIST:
        try:
            df = feed.get_ohlcv(symbol, exchange="NSE", interval_mins=5, days=5)
            if len(df) < 50:
                print(f"  ⚠️  {symbol}: only {len(df)} candles")
                continue

            df      = sig_engine.compute(df)
            quote   = feed.get_quote_summary(symbol)
            summary = sig_engine.summarize(df, symbol, quote=quote)
            close   = summary["close"]
            atr     = summary["atr"]
            qty     = _qty_from_capital(config.CAPITAL, close, atr)

            # -- Strategy 1: EMA crossover --
            ema_dec = tracker.evaluate(
                symbol        = symbol,
                ema_crossover = summary["ema_crossover"],
                ema_state     = summary["ema10_vs_ema20"],
                close         = close,
                quantity      = qty,
            )
            ema_action = ema_dec["action"]
            sl  = round(close - 1.5*atr, 2) if ema_action == "BUY"  else \
                  round(close + 1.5*atr, 2) if ema_action == "SELL" else 0
            tgt = round(close + 3.0*atr, 2) if ema_action == "BUY"  else \
                  round(close - 3.0*atr, 2) if ema_action == "SELL" else 0

            ema_e = "🟢" if ema_action in ("BUY","EXIT_SHORT") else \
                    "🔴" if ema_action in ("SELL","EXIT_LONG")  else "🟡"
            print(f"  {symbol:12s} [EMA] {ema_e} {ema_action:10s} "
                  f"EMA10={summary['ema10']} {'>' if summary['ema10_vs_ema20']=='above' else '<'} "
                  f"EMA20={summary['ema20']}")

            if ema_action in ("BUY","SELL","EXIT_LONG","EXIT_SHORT"):
                order_action = "SELL" if ema_action in ("SELL","EXIT_LONG") else "BUY"
                ema_order = {
                    "action": order_action, "trading_symbol": symbol,
                    "exchange": "NSE", "quantity": qty, "order_type": "MARKET",
                    "price": None, "stop_loss": sl, "target": tgt,
                    "confidence": 1.0, "reason": ema_dec["reason"],
                }
                ok, reason = risk.approve(ema_order)
                if ok:
                    result = orders.place(ema_order)
                    e = "📄" if result["status"] == "paper" else "🟢"
                    print(f"  {e} [EMA] {order_action} {symbol} x{qty}")
                    if ema_action in ("EXIT_LONG","EXIT_SHORT"):
                        risk.record_trade(pnl=ema_dec.get("pnl", 0))
                else:
                    print(f"  [RISK BLOCK EMA] {reason}")

            # -- Strategy 2: AI confluence (only when no EMA position) --
            if not tracker.is_flat(symbol):
                continue

            ai_dec    = brain.decide(summary)
            ai_action = ai_dec.get("action", "HOLD")
            conf      = ai_dec.get("confidence", 0)

            ai_e = "🟢" if ai_action=="BUY" else "🔴" if ai_action=="SELL" else "⚪"
            print(f"  {symbol:12s} [AI]  {ai_e} {ai_action:4s} | "
                  f"RSI={summary['rsi']:.0f} MACD={summary['macd_trend']} "
                  f"Vol={summary['volume_ratio']}x conf={conf:.0%}")

            if ai_action != "HOLD":
                ok, reason = risk.approve(ai_dec)
                if ok:
                    result = orders.place(ai_dec)
                    risk.record_trade()
                else:
                    print(f"  [RISK BLOCK AI] {reason}")

        except Exception as e:
            print(f"  ⚠️  {symbol}: {e}")


# ===========================================================================
# OPTIONS CYCLE  (Nifty and/or Sensex)
# ===========================================================================

def _run_options_cycle(
    underlying: str,
    feed:       MarketFeed,
    groww,
    orders:     OrderManager,
):
    """
    Full options trading cycle for one underlying (NIFTY or SENSEX).

    Steps:
      1. Get index OHLCV -> compute EMA crossover signal
      2. Resolve nearest expiry + ITM strike from live option chain
      3. Ask PositionTracker what to do (enter/hold/exit/rollover)
      4. If exit -> sell option via Groww FNO
      5. If enter -> buy option via Groww FNO
    """
    spec     = config.INDEX_SPECS.get(underlying.upper(), {})
    exchange = spec.get("exchange", "NSE")

    try:
        # 1. Index OHLCV for EMA signal
        df = feed.get_ohlcv(underlying, exchange=exchange, interval_mins=5, days=5)
        if len(df) < 50:
            print(f"  ⚠️  {underlying}: insufficient data")
            return

        df      = sig_engine.compute(df)
        close   = float(df.iloc[-1]["close"])
        ema_cross = sig_engine.ema_crossover_signal(df)
        ema_state = sig_engine.ema_position_state(df)
        ema10     = float(df.iloc[-1]["ema10"])
        ema20     = float(df.iloc[-1]["ema20"])

        print(f"\n  [{underlying}] EMA10={ema10:.0f} {'>' if ema_state=='above' else '<'} "
              f"EMA20={ema20:.0f} | Cross={ema_cross} | Spot={close:.0f}")

        # 2. Resolve nearest expiry + ITM strike
        expiry          = get_nearest_expiry(groww, underlying, exchange)
        signal_type     = "CE" if (ema_cross == "BUY" or ema_state == "above") else "PE"
        itm_strike      = get_itm_strike(
            spot            = close,
            option_type     = signal_type,
            strike_interval = spec.get("strike_interval", 50),
            itm_count       = config.ITM_STRIKES,
        )

        # Resolve the live contract from option chain
        try:
            new_contract = resolve_option_contract(
                groww       = groww,
                underlying  = underlying,
                expiry_date = expiry,
                strike      = itm_strike,
                option_type = signal_type,
                exchange    = exchange,
            )
            new_contract["lots"] = config.OPTIONS_MAX_LOTS
            print(f"  [{underlying}] Contract: {new_contract['trading_symbol']} "
                  f"@ Rs{new_contract['ltp']:.2f} | Expiry {expiry} | "
                  f"IV {new_contract.get('iv',0):.1f}%")
        except Exception as e:
            print(f"  [{underlying}] Contract resolve failed: {e}")
            return

        # 3. Fetch current option LTP if we have a position
        current_ltp = 0.0
        if tracker.has_option_position(underlying):
            stored = tracker.get_option_position(underlying)
            try:
                current_ltp = get_option_ltp(
                    groww          = groww,
                    trading_symbol = stored.get("trading_symbol", ""),
                    exchange       = exchange,
                )
            except Exception:
                current_ltp = stored.get("entry_premium", 0)

        # 4. Evaluate what tracker says to do
        opt_dec = tracker.evaluate_option(
            underlying       = underlying,
            ema_crossover    = ema_cross,
            ema_state        = ema_state,
            current_ltp      = current_ltp,
            new_contract     = new_contract,
            sl_pct           = config.OPTION_SL_PCT,
            target_pct       = config.OPTION_TARGET_PCT,
            expiry_exit_mins = config.EXPIRY_EXIT_MINUTES_BEFORE_CLOSE,
        )

        action   = opt_dec["action"]
        contract = opt_dec.get("contract")

        # 5. Act on the decision
        if action == "HOLD":
            print(f"  [{underlying}] HOLD | {opt_dec['reason']}")
            return

        if action == "ENTER":
            print(f"  [{underlying}] ENTER {new_contract['option_type']} "
                  f"{new_contract['trading_symbol']}")
            orders.place_option(
                trading_symbol   = new_contract["trading_symbol"],
                lots             = config.OPTIONS_MAX_LOTS,
                lot_size         = new_contract["lot_size"],
                transaction_type = "BUY",
                exchange         = exchange,
                reason           = opt_dec["reason"],
            )

        elif action in ("EXIT_FLIP","EXIT_SL","EXIT_TARGET","EXIT_EXPIRY") and contract:
            print(f"  [{underlying}] {action} {contract['trading_symbol']} | "
                  f"{opt_dec['reason']}")
            orders.place_option(
                trading_symbol   = contract["trading_symbol"],
                lots             = contract.get("lots", config.OPTIONS_MAX_LOTS),
                lot_size         = new_contract["lot_size"],
                transaction_type = "SELL",
                exchange         = exchange,
                reason           = opt_dec["reason"],
            )
            risk.record_trade(pnl=opt_dec.get("pnl", 0))

        elif action == "ROLLOVER":
            # Old contract sold (or expired), new entered automatically by tracker
            old_sym = opt_dec.get("old_symbol", "")
            print(f"  [{underlying}] ROLLOVER {old_sym} -> {new_contract['trading_symbol']}")
            # Sell the old (if still exists)
            if old_sym:
                try:
                    orders.place_option(
                        trading_symbol   = old_sym,
                        lots             = config.OPTIONS_MAX_LOTS,
                        lot_size         = new_contract["lot_size"],
                        transaction_type = "SELL",
                        exchange         = exchange,
                        reason           = "Rollover — old contract expired",
                    )
                except Exception as ex:
                    print(f"  [{underlying}] Old contract sell failed: {ex}")
            # Buy the new
            orders.place_option(
                trading_symbol   = new_contract["trading_symbol"],
                lots             = config.OPTIONS_MAX_LOTS,
                lot_size         = new_contract["lot_size"],
                transaction_type = "BUY",
                exchange         = exchange,
                reason           = f"Rollover into {expiry}",
            )

    except Exception as e:
        print(f"  ⚠️  [{underlying}] options cycle error: {e}")


# ===========================================================================
# MAIN CYCLE
# ===========================================================================

def run_cycle():
    now = datetime.now()
    print(f"\n[{now.strftime('%H:%M:%S')}] ====== cycle ======")

    if os.path.exists(config.PAUSE_FLAG):
        print("  ⏸ Trading paused")
        return

    try:
        groww  = _init_groww()
        feed   = MarketFeed(groww)
        orders = OrderManager(groww, logger=logger, paper_trade=config.PAPER_TRADE)
    except Exception as e:
        print(f"❌ Auth failed: {e}")
        return

    # -- Stocks --
    if config.TRADE_STOCKS:
        print(f"\n  --- STOCKS ---")
        _run_stock_cycle(feed, orders)

    # -- Nifty options --
    if config.TRADE_NIFTY_OPTIONS:
        print(f"\n  --- NIFTY OPTIONS ---")
        _run_options_cycle("NIFTY", feed, groww, orders)

    # -- Sensex options --
    if config.TRADE_SENSEX_OPTIONS:
        print(f"\n  --- SENSEX OPTIONS ---")
        _run_options_cycle("SENSEX", feed, groww, orders)

    print(f"[{datetime.now().strftime('%H:%M:%S')}] ====== done ======")


def print_status():
    print("-- Positions --")
    print(tracker.positions_summary())
    print("\n-- Risk --")
    print(json.dumps(risk.status(), indent=2))
    print("\n-- Today --")
    print(logger.today_summary())
    print("\n-- Mode --")
    modes = []
    if config.TRADE_STOCKS:         modes.append("Stocks")
    if config.TRADE_NIFTY_OPTIONS:  modes.append("Nifty Options")
    if config.TRADE_SENSEX_OPTIONS: modes.append("Sensex Options")
    print(f"Active: {', '.join(modes) or 'None'}")
    print(f"Paper trade: {config.PAPER_TRADE}")
    print(f"ITM strikes: {config.ITM_STRIKES}")


def _eod_reset():
    try:
        groww  = _init_groww()
        orders = OrderManager(groww, logger=logger, paper_trade=config.PAPER_TRADE)
        orders.square_off_all()
    except Exception as e:
        print(f"[EOD] Square-off error: {e}")
    tracker.reset_all()
    print("[EOD] All positions closed and tracker reset")


def _market_open_reset():
    """Called at 9:15 AM -- reset daily counters and refresh expiry cache."""
    risk.reset_daily()
    try:
        groww = _init_groww()
        force_refresh_expiry_cache(groww)
        print("[Market open] Expiry cache refreshed")
    except Exception as e:
        print(f"[Market open] Expiry cache refresh failed: {e}")


def start_scheduler():
    schedule.every(5).minutes.do(run_cycle)
    schedule.every().day.at("09:15").do(_market_open_reset)
    schedule.every().day.at("15:15").do(_eod_reset)

    modes = []
    if config.TRADE_STOCKS:         modes.append("Stocks")
    if config.TRADE_NIFTY_OPTIONS:  modes.append("Nifty Options")
    if config.TRADE_SENSEX_OPTIONS: modes.append("Sensex Options")

    mode = "📄 PAPER" if config.PAPER_TRADE else "🔴 LIVE"
    print(f"🤖 Groww AI Trading Agent [{mode}]")
    print(f"   Active modes:  {', '.join(modes) or 'None'}")
    print(f"   Capital:       Rs{config.CAPITAL:,.0f}")
    if config.TRADE_STOCKS:
        print(f"   Watchlist:     {', '.join(config.WATCHLIST)}")
    if config.TRADE_NIFTY_OPTIONS or config.TRADE_SENSEX_OPTIONS:
        print(f"   ITM strikes:   {config.ITM_STRIKES}")
        print(f"   Option SL:     {config.OPTION_SL_PCT:.0%} of premium")
        print(f"   Option target: {config.OPTION_TARGET_PCT:.0%} gain on premium")

    while True:
        schedule.run_pending()
        time.sleep(1)


if __name__ == "__main__":
    if "--cycle"   in sys.argv: run_cycle()
    elif "--status" in sys.argv: print_status()
    else: start_scheduler()
