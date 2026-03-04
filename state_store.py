import json
import os
from dataclasses import asdict
from models import State, Position


class StateStore:
    def __init__(self, path: str):
        self.path = path

    def load(self) -> State:
        if not os.path.exists(self.path):
            return State()
        with open(self.path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        st = State(
            day_start_balance_sol=raw.get("day_start_balance_sol", 0.0),
            daily_pnl_pct=raw.get("daily_pnl_pct", 0.0),
            consecutive_losses=raw.get("consecutive_losses", 0),
            pause_until_ts=raw.get("pause_until_ts", 0.0),
            cooldown_until_ts=raw.get("cooldown_until_ts", 0.0),
            last_loss_mint=raw.get("last_loss_mint", ""),
            last_loss_until_ts=raw.get("last_loss_until_ts", 0.0),
            auto_entry_enabled=raw.get("auto_entry_enabled", False),
        )
        p = raw.get("open_position")
        if p:
            st.open_position = Position(**p)
        return st

    def save(self, st: State):
        out = asdict(st)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
