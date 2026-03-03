import time
from typing import List, Tuple
from config import Config
from models import State, TokenStats


def check_global_risk(cfg: Config, st: State) -> Tuple[bool, str]:
    now = time.time()
    if st.pause_until_ts and now < st.pause_until_ts:
        return False, "RISK_BLOCK"
    if st.consecutive_losses >= cfg.max_consecutive_losses:
        return False, "LOSS_STREAK"
    if st.daily_pnl_pct <= -cfg.max_daily_loss_pct:
        return False, "DAILY_LOSS_LIMIT"
    if st.open_position is not None:
        return False, "RISK_BLOCK"
    return True, "OK"


def token_safety_checks(cfg: Config, t: TokenStats) -> List[str]:
    failed = []
    if not t.freeze_authority_disabled:
        failed.append("freeze_authority_not_disabled")
    if not t.mint_authority_disabled:
        failed.append("mint_authority_not_disabled")
    if t.liquidity_usd < cfg.min_liquidity_usd:
        failed.append("liquidity_too_low")
    if t.volume_1h_usd < cfg.min_volume_1h_usd:
        failed.append("volume_too_low")
    if t.top5_holder_pct_ex_lp > cfg.max_top5_holder_pct:
        failed.append("holder_concentration_too_high")
    if t.age_minutes < cfg.min_token_age_minutes:
        failed.append("token_too_new")
    if t.scam_flags:
        failed.append("scam_flags_present")
    return failed


def setup_checks(t: TokenStats) -> List[str]:
    failed = []
    if not t.momentum_positive:
        failed.append("momentum_not_positive")
    if not t.volume_increasing:
        failed.append("volume_not_increasing")
    return failed


def slippage_check(cfg: Config, t: TokenStats) -> List[str]:
    failed = []
    if t.required_slippage_bps > cfg.max_slippage_bps:
        failed.append("slippage_too_high")
    return failed
