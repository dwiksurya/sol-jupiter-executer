import asyncio
import json
import logging
import os
import time
import httpx
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from config import load_config
from jupiter_executor import JupiterExecutor
from models import TokenStats, no_trade, Position
from risk_engine import check_global_risk, setup_checks, slippage_check, token_safety_checks
from state_store import StateStore
from scanner import scan_candidates

cfg = load_config()
store = StateStore(cfg.state_file)
executor = JupiterExecutor(cfg.solana_rpc_url, cfg.wallet_private_key)

logging.basicConfig(filename=cfg.log_file, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

SOL_MINT = "So11111111111111111111111111111111111111112"
WATCHLIST_FILE = "watchlist.json"
IGNORED_MINTS_FILE = "ignored_mints.json"


def _authorized(update: Update) -> bool:
    return str(update.effective_chat.id) == str(cfg.allowed_chat_id)


def _load_watchlist():
    if not os.path.exists(WATCHLIST_FILE):
        return []
    with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
        return data if isinstance(data, list) else []


def _save_watchlist(items):
    with open(WATCHLIST_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def _load_ignored_mints():
    if not os.path.exists(IGNORED_MINTS_FILE):
        return set()
    with open(IGNORED_MINTS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return set(data)
    return set()


def _score_candidate(token: dict) -> float:
    liq = float(token.get("liquidity_usd", 0))
    vol = float(token.get("volume_1h_usd", 0))
    holder = float(token.get("top5_holder_pct_ex_lp", 100))
    slip = float(token.get("required_slippage_bps", 999))
    return (vol / 10000) + (liq / 50000) - (holder / 50) - (slip / 150)


def _event(event: str, status: str, reason: str = "", details: dict | None = None):
    return {
        "event": event,
        "status": status,
        "reason": reason,
        "details": details or {}
    }


def _format_event_text(event: str, status: str, reason: str = "", details: dict | None = None) -> str:
    details = details or {}
    emoji = {
        "SCAN_OK": "🔎",
        "SCAN_FAILED": "❌",
        "OPEN_SUCCESS": "✅",
        "OPEN_FAILED": "⚠️",
        "CLOSE_SUCCESS": "🏁",
        "CLOSE_FAILED": "❌",
    }.get(event, "ℹ️")

    lines = [f"{emoji} {event}", f"Status: {status}"]
    if reason:
        lines.append(f"Reason: {reason}")

    token = details.get("token") if isinstance(details, dict) else None
    if token:
        sym = token.get("symbol", "")
        mint = token.get("mint", "")
        lines.append(f"Token: {sym} ({mint})")

    failed = details.get("failed_checks") if isinstance(details, dict) else None
    if failed:
        lines.append("Failed checks: " + ", ".join(failed))

    if isinstance(details, dict):
        note = details.get("notes")
        if note:
            lines.append(f"Notes: {note}")
        jup = details.get("jupiter_response")
        if jup:
            lines.append(f"Jupiter: {jup}")
        if "count" in details:
            lines.append(f"Count: {details.get('count')}")

        cands = details.get("candidates")
        if isinstance(cands, list) and cands:
            lines.append("Candidates:")
            for c in cands[:8]:
                lines.append(f"- {c}")

    return "\n".join(lines)


async def _notify(context: ContextTypes.DEFAULT_TYPE, event: str, status: str, reason: str = "", details: dict | None = None):
    text = _format_event_text(event, status, reason, details)
    await context.bot.send_message(chat_id=int(cfg.allowed_chat_id), text=text)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    await update.message.reply_text("executor online")


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    st = store.load()
    paused = time.time() < st.pause_until_ts
    cooldown = time.time() < (st.cooldown_until_ts or 0)
    token_cd = time.time() < (st.last_loss_until_ts or 0)
    text = (
        f"Status bot\n"
        f"- Auto entry: {'ON' if st.auto_entry_enabled else 'OFF'}\n"
        f"- Paused: {'YES' if paused else 'NO'}\n"
        f"- Cooldown global: {'YES' if cooldown else 'NO'}\n"
        f"- Cooldown token terakhir rugi: {'YES' if token_cd else 'NO'}\n"
        f"- Daily PnL: {round(st.daily_pnl_pct*100, 2)}%\n"
        f"- Consecutive losses: {st.consecutive_losses}\n"
        f"- Open position: {st.open_position.symbol if st.open_position else '-'}\n"
        f"- Trailing floor: {st.open_position.trailing_floor_pct if st.open_position else '-'}"
    )
    await update.message.reply_text(text)


async def pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    st = store.load()
    st.pause_until_ts = time.time() + 1440 * 60
    store.save(st)
    await update.message.reply_text("Trading di-pause 24 jam (manual).")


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
        st.cooldown_until_ts = time.time() + (cfg.cooldown_after_loss_min * 60)
        st.last_loss_mint = p.output_mint
        st.last_loss_until_ts = time.time() + (cfg.cooldown_after_loss_min * 60)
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
    if ok:
        await update.message.reply_text("Posisi berhasil ditutup (manual).")
    else:
        await update.message.reply_text(f"Gagal close: {payload.get('reason_code', 'UNKNOWN')}")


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
        elif pnl_pct >= 5:
            reason = "TAKE_PROFIT"
        elif pnl_pct <= p.trailing_floor_pct and p.trailing_floor_pct >= 0:
            reason = "TRAIL_UPDATE"
        elif minutes_open >= cfg.max_position_minutes and pnl_pct <= 0:
            reason = "TIME_STOP"

        if reason:
            ok, payload = await _execute_close(st, reason, f"auto close pnl={round(pnl_pct,2)}%")
            await _notify(context, "CLOSE_SUCCESS" if ok else "CLOSE_FAILED", "OK" if ok else "FAIL", reason, payload)
    except Exception as e:
        logging.exception("monitor_positions error: %s", e)


async def _rugcheck_check(mint: str):
    url = f"https://api.rugcheck.xyz/v1/tokens/{mint}/report"
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            r = await client.get(url)
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        return False, {"error": f"rugcheck_request_failed: {e}"}

    if data.get("rugged") is True:
        return False, {"rugged": True}

    risks = data.get("risks") or []
    dangerous = []
    for x in risks:
        txt = (x.get("name") or x.get("description") or "").lower()
        level = (x.get("level") or x.get("severity") or "").lower()
        if level in ("high", "critical", "danger") or any(k in txt for k in ["freeze", "mint authority", "honeypot", "blacklist", "scam"]):
            dangerous.append(x.get("name") or x.get("description") or "risk")

    if dangerous:
        return False, {"dangerous_risks": dangerous[:5]}

    return True, {"score": data.get("score"), "score_normalised": data.get("score_normalised")}


async def _process_signal_payload(payload: dict):
    required = ["symbol", "mint", "age_minutes", "liquidity_usd", "volume_1h_usd", "top5_holder_pct_ex_lp",
                "freeze_authority_disabled", "mint_authority_disabled", "momentum_positive", "volume_increasing", "wallet_sol"]
    missing = [k for k in required if k not in payload]
    if missing:
        return no_trade("INSUFFICIENT_DATA", f"Missing fields: {', '.join(missing)}")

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

    ignored = _load_ignored_mints()
    if payload.get("mint") in ignored:
        return no_trade("RISK_BLOCK", "Token is ignored/blacklisted", payload.get("symbol", ""), payload.get("mint", ""))

    rug_ok, rug_info = await _rugcheck_check(payload.get("mint", ""))
    if not rug_ok:
        return {
            "action": "NO_TRADE",
            "router": "JUPITER",
            "reason_code": "SAFETY_FAIL",
            "details": {
                "token": {"symbol": payload.get("symbol", ""), "mint": payload.get("mint", "")},
                "failed_checks": ["rugcheck_failed"],
                "notes": "Rugcheck blocked buy",
                "jupiter_response": rug_info,
            },
        }

    st = store.load()
    ok, risk_reason = check_global_risk(cfg, st)
    if not ok:
        if risk_reason in ("LOSS_STREAK", "DAILY_LOSS_LIMIT"):
            st.pause_until_ts = time.time() + 1440 * 60
            store.save(st)
            return {"action": "PAUSE", "duration_minutes": 1440, "reason_code": risk_reason, "details": {"notes": "auto-pause risk control"}}
        return no_trade("RISK_BLOCK", "Risk gate blocked", t.symbol, t.mint)

    if st.last_loss_mint and t.mint == st.last_loss_mint and time.time() < (st.last_loss_until_ts or 0):
        left_min = int((st.last_loss_until_ts - time.time()) / 60) + 1
        return no_trade("RISK_BLOCK", f"Token ini baru cut loss, cooldown {left_min}m", t.symbol, t.mint)

    failed = token_safety_checks(cfg, t) + setup_checks(t) + slippage_check(cfg, t)
    if failed:
        reason = "SAFETY_FAIL" if any(x in failed for x in ["freeze_authority_not_disabled", "mint_authority_not_disabled", "holder_concentration_too_high", "token_too_new", "scam_flags_present"]) else "SETUP_NOT_MET"
        if "slippage_too_high" in failed:
            reason = "SLIPPAGE_TOO_HIGH"
        return no_trade(reason, "Checks failed", t.symbol, t.mint, failed)

    wallet_sol = float(payload.get("wallet_sol", 0.0))
    size = min(cfg.max_alloc_pct * wallet_sol, cfg.max_sol_per_trade)
    if size < cfg.min_sol_per_trade:
        return no_trade("TOO_SMALL", "Trade size below minimum", t.symbol, t.mint)

    cmd = {
        "action": "OPEN", "router": "JUPITER",
        "pair": {"inputMint": SOL_MINT, "outputMint": t.mint},
        "amount": {"type": "SOL", "value": round(size, 6)},
        "slippageBps": min(max(cfg.default_slippage_bps, t.required_slippage_bps), cfg.max_slippage_bps),
        "risk": {"stopLossPct": 4.0, "takeProfitPct": 5.0, "maxPositionMinutes": cfg.max_position_minutes},
        "reason_code": "SAFETY_OK_SETUP_OK",
        "details": {"token": {"symbol": t.symbol, "mint": t.mint, "age_minutes": t.age_minutes, "liquidity_usd": t.liquidity_usd, "volume_1h_usd": t.volume_1h_usd}, "confidence": "MEDIUM", "notes": "executor prechecks passed"}
    }

    try:
        result = await executor.open_position(cmd)
    except Exception as e:
        return {
            "action": "NO_TRADE",
            "router": "JUPITER",
            "reason_code": "SETUP_NOT_MET",
            "details": {
                "token": {"symbol": t.symbol, "mint": t.mint},
                "failed_checks": [],
                "notes": "Jupiter execution exception",
                "jupiter_response": {"error": str(e)},
            },
        }

    if not result.get("ok"):
        return {
            "action": "NO_TRADE",
            "router": "JUPITER",
            "reason_code": "SETUP_NOT_MET",
            "details": {
                "token": {"symbol": t.symbol, "mint": t.mint},
                "failed_checks": [],
                "notes": "Executor failed or tx not confirmed",
                "jupiter_response": {
                    "signature": result.get("signature"),
                    "inAmount": result.get("inAmount"),
                    "outAmount": result.get("outAmount"),
                    "priceImpactPct": result.get("priceImpactPct"),
                },
            },
        }

    if st.day_start_balance_sol <= 0:
        st.day_start_balance_sol = wallet_sol
    st.open_position = Position(
        input_mint=SOL_MINT, output_mint=t.mint, symbol=t.symbol, amount_sol=size,
        token_amount_atomic=int(result.get("outAmount") or 0), entry_value_sol=size,
        opened_at=time.time(), stop_loss_pct=-4.0, take_profit_pct=5.0,
        trailing_floor_pct=-4.0, tx_signature=result.get("signature", ""),
    )
    store.save(st)
    cmd["details"]["notes"] = f"opened tx={result.get('signature','')} impact={result.get('priceImpactPct','n/a')}"
    cmd["details"]["jupiter_response"] = {
        "signature": result.get("signature"),
        "inAmount": result.get("inAmount"),
        "outAmount": result.get("outAmount"),
        "priceImpactPct": result.get("priceImpactPct"),
    }
    return cmd


async def signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    if not context.args:
        await update.message.reply_text(json.dumps(no_trade("INSUFFICIENT_DATA", "Use /signal <json_payload>")))
        return
    try:
        payload = json.loads(" ".join(context.args))
    except Exception:
        await update.message.reply_text(json.dumps(no_trade("INSUFFICIENT_DATA", "Invalid JSON payload")))
        return
    out = await _process_signal_payload(payload)
    if out.get("action") == "OPEN":
        tok = ((out.get("details") or {}).get("token") or {}).get("symbol", "")
        await update.message.reply_text(f"OPEN SUCCESS: {tok}")
    elif out.get("action") == "PAUSE":
        await update.message.reply_text("Trading di-pause oleh risk control 24 jam.")
    else:
        reason = out.get("reason_code", "UNKNOWN")
        await update.message.reply_text(f"NO TRADE: {reason}")


async def autoon(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    st = store.load()
    st.auto_entry_enabled = True
    store.save(st)
    await update.message.reply_text("Auto entry: ON")


async def autooff(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    st = store.load()
    st.auto_entry_enabled = False
    store.save(st)
    await update.message.reply_text("Auto entry: OFF")


async def setwatchlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    if not context.args:
        await update.message.reply_text("Gunakan: /setwatchlist <json_array>")
        return
    try:
        items = json.loads(" ".join(context.args))
        if not isinstance(items, list):
            raise ValueError("must be array")
        _save_watchlist(items)
        await update.message.reply_text(f"Watchlist tersimpan: {len(items)} token")
    except Exception:
        await update.message.reply_text(json.dumps(no_trade("INSUFFICIENT_DATA", "Invalid watchlist JSON array")))


async def scanwatchlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    try:
        items = await scan_candidates()
        _save_watchlist(items)
        if not items:
            await update.message.reply_text("🔎 Scan selesai, tapi belum ada kandidat yang lolos.")
            return
        lines = [f"🔎 Scan selesai. Kandidat tersimpan: {len(items)}"]
        for t in items[:8]:
            lines.append(f"- {t.get('symbol','UNK')} ({t.get('mint','')}) | liq ${int(float(t.get('liquidity_usd',0))):,} | vol1h ${int(float(t.get('volume_1h_usd',0))):,}")
        await update.message.reply_text("\n".join(lines))
    except Exception as e:
        await update.message.reply_text(f"❌ Scan gagal: {e}")


async def scanner_loop(context: ContextTypes.DEFAULT_TYPE):
    st = store.load()
    if not st.auto_entry_enabled:
        return
    if st.open_position is not None:
        return
    try:
        items = await scan_candidates()
        if items:
            # preserve wallet_sol if already set in existing list
            existing = _load_watchlist()
            wallet_sol = 0
            for x in existing:
                if x.get("wallet_sol"):
                    wallet_sol = x.get("wallet_sol")
                    break
            if wallet_sol:
                for x in items:
                    x["wallet_sol"] = wallet_sol
            _save_watchlist(items)
            cand_list = [f"{x.get('symbol','UNK')} ({x.get('mint','')}) | liq ${int(float(x.get('liquidity_usd',0))):,} | vol1h ${int(float(x.get('volume_1h_usd',0))):,}" for x in items[:8]]
            await _notify(context, "SCAN_OK", "OK", details={"count": len(items), "candidates": cand_list})
        else:
            await _notify(context, "SCAN_OK", "EMPTY", "no_candidates")
    except Exception as e:
        logging.exception("scanner_loop error: %s", e)
        await _notify(context, "SCAN_FAILED", "FAIL", "scanner_error", {"error": str(e)})


async def auto_entry_loop(context: ContextTypes.DEFAULT_TYPE):
    st = store.load()
    if not st.auto_entry_enabled:
        return
    ok, _ = check_global_risk(cfg, st)
    if not ok:
        return

    watch = _load_watchlist()
    if not watch:
        return

    ranked = sorted(watch, key=_score_candidate, reverse=True)
    for token in ranked:
        token = dict(token)
        token.setdefault("wallet_sol", st.day_start_balance_sol if st.day_start_balance_sol > 0 else token.get("wallet_sol", 0))
        out = await _process_signal_payload(token)
        if out.get("action") == "OPEN":
            await _notify(context, "OPEN_SUCCESS", "OK", details=out.get("details", {}))
            return
        else:
            await _notify(
                context,
                "OPEN_FAILED",
                "FAIL",
                out.get("reason_code", "UNKNOWN"),
                {
                    "token": out.get("details", {}).get("token", {}),
                    "failed_checks": out.get("details", {}).get("failed_checks", []),
                    "notes": out.get("details", {}).get("notes", ""),
                    "jupiter_response": out.get("details", {}).get("jupiter_response"),
                },
            )
            return


async def main():
    app = Application.builder().token(cfg.telegram_bot_token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("pause", pause))
    app.add_handler(CommandHandler("close", close))
    app.add_handler(CommandHandler("signal", signal))
    app.add_handler(CommandHandler("autoon", autoon))
    app.add_handler(CommandHandler("autooff", autooff))
    app.add_handler(CommandHandler("setwatchlist", setwatchlist))
    app.add_handler(CommandHandler("scanwatchlist", scanwatchlist))
    app.job_queue.run_repeating(monitor_positions, interval=60, first=20)
    app.job_queue.run_repeating(scanner_loop, interval=180, first=15)
    app.job_queue.run_repeating(auto_entry_loop, interval=45, first=25)
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
