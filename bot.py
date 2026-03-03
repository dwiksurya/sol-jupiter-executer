import asyncio
import json
import logging
import time
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from config import load_config
from jupiter_executor import JupiterExecutor
from models import TokenStats, no_trade, Position
from risk_engine import check_global_risk, setup_checks, slippage_check, token_safety_checks
from state_store import StateStore

cfg = load_config()
store = StateStore(cfg.state_file)
executor = JupiterExecutor(cfg.solana_rpc_url, cfg.wallet_private_key)

logging.basicConfig(filename=cfg.log_file, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

SOL_MINT = "So11111111111111111111111111111111111111112"


def _authorized(update: Update) -> bool:
    return str(update.effective_chat.id) == str(cfg.allowed_chat_id)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    await update.message.reply_text("executor online")


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    st = store.load()
    await update.message.reply_text(json.dumps({
        "daily_pnl_pct": st.daily_pnl_pct,
        "consecutive_losses": st.consecutive_losses,
        "paused": time.time() < st.pause_until_ts,
        "open_position": st.open_position.symbol if st.open_position else None,
        "trailing_floor_pct": st.open_position.trailing_floor_pct if st.open_position else None,
    }))


async def pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    st = store.load()
    st.pause_until_ts = time.time() + 1440 * 60
    store.save(st)
    await update.message.reply_text(json.dumps({
        "action": "PAUSE",
        "duration_minutes": 1440,
        "reason_code": "MANUAL",
        "details": {"notes": "manual pause from telegram"}
    }))


async def _execute_close(st, reason_code: str, notes: str):
    p = st.open_position
    if not p:
        return False, no_trade("INSUFFICIENT_DATA", "No open position")

    amount_atomic = int(p.token_amount_atomic)
    if amount_atomic <= 0:
        return False, no_trade("INSUFFICIENT_DATA", "Missing token amount for close", p.symbol, p.output_mint)

    cmd = {
        "action": "CLOSE",
        "router": "JUPITER",
        "pair": {"inputMint": p.output_mint, "outputMint": SOL_MINT},
        "amount": {"type": "PERCENT", "value": 100},
        "slippageBps": cfg.default_slippage_bps,
        "reason_code": reason_code,
        "details": {"notes": notes},
    }

    result = await executor.close_position(cmd, amount_atomic)
    if not result.get("ok"):
        return False, no_trade("SETUP_NOT_MET", "Close failed or not confirmed", p.symbol, p.output_mint)

    out_amount = float(result.get("outAmount") or 0) / 1_000_000_000
    pnl_sol = out_amount - p.entry_value_sol

    if st.day_start_balance_sol > 0:
        st.daily_pnl_pct += (pnl_sol / st.day_start_balance_sol)

    if pnl_sol < 0:
        st.consecutive_losses += 1
    else:
        st.consecutive_losses = 0

    if st.consecutive_losses >= cfg.max_consecutive_losses or st.daily_pnl_pct <= -cfg.max_daily_loss_pct:
        st.pause_until_ts = time.time() + 1440 * 60

    st.open_position = None
    store.save(st)
    cmd["details"]["notes"] = f"{notes}; tx={result.get('signature','')}; pnl_sol={round(pnl_sol,6)}"
    return True, cmd


async def close(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    st = store.load()
    ok, payload = await _execute_close(st, "MANUAL", "manual close")
    await update.message.reply_text(json.dumps(payload))


async def monitor_positions(context: ContextTypes.DEFAULT_TYPE):
    st = store.load()
    p = st.open_position
    if not p:
        return

    try:
        quote = await executor.get_quote(p.output_mint, SOL_MINT, int(p.token_amount_atomic), cfg.default_slippage_bps)
        current_sol = float(quote.get("outAmount") or 0) / 1_000_000_000
        if p.entry_value_sol <= 0:
            return
        pnl_pct = ((current_sol - p.entry_value_sol) / p.entry_value_sol) * 100

        # trailing floor updates
        updated = False
        if pnl_pct >= 12 and p.trailing_floor_pct < 5:
            p.trailing_floor_pct = 5
            updated = True
        elif pnl_pct >= 8 and p.trailing_floor_pct < 0:
            p.trailing_floor_pct = 0
            updated = True
        if updated:
            st.open_position = p
            store.save(st)

        minutes_open = (time.time() - p.opened_at) / 60
        reason = None
        if pnl_pct <= -4:
            reason = "STOP_LOSS"
        elif pnl_pct >= 10:
            reason = "TAKE_PROFIT"
        elif pnl_pct <= p.trailing_floor_pct and p.trailing_floor_pct >= 0:
            reason = "TRAIL_UPDATE"
        elif minutes_open >= cfg.max_position_minutes and pnl_pct <= 0:
            reason = "TIME_STOP"

        if reason:
            ok, payload = await _execute_close(st, reason, f"auto close pnl={round(pnl_pct,2)}%")
            await context.bot.send_message(chat_id=int(cfg.allowed_chat_id), text=json.dumps(payload))
    except Exception as e:
        logging.exception("monitor_positions error: %s", e)


async def signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    if not context.args:
        await update.message.reply_text(json.dumps(no_trade("INSUFFICIENT_DATA", "Use /signal <json_payload>")))
        return

    raw = " ".join(context.args)
    try:
        payload = json.loads(raw)
    except Exception:
        await update.message.reply_text(json.dumps(no_trade("INSUFFICIENT_DATA", "Invalid JSON payload")))
        return

    required = ["symbol", "mint", "age_minutes", "liquidity_usd", "volume_1h_usd", "top5_holder_pct_ex_lp",
                "freeze_authority_disabled", "mint_authority_disabled", "momentum_positive", "volume_increasing"]
    missing = [k for k in required if k not in payload]
    if missing:
        await update.message.reply_text(json.dumps(no_trade("INSUFFICIENT_DATA", f"Missing fields: {', '.join(missing)}")))
        return

    t = TokenStats(
        symbol=payload["symbol"],
        mint=payload["mint"],
        age_minutes=int(payload["age_minutes"]),
        liquidity_usd=float(payload["liquidity_usd"]),
        volume_1h_usd=float(payload["volume_1h_usd"]),
        top5_holder_pct_ex_lp=float(payload["top5_holder_pct_ex_lp"]),
        freeze_authority_disabled=bool(payload["freeze_authority_disabled"]),
        mint_authority_disabled=bool(payload["mint_authority_disabled"]),
        scam_flags=payload.get("scam_flags", []),
        momentum_positive=bool(payload["momentum_positive"]),
        volume_increasing=bool(payload["volume_increasing"]),
        required_slippage_bps=int(payload.get("required_slippage_bps", cfg.default_slippage_bps)),
    )

    st = store.load()
    ok, risk_reason = check_global_risk(cfg, st)
    if not ok:
        reason = "RISK_BLOCK" if risk_reason == "RISK_BLOCK" else risk_reason
        if risk_reason in ("LOSS_STREAK", "DAILY_LOSS_LIMIT"):
            st.pause_until_ts = time.time() + 1440 * 60
            store.save(st)
            await update.message.reply_text(json.dumps({
                "action": "PAUSE", "duration_minutes": 1440,
                "reason_code": "LOSS_STREAK" if risk_reason == "LOSS_STREAK" else "DAILY_LOSS_LIMIT",
                "details": {"notes": "auto-pause risk control"}
            }))
            return
        await update.message.reply_text(json.dumps(no_trade(reason, "Risk gate blocked", t.symbol, t.mint)))
        return

    failed = token_safety_checks(cfg, t) + setup_checks(t) + slippage_check(cfg, t)
    if failed:
        reason = "SAFETY_FAIL" if any(x in failed for x in [
            "freeze_authority_not_disabled", "mint_authority_not_disabled", "holder_concentration_too_high", "token_too_new", "scam_flags_present"
        ]) else "SETUP_NOT_MET"
        if "slippage_too_high" in failed:
            reason = "SLIPPAGE_TOO_HIGH"
        await update.message.reply_text(json.dumps(no_trade(reason, "Checks failed", t.symbol, t.mint, failed)))
        return

    wallet_sol = float(payload.get("wallet_sol", 0.0))
    if wallet_sol <= 0:
        await update.message.reply_text(json.dumps(no_trade("INSUFFICIENT_DATA", "wallet_sol is required", t.symbol, t.mint)))
        return

    size = min(cfg.max_alloc_pct * wallet_sol, cfg.max_sol_per_trade)
    if size < cfg.min_sol_per_trade:
        await update.message.reply_text(json.dumps(no_trade("TOO_SMALL", "Trade size below minimum", t.symbol, t.mint)))
        return

    cmd = {
        "action": "OPEN",
        "router": "JUPITER",
        "pair": {"inputMint": SOL_MINT, "outputMint": t.mint},
        "amount": {"type": "SOL", "value": round(size, 6)},
        "slippageBps": min(max(cfg.default_slippage_bps, t.required_slippage_bps), cfg.max_slippage_bps),
        "risk": {"stopLossPct": 4.0, "takeProfitPct": 10.0, "maxPositionMinutes": cfg.max_position_minutes},
        "reason_code": "SAFETY_OK_SETUP_OK",
        "details": {
            "token": {
                "symbol": t.symbol,
                "mint": t.mint,
                "age_minutes": t.age_minutes,
                "liquidity_usd": t.liquidity_usd,
                "volume_1h_usd": t.volume_1h_usd,
            },
            "confidence": "MEDIUM",
            "notes": "executor prechecks passed"
        }
    }

    result = await executor.open_position(cmd)
    if result.get("ok"):
        if st.day_start_balance_sol <= 0:
            st.day_start_balance_sol = wallet_sol
        st.open_position = Position(
            input_mint=SOL_MINT,
            output_mint=t.mint,
            symbol=t.symbol,
            amount_sol=size,
            token_amount_atomic=int(result.get("outAmount") or 0),
            entry_value_sol=size,
            opened_at=time.time(),
            stop_loss_pct=-4.0,
            take_profit_pct=10.0,
            trailing_floor_pct=-4.0,
            tx_signature=result.get("signature", ""),
        )
        store.save(st)

        out = dict(cmd)
        out["details"] = dict(out["details"])
        out["details"]["notes"] = f"opened tx={result.get('signature','')} impact={result.get('priceImpactPct','n/a')}"
        await update.message.reply_text(json.dumps(out))
    else:
        await update.message.reply_text(json.dumps(no_trade("SETUP_NOT_MET", "Executor failed or not confirmed", t.symbol, t.mint)))


async def main():
    app = Application.builder().token(cfg.telegram_bot_token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("pause", pause))
    app.add_handler(CommandHandler("close", close))
    app.add_handler(CommandHandler("signal", signal))
    app.job_queue.run_repeating(monitor_positions, interval=60, first=20)
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
