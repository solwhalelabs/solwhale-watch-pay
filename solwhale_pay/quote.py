"""SOL/USD quote for SOL payments. On-chain Raydium SOL/USDC pool reserves only. No Jupiter."""
import os
import sys
import time

# Same vaults solwhale-pro uses (Raydium AMM v4 SOL/USDC). Duplicated so this repo can quote
# without importing solwhale_pro; the formula is reserves, not a third-party API.
SOL_VAULT = "DQyrAcCrDXQ7NeoqGgDCZwBvWDcYmFCjSb9JtteuvPpz"
USDC_VAULT = "HLmqeL62xR1QoZ1HKKbXRrdN1p3phKpxRMb2VVopvBBz"
SOURCE = "raydium_sol_usdc_reserves"


class QuoteError(Exception):
    pass


def _from_pro(rpc_url=None):
    root = os.environ.get("SWP_PRO_ROOT")
    if root and root not in sys.path:
        sys.path.insert(0, root)
    try:
        from solwhale_pro.prices import Pricer  # type: ignore
        from solwhale_pro.rpc import Rpc  # type: ignore
    except ImportError:
        return None
    try:
        rpc = Rpc(rpc_url) if rpc_url is not None else Rpc()
        return float(Pricer(rpc).sol_usd() or 0) or None
    except Exception:
        # Fall back to the built-in reserve path. sol_usd then uses RpcClient(rpc_url),
        # which still raises if the URL is missing or invalid.
        return None


def _from_rpc(rpc):
    def bal(vault):
        res = rpc.call("getTokenAccountBalance", [vault])
        return float(res["value"]["uiAmountString"])
    sol, usdc = bal(SOL_VAULT), bal(USDC_VAULT)
    if not sol or sol <= 0 or not usdc or usdc <= 0:
        raise QuoteError("on-chain SOL/USDC reserves unavailable")
    return usdc / sol


def sol_usd(rpc=None, now=None, rpc_url=None):
    """USD per SOL from Raydium pool reserves (or solwhale_pro.prices if importable)."""
    if os.environ.get("SWP_PRO_ROOT"):
        p = _from_pro(rpc_url)
        if p:
            return p
    if rpc is None:
        from .rpc import RpcClient
        rpc = RpcClient(rpc_url)
    return _from_rpc(rpc)


def quote_sol(cfg, usdc_atomic, rpc=None, now=None, usd=None):
    """Return the SOL amount (lamports) due for a USDC list price, plus quote metadata."""
    now = int(now or time.time())
    usd = float(usd if usd is not None else sol_usd(rpc, rpc_url=cfg.rpc_url))
    if usd <= 0:
        raise QuoteError("SOL/USD quote was zero or missing")
    sol_atomic = int(round(usdc_atomic / usd * (10 ** 9) / (10 ** cfg.usdc_decimals)))
    if sol_atomic <= 0:
        raise QuoteError("quoted SOL amount is zero")
    return {
        "usd": usd,
        "amount_atomic": sol_atomic,
        "expires_at": now + cfg.sol_quote_seconds,
        "source": SOURCE,
    }
