import base58
from solders.keypair import Keypair


def keypair_from_base58(private_key_b58: str) -> Keypair:
    raw = base58.b58decode(private_key_b58)
    if len(raw) == 64:
        return Keypair.from_bytes(raw)
    if len(raw) == 32:
        return Keypair.from_seed(raw)
    raise ValueError("WALLET_PRIVATE_KEY must decode to 32-byte seed or 64-byte secret key")
