# Solana Telegram Trading Executor (Python)

High-risk controller scaffold with strict risk gates and safety checks.

## Important
- Never put seed phrase in code/chat.
- Use a **small hot wallet** only.
- `WALLET_PRIVATE_KEY` must be set via environment (not hardcoded).
- Executor now performs real Jupiter swap execution (quote -> swap tx -> sign -> send -> confirm).
- Use small hot-wallet balance only.

## Setup
```bash
cd sol_executor
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edit .env
python bot.py
```

## Telegram Commands
- `/start` -> health check
- `/status` -> risk state snapshot
- `/pause` -> manual pause 24h
- `/close` -> close current open position to SOL
- `/signal <json>` -> run filters and execute OPEN/NO_TRADE JSON
- `/setwatchlist <json_array>` -> set auto-entry candidates
- `/scanwatchlist` -> auto-scan candidates from DexScreener and refresh watchlist
- `/autoon` / `/autooff` -> toggle full auto entry
- Auto-monitor loop (every 60s): SL/TP/trailing/time-stop close
- Auto-scanner loop (every 180s): refresh watchlist while auto-entry is enabled
- Auto-entry loop (every 45s): scans watchlist and opens best valid candidate
- Event notification format (JSON): `SCAN_OK`, `SCAN_FAILED`, `OPEN_SUCCESS`, `OPEN_FAILED`, `CLOSE_SUCCESS`, `CLOSE_FAILED`

## `/signal` payload example
```json
{
  "symbol": "ABC",
  "mint": "TokenMintAddress",
  "age_minutes": 180,
  "liquidity_usd": 120000,
  "volume_1h_usd": 55000,
  "top5_holder_pct_ex_lp": 34,
  "freeze_authority_disabled": true,
  "mint_authority_disabled": true,
  "scam_flags": [],
  "momentum_positive": true,
  "volume_increasing": true,
  "required_slippage_bps": 50,
  "wallet_sol": 0.8
}
```

## Next step (recommended)
1. Add position watcher for SL/TP/time-stop auto-close.
2. Add durable PnL accounting from on-chain fills.
3. Add webhook source for scanner/autonomous loop input.
