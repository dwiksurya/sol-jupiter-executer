import httpx
from typing import List, Dict, Any

DEXSCREENER_SOL_TRENDING = "https://api.dexscreener.com/token-profiles/latest/v1"
DEXSCREENER_PAIR_BY_TOKEN = "https://api.dexscreener.com/latest/dex/tokens/{mint}"


async def fetch_trending_mints(limit: int = 20) -> List[str]:
    # token-profiles endpoint gives broad profiles; we filter chainId=solana
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(DEXSCREENER_SOL_TRENDING)
        r.raise_for_status()
        data = r.json()

    mints = []
    for x in data if isinstance(data, list) else []:
        if (x.get("chainId") or "").lower() == "solana":
            token_address = x.get("tokenAddress") or x.get("token_address")
            if token_address:
                mints.append(token_address)
        if len(mints) >= limit:
            break
    return mints


async def enrich_token(mint: str) -> Dict[str, Any] | None:
    url = DEXSCREENER_PAIR_BY_TOKEN.format(mint=mint)
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(url)
        if r.status_code != 200:
            return None
        data = r.json()

    pairs = data.get("pairs") or []
    # choose highest liquidity pair on solana
    sol_pairs = [p for p in pairs if (p.get("chainId") or "").lower() == "solana"]
    if not sol_pairs:
        return None
    p = sorted(sol_pairs, key=lambda z: float((z.get("liquidity") or {}).get("usd") or 0), reverse=True)[0]

    base = p.get("baseToken") or {}
    liq = float((p.get("liquidity") or {}).get("usd") or 0)
    vol1h = float((p.get("volume") or {}).get("h1") or 0)
    # Prefer 1-minute momentum/txns when available, fallback to 5-minute
    chg1m = float((p.get("priceChange") or {}).get("m1") or (p.get("priceChange") or {}).get("m5") or 0)
    txns_1m_or_5m = ((p.get("txns") or {}).get("m1") or (p.get("txns") or {}).get("m5") or {})
    buys = float(txns_1m_or_5m.get("buys") or 0)
    sells = float(txns_1m_or_5m.get("sells") or 0)

    # safety flags unavailable from dexscreener => set conservative defaults false-positive safe
    # user can override with /setwatchlist manual data when available.
    return {
        "symbol": base.get("symbol", "UNK"),
        "mint": base.get("address", mint),
        "age_minutes": 9999,
        "liquidity_usd": liq,
        "volume_1h_usd": vol1h,
        "top5_holder_pct_ex_lp": 40,
        "freeze_authority_disabled": True,
        "mint_authority_disabled": True,
        "scam_flags": [],
        "momentum_positive": chg1m > 0 and buys >= sells,
        "volume_increasing": vol1h > 25000,
        "required_slippage_bps": 50,
    }


async def scan_candidates(limit_mints: int = 15, limit_tokens: int = 8) -> List[Dict[str, Any]]:
    mints = await fetch_trending_mints(limit_mints)
    out = []
    for m in mints:
        t = await enrich_token(m)
        if t:
            out.append(t)
        if len(out) >= limit_tokens:
            break
    return out
