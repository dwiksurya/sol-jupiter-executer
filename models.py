from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any


@dataclass
class TokenStats:
    symbol: str
    mint: str
    age_minutes: int
    liquidity_usd: float
    volume_1h_usd: float
    top5_holder_pct_ex_lp: float
    freeze_authority_disabled: bool
    mint_authority_disabled: bool
    scam_flags: List[str] = field(default_factory=list)
    momentum_positive: bool = False
    volume_increasing: bool = False
    required_slippage_bps: int = 50


@dataclass
class Position:
    input_mint: str
    output_mint: str
    symbol: str
    amount_sol: float
    token_amount_atomic: int = 0
    entry_value_sol: float = 0.0
    opened_at: float = 0.0
    stop_loss_pct: float = -4.0
    take_profit_pct: float = 10.0
    trailing_floor_pct: float = -4.0
    tx_signature: str = ""


@dataclass
class State:
    day_start_balance_sol: float = 0.0
    daily_pnl_pct: float = 0.0
    consecutive_losses: int = 0
    open_position: Optional[Position] = None
    pause_until_ts: float = 0.0
    cooldown_until_ts: float = 0.0
    last_loss_mint: str = ""
    last_loss_until_ts: float = 0.0
    auto_entry_enabled: bool = False


class Action:
    OPEN = "OPEN"
    CLOSE = "CLOSE"
    NO_TRADE = "NO_TRADE"
    PAUSE = "PAUSE"
    MODIFY_RISK = "MODIFY_RISK"


def no_trade(reason_code: str, notes: str = "", symbol: str = "", mint: str = "", failed_checks: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "action": "NO_TRADE",
        "router": "JUPITER",
        "reason_code": reason_code,
        "details": {
            "token": {"symbol": symbol, "mint": mint},
            "failed_checks": failed_checks or [],
            "notes": notes,
        },
    }
