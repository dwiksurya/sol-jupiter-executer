# Solana Telegram Trading Executor (Python)

High-risk controller scaffold with strict risk gates and safety checks.

## Important
- Never put seed phrase in code/chat.
- Use a **small hot wallet** only.
- `WALLET_PRIVATE_KEY` must be set via environment (not hardcoded).
- Current scaffold validates Jupiter quote and outputs OPEN command JSON; transaction signing/sending is intentionally left as TODO in `jupiter_executor.py` for safer rollout.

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
- `/signal <json>` -> run filters and emit OPEN/NO_TRADE JSON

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
1. Add signing/sending with `solders` or `solana-py` in `jupiter_executor.py`.
2. Add position watcher for SL/TP/time-stop auto-close.
3. Add durable PnL accounting from on-chain fills.
