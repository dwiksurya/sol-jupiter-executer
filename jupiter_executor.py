import httpx
from typing import Dict, Any

JUP_QUOTE_URL = "https://quote-api.jup.ag/v6/quote"


class JupiterExecutor:
    def __init__(self, rpc_url: str):
        self.rpc_url = rpc_url

    async def get_quote(self, input_mint: str, output_mint: str, amount_lamports: int, slippage_bps: int) -> Dict[str, Any]:
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": amount_lamports,
            "slippageBps": slippage_bps,
            "onlyDirectRoutes": False,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(JUP_QUOTE_URL, params=params)
            r.raise_for_status()
            return r.json()

    async def open_position(self, command: Dict[str, Any]) -> Dict[str, Any]:
        # TODO: build/swap/sign/send transaction with solders/solana-py.
        # This scaffold only validates route quote so you can wire signing safely.
        pair = command["pair"]
        amount_sol = float(command["amount"]["value"])
        amount_lamports = int(amount_sol * 1_000_000_000)
        quote = await self.get_quote(
            pair["inputMint"],
            pair["outputMint"],
            amount_lamports,
            int(command.get("slippageBps", 50)),
        )
        return {"ok": True, "kind": "QUOTE_OK", "quote": quote}

    async def close_position(self, command: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "kind": "CLOSE_STUB"}

    async def modify_risk(self, command: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "kind": "MODIFY_RISK_STUB"}
