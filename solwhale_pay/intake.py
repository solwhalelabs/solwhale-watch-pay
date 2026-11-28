"""Import orders created by the online checkout (the order Worker) into the order store.

The Worker emails a signed block for every order to the intake inbox. An operator (or a routine)
pipes that email into `python3 -m solwhale_pay import-order`. This module:

* finds the `-----BEGIN SWL ORDER v1-----` block and its `sig:` line,
* verifies the Ed25519 signature with the Worker's public key ($SWP_ORDER_PUBKEY, 64 hex chars;
  public, not a secret), so a forged email cannot create an order or change an amount,
* re-checks every field against this repo's own locked price list and Sales allowlist
  (the USDC amount must equal the configured price exactly; a SOL amount must equal the
  amount the Worker's own quote implies, within the 0.5 SOL cap),
* inserts a pending order with the Worker's order ID and Solana Pay reference.

The existing poller then matches payments exactly as for CLI orders: by the reference or the
order-ID memo, finalized only, Sales address only, never by amount alone. Nothing here reads a
mailbox, sends email, signs, or sends a transaction.
"""
import base64
import json
import math
import os
import re
import sqlite3
import time

from .base58 import is_valid_pubkey
from .ed25519 import verify as ed25519_verify
from . import cc as cc_mod
from .orders import CONTACT_RE, _rand

BEGIN, END = "-----BEGIN SWL ORDER v1-----", "-----END SWL ORDER v1-----"
CC_BEGIN, CC_END = "-----BEGIN SWL CCREQ v1-----", "-----END SWL CCREQ v1-----"
TX_BEGIN, TX_END = "-----BEGIN SWL TXHINT v1-----", "-----END SWL TXHINT v1-----"
FIELDS = ("order_id", "chain", "product", "currency", "amount", "amount_atomic", "token", "recipient",
          "reference", "memo", "target", "email", "payer", "created_at", "expires_at", "quote_usd",
          "quote_expires_at")
ORDER_ID_RE = re.compile(r"^SWP-[A-Z0-9]{8}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")
MAX_SOL_LAMPORTS = 500_000_000          # same cap as the Worker and wallet-pay-core.js
CC_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")
CC_MAX_SOL_LAMPORTS = 100_000_000_000   # 100 SOL ceiling, same as the Worker
ORDER_TTL = 24 * 3600
QUOTE_TTL = 15 * 60
FUTURE_SKEW = 300


class IntakeError(Exception):
    pass


def public_key(raw=None):
    v = (raw if raw is not None else os.environ.get("SWP_ORDER_PUBKEY", "")).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", v):
        raise IntakeError("SWP_ORDER_PUBKEY is not set to the Worker's 64-hex-char Ed25519 public key")
    return bytes.fromhex(v)


def email_text(raw):
    """The plain-text body of a saved intake email (the Worker sends base64 UTF-8 MIME). Text that
    is not a MIME message (an operator paste of the body) is returned unchanged."""
    head = raw.lstrip()[:4000]
    if not re.search(r"(?im)^content-transfer-encoding:\s*base64\s*$", head) or BEGIN in raw or CC_BEGIN in raw or TX_BEGIN in raw:
        return raw
    import email
    from email import policy
    msg = email.message_from_string(raw.lstrip(), policy=policy.default)
    parts = [p for p in msg.walk() if p.get_content_type() == "text/plain"] or [msg]
    try:
        return "\n".join(p.get_content() for p in parts)
    except (LookupError, ValueError, UnicodeDecodeError):
        raise IntakeError("could not decode the email body")


def has_block(text, begin):
    return begin in text


def _block(text, begin, end):
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    i = t.find(begin)
    if i < 0:
        raise IntakeError("no signed order block found")
    if t.find(begin, i + 1) >= 0:
        raise IntakeError("more than one block in this message; import them one at a time")
    j = t.find(end, i)
    if j < 0:
        raise IntakeError("order block is not terminated")
    body = t[i + len(begin):j].strip("\n")
    rest = t[j + len(end):]
    m = re.match(r"\s*sig:\s*((?:[0-9a-f]\s*){128})", rest)
    if not m:
        raise IntakeError("signature line missing")
    sig = re.sub(r"\s+", "", m.group(1))
    return body, bytes.fromhex(sig)


def _fields(body, names):
    out = {}
    lines = [ln.rstrip(" \t") for ln in body.split("\n")]
    if len(lines) != len(names):
        raise IntakeError("order block has the wrong number of fields")
    for name, line in zip(names, lines):
        prefix = name + ": "
        if not line.startswith(prefix):
            raise IntakeError(f"expected field {name!r}")
        out[name] = line[len(prefix):]
    return out, "\n".join(lines)


def parse_order_email(text, pubkey):
    """Return the verified field dict, or raise IntakeError."""
    body, sig = _block(text, BEGIN, END)
    fields, canonical = _fields(body, FIELDS)
    if not ed25519_verify(pubkey, ("swl-order-v1\n" + canonical).encode(), sig):
        raise IntakeError("signature does not verify; not imported")
    return {k: (None if v == "-" else v) for k, v in fields.items()}


def parse_ccreq(text, pubkey):
    """Contract Check request details block (base64url JSON line), verified and re-validated."""
    body, sig = _block(text, CC_BEGIN, CC_END)
    line = body.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,40000}", line):
        raise IntakeError("bad request block")
    if not ed25519_verify(pubkey, ("swl-ccreq-v1\n" + line).encode(), sig):
        raise IntakeError("signature does not verify; not imported")
    try:
        req = json.loads(base64.urlsafe_b64decode(line + "=" * (-len(line) % 4)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise IntakeError("bad request block")
    tiers = {"quick": "cc_quick", "standard": "cc_standard", "custom": "cc_custom"}
    if not isinstance(req, dict) or not ORDER_ID_RE.match(str(req.get("order_id"))) or tiers.get(req.get("tier")) != req.get("product"):
        raise IntakeError("bad request fields")
    if not CC_EMAIL_RE.match(str(req.get("contact_email"))) or len(req["contact_email"]) > 254:
        raise IntakeError("bad contact email")
    if not isinstance(req.get("repo_or_address"), str) or not (0 < len(req["repo_or_address"]) <= 2048):
        raise IntakeError("bad repo_or_address")
    if len(req.get("notes") or "") > 4000 or len(req.get("telegram_handle") or "") > 64:
        raise IntakeError("field too long")
    if req.get("registry_opt_in") is True:
        if not (req.get("registry_opt_in_confirmation") or "").strip() or len(req["registry_opt_in_confirmation"]) > 2000:
            raise IntakeError("registry opt-in without a written confirmation")
    else:
        req["registry_opt_in"], req["registry_opt_in_confirmation"] = False, None
    if req.get("accept_disclaimer") is not True:
        raise IntakeError("disclaimer not accepted")
    return req


def parse_txhint_email(text, pubkey):
    body, sig = _block(text, TX_BEGIN, TX_END)
    fields, canonical = _fields(body, ("order_id", "chain", "tx"))
    if not ed25519_verify(pubkey, ("swl-txhint-v1\n" + canonical).encode(), sig):
        raise IntakeError("signature does not verify; not imported")
    if not ORDER_ID_RE.match(fields["order_id"]):
        raise IntakeError("bad order ID")
    return fields


def _int(v, name):
    if v is None or not re.fullmatch(r"\d{1,20}", v):
        raise IntakeError(f"{name} is not an integer")
    return int(v)


def lamports_for(usdc_atomic, usd, usdc_decimals=6):
    """Same formula and rounding as the Worker (JS Math.round: half rounds up)."""
    return int(math.floor(usdc_atomic / usd * 1e9 / (10 ** usdc_decimals) + 0.5))


def validate_solana(cfg, f, now=None, store=None):
    """Check a verified block against this repo's config. Returns an order row for Store.insert_order.
    The email may be "-" only for a re-quote or a Custom acceptance (the store already has it)."""
    now = int(now or time.time())
    if f["chain"] != "solana":
        raise IntakeError("not a Solana order")
    oid = f["order_id"] or ""
    if not ORDER_ID_RE.match(oid) or f["memo"] != oid:
        raise IntakeError("bad order ID or memo")
    if f["recipient"] != cfg.recipient:
        raise IntakeError("recipient is not this checkout's Sales address")
    tier = cfg.tiers.get(f["product"] or "")
    if not tier:
        raise IntakeError("unknown product")
    cur = f["currency"]
    if cur not in ("USDC", "SOL"):
        raise IntakeError("currency must be USDC or SOL")
    if not is_valid_pubkey(f["reference"] or "") or f["reference"] == cfg.recipient:
        raise IntakeError("bad reference")
    is_cc = tier.get("service") == "contract_check"
    need = tier.get("needs_subject")
    target = f["target"]
    partial = f["email"] is None and target is None    # a re-quote or Custom acceptance: details are on file
    if need and not partial:
        if not (target and is_valid_pubkey(target)):
            raise IntakeError("this product needs a valid wallet or mint address")
    elif target is not None:
        raise IntakeError("this product takes no target")
    email = f["email"]
    if email is not None:
        ok = (CC_EMAIL_RE.match(email) and len(email) <= 254) if is_cc else \
            (EMAIL_RE.match(email) and CONTACT_RE.match(email) and len(email) <= 64)
        if not ok:
            raise IntakeError("bad delivery email")
    if f["payer"] is not None:
        raise IntakeError("payer is only used for EVM orders")
    created = _int(f["created_at"], "created_at")
    expires = _int(f["expires_at"], "expires_at")
    if created > now + FUTURE_SKEW:
        raise IntakeError("order is dated in the future")
    amount = _int(f["amount_atomic"], "amount_atomic")
    price = cfg.price_usdc_atomic(f["product"])
    if tier.get("quoted"):
        if store is None:
            raise IntakeError("a quoted order needs the order store")
        price, _row = cc_mod.custom_quote_atomic(store, oid, created)
        if price is None:
            raise IntakeError("no approved, unexpired quote for this order")
    row = {}
    if cur == "USDC":
        if f["token"] != cfg.usdc_mint:
            raise IntakeError("USDC order must name the USDC mint")
        if amount != price:
            raise IntakeError("USDC amount is not the locked price for this product")
        if expires != created + ORDER_TTL or f["quote_usd"] is not None or f["quote_expires_at"] is not None:
            raise IntakeError("USDC order timing does not match the checkout rules")
    else:
        if f["token"] is not None:
            raise IntakeError("SOL order must not name a token")
        try:
            usd = float(f["quote_usd"])
        except (TypeError, ValueError):
            raise IntakeError("SOL order has no quote")
        if not (1 < usd < 100000) or not math.isfinite(usd):
            raise IntakeError("SOL quote out of range")
        qexp = _int(f["quote_expires_at"], "quote_expires_at")
        session_end = created + ORDER_TTL if is_cc else qexp     # Contract Check: 24h session, 15-min SOL quote
        if qexp != created + QUOTE_TTL or expires != session_end:
            raise IntakeError("SOL quote timing does not match the 15-minute rule")
        cap = CC_MAX_SOL_LAMPORTS if is_cc else MAX_SOL_LAMPORTS
        if amount != lamports_for(price, usd, cfg.usdc_decimals) or not (0 < amount <= cap):
            raise IntakeError("SOL amount does not match the quoted price")
        row = {"sol_quote_usd": f["quote_usd"], "sol_quote_expires_at": qexp,
               "sol_quote_source": "raydium_sol_usdc_reserves"}
    prefix = cfg.raw.get("delivery", {}).get("access_code_prefix", "SWP")
    return {
        "id": oid, "tier_id": f["product"], "currency": cur, "amount_atomic": amount, "unique_atomic": None,
        "reference": f["reference"], "contact": email, "subject": target if need else None,
        "webhook_url": None, "created_at": created, "expires_at": expires,
        "access_code": f"{prefix}-{_rand(4)}-{_rand(4)}-{_rand(4)}-{_rand(4)}",
        "source": "web", "_partial": partial, **row,
    }


def import_order(cfg, store, text, pubkey=None, now=None):
    """Verify, validate and insert. Handles a Contract Check request block (CCREQ), an order block,
    or both. Idempotent. A later block for the same pending order (a SOL re-quote, or the Custom
    acceptance) replaces its payment details. Returns a status dict."""
    pk = pubkey if pubkey is not None else public_key()
    text = email_text(text)
    out = {}
    if has_block(text, CC_BEGIN):
        req = parse_ccreq(text, pk)
        out["request"] = "imported" if cc_mod.insert_request(store, req, now=now) else "already_imported"
        out["order_id"] = req["order_id"]
        out["state"] = cc_mod.get(store, req["order_id"])["state"]
    if not has_block(text, BEGIN):
        if not out:
            raise IntakeError("no signed order block found")
        return out
    f = parse_order_email(text, pk)
    if f["chain"] != "solana":
        try:
            from .evm import import_evm_order
        except ImportError:
            raise IntakeError("EVM orders are not enabled in this version")
        return {**out, **import_evm_order(cfg, store, f, now=now)}
    row = validate_solana(cfg, f, now=now, store=store)
    partial = row.pop("_partial")
    existing = store.get_order(row["id"])
    if existing:
        same = (existing["reference"] == row["reference"] and existing["amount_atomic"] == row["amount_atomic"]
                and existing["tier_id"] == row["tier_id"] and existing["currency"] == row["currency"])
        if same:
            return {**out, "order_id": row["id"], "status": "already_imported"}
        if existing["status"] != "pending" or existing["tier_id"] != row["tier_id"] or row["created_at"] <= existing["created_at"]:
            raise IntakeError("an order with this ID already exists with different details")
        try:
            store.replace_payment(row)
        except sqlite3.IntegrityError:
            raise IntakeError("reference already used by another order")
        return {**out, "order_id": row["id"], "status": "payment_details_replaced", "currency": row["currency"],
                "amount_atomic": row["amount_atomic"], "expires_at": row["expires_at"]}
    if partial and cfg.tiers[row["tier_id"]].get("needs_subject"):
        raise IntakeError("a re-quote needs the original order to be imported first")
    if row["contact"] is None:
        req = cc_mod.get(store, row["id"])
        if not req:
            raise IntakeError("order has no delivery email and no matching request")
        row["contact"] = req["contact_email"]
    try:
        store.insert_order(row)
    except sqlite3.IntegrityError:
        raise IntakeError("reference already used by another order")
    cc_mod.on_order_imported(store, row, now=now)
    return {**out, "order_id": row["id"], "status": "imported", "currency": row["currency"],
            "amount_atomic": row["amount_atomic"], "expires_at": row["expires_at"]}


def import_txhint(cfg, store, verifier, text, pubkey=None):
    """A buyer's browser reported its tx for its order. Only a pointer: the tx must still carry the
    order's reference or memo and pass the usual finalized/amount/recipient checks."""
    pk = pubkey if pubkey is not None else public_key()
    text = email_text(text)
    h = parse_txhint_email(text, pk)
    if h["chain"] != "solana":
        try:
            from .evm import import_evm_txhint
        except ImportError:
            return {"ok": False, "error": "EVM orders are not enabled in this version"}
        return import_evm_txhint(cfg, store, h)
    o = store.get_order(h["order_id"])
    if not o:
        return {"ok": False, "error": "unknown order; import the order email first"}
    if o["status"] != "pending":
        return {"ok": True, "status": o["status"], "note": "order is not pending"}
    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{64,90}", h["tx"]):
        return {"ok": False, "error": "bad signature format"}
    if store.signature_used(h["tx"]):
        return {"ok": True, "status": o["status"], "note": "signature already recorded"}
    return verifier.check_hinted_signature(o, h["tx"])
