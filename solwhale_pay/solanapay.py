"""Solana Pay transfer-request URLs (https://docs.solanapay.com/spec). Pure string building."""
from decimal import Decimal
from urllib.parse import quote


def amount_to_str(atomic: int, decimals: int) -> str:
    """Atomic integer -> plain decimal string, no exponent, trailing zeros trimmed."""
    d = Decimal(atomic).scaleb(-decimals)
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def str_to_atomic(s: str, decimals: int) -> int:
    d = Decimal(s)
    scaled = d.scaleb(decimals)
    if scaled != scaled.to_integral_value() or d <= 0:
        raise ValueError("amount must be positive and fit the token's decimals")
    return int(scaled)


def build_url(recipient, amount_atomic, decimals, reference, spl_token=None,
              label=None, message=None, memo=None) -> str:
    params = [("amount", amount_to_str(amount_atomic, decimals))]
    if spl_token:
        params.append(("spl-token", spl_token))
    params.append(("reference", reference))
    if label:
        params.append(("label", label))
    if message:
        params.append(("message", message))
    if memo:
        params.append(("memo", memo))
    return "solana:" + recipient + "?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in params)
