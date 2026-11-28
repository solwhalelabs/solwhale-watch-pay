"""Order creation. Generates a random reference pubkey (no secret exists). Order IDs are SWP-XXXXXXXX to match solwhale_pro."""
import re
import secrets
import sqlite3
import time

from .base58 import is_valid_pubkey, random_pubkey
from .solanapay import amount_to_str, build_url

_ID_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
CONTACT_RE = re.compile(r"^[A-Za-z0-9_@.\-+ ]{1,64}$")


class OrderError(Exception):
    pass


def _rand(n):
    return "".join(secrets.choice(_ID_CHARS) for _ in range(n))


def create_order(cfg, store, tier_id, currency, contact=None, subject=None, now=None,
                 webhook=None, quote=None, rpc=None):
    if tier_id not in cfg.tiers:
        raise OrderError("unknown tier")
    if currency not in ("USDC", "SOL"):
        raise OrderError("currency must be USDC or SOL")
    if contact is not None and contact != "" and not CONTACT_RE.match(contact):
        raise OrderError("contact has unsupported characters or is too long")
    tier = cfg.tiers[tier_id]
    need = tier.get("needs_subject")
    if need and not (subject and is_valid_pubkey(subject)):
        raise OrderError(f"this product needs a valid Solana {'wallet address' if need == 'wallet' else 'token mint address'}")
    if not need:
        subject = None
    if tier.get("needs_email") and not (contact and "@" in contact and CONTACT_RE.match(contact)):
        raise OrderError("this product needs a delivery email address")
    # Launch is email-only: no sold path may attach, store or call a webhook.
    if webhook not in (None, ""):
        raise OrderError("webhooks are not available at launch; alerts are email-only")
    now = int(now or time.time())
    usdc_price = cfg.price_usdc_atomic(tier_id)
    sol_meta = {}
    if currency == "SOL":
        from .quote import QuoteError, quote_sol
        try:
            q = quote if quote is not None else quote_sol(cfg, usdc_price, rpc=rpc, now=now)
        except QuoteError as e:
            raise OrderError(f"could not quote SOL: {e}")
        price = q["amount_atomic"]
        expires = min(now + cfg.ttl_seconds, int(q["expires_at"]))
        sol_meta = {"sol_quote_usd": q["usd"], "sol_quote_expires_at": q["expires_at"], "sol_quote_source": q["source"]}
    else:
        price = usdc_price
        expires = now + cfg.ttl_seconds
    prefix = cfg.raw.get("delivery", {}).get("access_code_prefix", "SWP")
    for _ in range(60):
        order = {
            "id": "SWP-" + _rand(8), "tier_id": tier_id, "currency": currency,
            "amount_atomic": price, "unique_atomic": None, "reference": random_pubkey(),
            "contact": contact or None, "subject": subject, "webhook_url": None,
            "created_at": now, "expires_at": expires,
            "access_code": f"{prefix}-{_rand(4)}-{_rand(4)}-{_rand(4)}-{_rand(4)}",
            **sol_meta,
        }
        try:
            store.insert_order(order)
            return order
        except sqlite3.IntegrityError:
            continue  # id or reference collision: retry
    raise OrderError("could not allocate an order; try again")


def payment_request(cfg, order):
    """Everything the buyer needs. All plain-transfer instructions; nothing to connect or sign for us."""
    cur = order["currency"]
    dec = cfg.decimals(cur)
    tier = cfg.tiers[order["tier_id"]]
    label = cfg.raw.get("product", {}).get("name", "SolWhale Watch")
    url = build_url(cfg.recipient, order["amount_atomic"], dec, order["reference"],
                    spl_token=cfg.usdc_mint if cur == "USDC" else None,
                    label=label, message=tier["name"], memo=order["id"])
    out = {
        "order_id": order["id"], "tier": order["tier_id"], "currency": cur,
        "recipient": cfg.recipient, "amount": amount_to_str(order["amount_atomic"], dec),
        "reference": order["reference"], "solana_pay_url": url,
        "expires_at": order["expires_at"],
    }
    if cur == "USDC":
        out["mint"] = cfg.usdc_mint
    if order.get("sol_quote_usd") is not None:
        out["sol_quote_usd"] = order["sol_quote_usd"]
        out["sol_quote_expires_at"] = order["sol_quote_expires_at"]
        out["sol_quote_source"] = order.get("sol_quote_source")
    return out
