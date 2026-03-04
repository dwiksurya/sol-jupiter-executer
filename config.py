from dataclasses import dataclass
from dotenv import load_dotenv
import os

load_dotenv()


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _i(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass
class Config:
    solana_rpc_url: str = os.getenv("SOLANA_RPC_URL", "")
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    allowed_chat_id: str = os.getenv("ALLOWED_CHAT_ID", "")
    wallet_private_key: str = os.getenv("WALLET_PRIVATE_KEY", "")

    max_position_count: int = _i("MAX_POSITION_COUNT", 1)
    max_alloc_pct: float = _f("MAX_ALLOC_PCT", 0.10)
    max_daily_loss_pct: float = _f("MAX_DAILY_LOSS_PCT", 0.20)
    max_consecutive_losses: int = _i("MAX_CONSECUTIVE_LOSSES", 2)
    cooldown_after_loss_min: int = _i("COOLDOWN_AFTER_LOSS_MIN", 30)
    default_slippage_bps: int = _i("DEFAULT_SLIPPAGE_BPS", 50)
    max_slippage_bps: int = _i("MAX_SLIPPAGE_BPS", 150)
    max_position_minutes: int = _i("MAX_POSITION_MINUTES", 45)

    min_liquidity_usd: float = _f("MIN_LIQUIDITY_USD", 50000)
    min_volume_1h_usd: float = _f("MIN_VOLUME_1H_USD", 25000)
    min_token_age_minutes: int = _i("MIN_TOKEN_AGE_MINUTES", 60)
    max_top5_holder_pct: float = _f("MAX_TOP5_HOLDER_PCT", 50)

    max_sol_per_trade: float = _f("MAX_SOL_PER_TRADE", 0.05)
    min_sol_per_trade: float = _f("MIN_SOL_PER_TRADE", 0.01)

    state_file: str = os.getenv("STATE_FILE", "state.json")
    log_file: str = os.getenv("LOG_FILE", "executor.log")


def load_config() -> Config:
    cfg = Config()
    required = [
        ("SOLANA_RPC_URL", cfg.solana_rpc_url),
        ("TELEGRAM_BOT_TOKEN", cfg.telegram_bot_token),
        ("ALLOWED_CHAT_ID", cfg.allowed_chat_id),
        ("WALLET_PRIVATE_KEY", cfg.wallet_private_key),
    ]
    missing = [k for k, v in required if not v]
    if missing:
        raise ValueError(f"Missing required env vars: {', '.join(missing)}")
    return cfg
