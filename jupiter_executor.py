import base64
import time
from typing import Dict, Any

import httpx
from solders.message import to_bytes_versioned
from solders.transaction import VersionedTransaction

from wallet import keypair_from_base58

# quote-api.jup.ag no longer resolves reliably in this environment.
# Use Jupiter Lite API endpoints.
JUP_QUOTE_URL = "https://lite-api.jup.ag/swap/v1/quote"
JUP_SWAP_URL = "https://lite-api.jup.ag/swap/v1/swap"


class JupiterExecutor:
    def __init__(self, rpc_url: str, wallet_private_key: str):
        self.rpc_url = rpc_url
        self.keypair = keypair_from_base58(wallet_private_key)
        self.public_key = str(self.keypair.pubkey())

    async def get_quote(self, input_mint: str, output_mint: str, amount_atomic: int, slippage_bps: int) -> Dict[str, Any]:
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": amount_atomic,
            "slippageBps": slippage_bps,
            "onlyDirectRoutes": False,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(JUP_QUOTE_URL, params=params)
            r.raise_for_status()
            return r.json()

    async def _build_swap_tx(self, quote_response: Dict[str, Any], slippage_bps: int) -> str:
        payload = {
            "quoteResponse": quote_response,
            "userPublicKey": self.public_key,
            "wrapAndUnwrapSol": True,
            "dynamicComputeUnitLimit": True,
            "dynamicSlippage": {"maxBps": slippage_bps},
        }
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(JUP_SWAP_URL, json=payload)
            r.raise_for_status()
            data = r.json()
            tx_b64 = data.get("swapTransaction")
            if not tx_b64:
                raise RuntimeError("Jupiter swap transaction not returned")
            return tx_b64

    async def _send_raw_tx(self, signed_tx_b64: str) -> str:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "sendTransaction",
            "params": [
                signed_tx_b64,
                {
                    "encoding": "base64",
                    "skipPreflight": False,
                    "preflightCommitment": "processed",
                    "maxRetries": 3,
                },
            ],
        }
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(self.rpc_url, json=payload)
            r.raise_for_status()
            data = r.json()
            if data.get("error"):
                raise RuntimeError(f"RPC sendTransaction error: {data['error']}")
            return data["result"]

    async def _confirm_signature(self, signature: str, timeout_sec: int = 45) -> bool:
        deadline = time.time() + timeout_sec
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getSignatureStatuses",
            "params": [[signature], {"searchTransactionHistory": True}],
        }
        async with httpx.AsyncClient(timeout=20) as client:
            while time.time() < deadline:
                r = await client.post(self.rpc_url, json=payload)
                r.raise_for_status()
                data = r.json()
                status = (((data.get("result") or {}).get("value") or [None])[0])
                if status:
                    if status.get("err") is not None:
                        return False
                    conf = status.get("confirmationStatus")
                    if conf in ("confirmed", "finalized"):
                        return True
                await asyncio_sleep(1.2)
        return False

    async def execute_swap(self, input_mint: str, output_mint: str, amount_atomic: int, slippage_bps: int) -> Dict[str, Any]:
        quote = await self.get_quote(input_mint, output_mint, amount_atomic, slippage_bps)
        tx_b64 = await self._build_swap_tx(quote, slippage_bps)

        raw_tx = VersionedTransaction.from_bytes(base64.b64decode(tx_b64))
        sig = self.keypair.sign_message(to_bytes_versioned(raw_tx.message))
        signed_tx = VersionedTransaction.populate(raw_tx.message, [sig])
        signed_b64 = base64.b64encode(bytes(signed_tx)).decode("utf-8")

        signature = await self._send_raw_tx(signed_b64)
        confirmed = await self._confirm_signature(signature)

        return {
            "ok": confirmed,
            "signature": signature,
            "quote": quote,
            "inAmount": quote.get("inAmount"),
            "outAmount": quote.get("outAmount"),
            "priceImpactPct": quote.get("priceImpactPct"),
        }

    async def open_position(self, command: Dict[str, Any]) -> Dict[str, Any]:
        pair = command["pair"]
        amount_sol = float(command["amount"]["value"])
        amount_atomic = int(amount_sol * 1_000_000_000)
        slippage_bps = int(command.get("slippageBps", 50))
        return await self.execute_swap(pair["inputMint"], pair["outputMint"], amount_atomic, slippage_bps)

    async def close_position(self, command: Dict[str, Any], amount_atomic: int) -> Dict[str, Any]:
        pair = command["pair"]
        slippage_bps = int(command.get("slippageBps", 50))
        return await self.execute_swap(pair["inputMint"], pair["outputMint"], amount_atomic, slippage_bps)

    async def modify_risk(self, command: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "kind": "MODIFY_RISK_ACK", "command": command}


async def asyncio_sleep(seconds: float):
    import asyncio
    await asyncio.sleep(seconds)
