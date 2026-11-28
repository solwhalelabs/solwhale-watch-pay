"""Contract Check requests: states, quotes and the clock. Operator tooling only; never sends email,
signs transactions or moves funds.

States (data model; the public page shows only the customer-facing ones):
  submitted -> scoping -> quote_approval (INTERNAL: CEO approves the quote; never shown publicly)
  -> quote_ready (scope, USDC price, delivery time; valid 7 days) -> accepted -> payment_pending -> paid
  Side states: declined, expired, needs_tier_change (code well over the tier limit; the delivery
  clock does not start, or is paused, until it is resolved).
Quick and Standard requests start at payment_pending (the fixed price is paid at checkout).

The delivery clock starts when the request is paid AND its scope is accepted (Quick/Standard: the
tier scope at checkout; Custom: the accepted quote) AND it is not in needs_tier_change.
"""
import base64
import json
import os
import re
import time
from pathlib import Path

from .ed25519 import public_from_seed, sign
from .solanapay import str_to_atomic

STATES = ("submitted", "scoping", "quote_approval", "quote_ready", "accepted", "payment_pending", "paid",
          "declined", "expired", "needs_tier_change")
INTERNAL_STATES = frozenset({"quote_approval"})
TRANSITIONS = {
    "submitted": {"scoping", "declined", "needs_tier_change"},
    "scoping": {"quote_approval", "declined", "needs_tier_change"},
    "quote_approval": {"quote_ready", "scoping", "declined"},
    "quote_ready": {"accepted", "expired", "declined", "scoping"},
    "accepted": {"payment_pending"},
    "payment_pending": {"paid", "expired", "declined"},
    "paid": {"needs_tier_change"},
    "needs_tier_change": {"scoping", "paid", "declined"},
    "declined": set(),
    "expired": {"scoping"},
}
QUOTE_VALID = 7 * 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS cc_requests(
  id TEXT PRIMARY KEY, product TEXT NOT NULL, tier TEXT NOT NULL, state TEXT NOT NULL,
  repo_or_address TEXT NOT NULL, contact_email TEXT NOT NULL, telegram_handle TEXT, notes TEXT,
  registry_opt_in INTEGER NOT NULL DEFAULT 0, registry_opt_in_confirmation TEXT,
  created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
  quote_usdc TEXT, quote_delivery TEXT, quote_scope TEXT, quote_issued_at INTEGER, quote_expires_at INTEGER,
  quote_approved_at INTEGER, clock_started_at INTEGER, history TEXT
);
"""


class CCError(Exception):
    pass


def ensure(store):
    with store.lock:
        store.db.executescript(SCHEMA)


def get(store, rid):
    ensure(store)
    r = store.q("SELECT * FROM cc_requests WHERE id=?", (rid,))
    return dict(r[0]) if r else None


def _hist(row, entry):
    h = json.loads(row.get("history") or "[]") if row else []
    h.append(entry)
    return json.dumps(h)


def insert_request(store, req, now=None):
    """Insert from a verified CCREQ block. Idempotent for the same id."""
    ensure(store)
    now = int(now or time.time())
    if get(store, req["order_id"]):
        return False
    if req["state"] not in ("submitted", "payment_pending"):
        raise CCError("a new request starts as submitted (Custom) or payment_pending (Quick/Standard)")
    with store.lock:
        store.db.execute(
            "INSERT INTO cc_requests(id,product,tier,state,repo_or_address,contact_email,telegram_handle,notes,"
            "registry_opt_in,registry_opt_in_confirmation,created_at,updated_at,history) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (req["order_id"], req["product"], req["tier"], req["state"], req["repo_or_address"], req["contact_email"],
             req.get("telegram_handle"), req.get("notes"), 1 if req.get("registry_opt_in") else 0,
             req.get("registry_opt_in_confirmation"), int(req["created_at"]), now,
             json.dumps([{"at": now, "state": req["state"]}])))
    return True


def set_state(store, rid, state, now=None, note=None, force_from=None):
    ensure(store)
    now = int(now or time.time())
    row = get(store, rid)
    if not row:
        raise CCError("unknown request")
    if state not in STATES:
        raise CCError("unknown state")
    cur = row["state"]
    if state == cur:
        return row
    if state not in TRANSITIONS.get(cur, set()):
        raise CCError(f"cannot go from {cur} to {state}")
    clock = row["clock_started_at"]
    if state == "paid":
        clock = now            # paid with scope accepted, and (re)started after a resolved tier change
    elif state == "needs_tier_change":
        clock = None           # the clock does not run until the tier question is resolved
    with store.lock:
        store.db.execute("UPDATE cc_requests SET state=?, updated_at=?, clock_started_at=?, history=? WHERE id=?",
                         (state, now, clock, _hist(row, {"at": now, "from": cur, "state": state, "note": note}), rid))
    return get(store, rid)


def draft_quote(store, rid, usdc, delivery, scope, cfg, now=None):
    """Record a quote and move the request to quote_approval (internal). Nothing is sent."""
    row = get(store, rid)
    if not row or row["product"] != "cc_custom":
        raise CCError("quotes are for Custom requests only")
    t = cfg.tiers["cc_custom"]
    u = str_to_atomic(usdc, cfg.usdc_decimals)
    if not re.fullmatch(r"\d+\.\d{2}", usdc):
        raise CCError("give the price with two decimals, e.g. 450.00")
    if u < str_to_atomic(t["prices"]["USDC"], 6) or u > str_to_atomic(t.get("max_quote_usdc", "5000.00"), 6):
        raise CCError("quote is outside the Custom price range")
    if not delivery or len(delivery) > 80 or not scope or len(scope) > 600:
        raise CCError("delivery (max 80 chars) and scope (max 600 chars) are required")
    if row["state"] == "scoping":
        set_state(store, rid, "quote_approval", now=now, note="quote drafted")
    elif row["state"] != "quote_approval":
        raise CCError("draft a quote from scoping")
    with store.lock:
        store.db.execute("UPDATE cc_requests SET quote_usdc=?, quote_delivery=?, quote_scope=?, quote_approved_at=NULL WHERE id=?",
                         (usdc, delivery, scope, rid))
    return get(store, rid)


def _b64url(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def load_quote_key(path=None):
    p = Path(path or os.environ.get("SWP_QUOTE_KEY_FILE") or "")
    if not str(p) or not p.is_file():
        raise CCError("SWP_QUOTE_KEY_FILE is not set to the quote signing key file (make one with cc-keygen)")
    if p.stat().st_mode & 0o077:
        raise CCError("quote key file must be mode 600")
    seed = bytes.fromhex(p.read_text().strip())
    if len(seed) != 32:
        raise CCError("quote key file is not a 32-byte hex seed")
    return seed


def keygen(path):
    """Make a quote signing key (operator only; not a wallet key). Prints nothing secret."""
    p = Path(path)
    if p.exists():
        raise CCError("key file already exists")
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    seed = os.urandom(32)
    with os.fdopen(fd, "w") as f:
        f.write(seed.hex() + "\n")
    return public_from_seed(seed).hex()


def approve_quote(store, rid, seed, now=None, base_url="https://solwhalelabs.com/contract-check/"):
    """After CEO's approval (relayed by the Team Manager): sign the quote, move to quote_ready, and
    return the customer link. The code maps to a fixed USDC amount that the Worker enforces."""
    now = int(now or time.time())
    row = get(store, rid)
    if not row or row["state"] != "quote_approval" or not row["quote_usdc"]:
        raise CCError("the request has no drafted quote awaiting approval")
    payload = {"o": rid, "u": row["quote_usdc"], "d": row["quote_delivery"], "s": row["quote_scope"],
               "i": now, "x": now + QUOTE_VALID}
    line = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    code = "q1." + line + "." + sign(seed, ("swl-quote-v1\n" + line).encode()).hex()
    set_state(store, rid, "quote_ready", now=now, note="quote approved")
    with store.lock:
        store.db.execute("UPDATE cc_requests SET quote_issued_at=?, quote_expires_at=?, quote_approved_at=? WHERE id=?",
                         (now, now + QUOTE_VALID, now, rid))
    return {"order_id": rid, "quote_code": code, "link": base_url + "#quote=" + code,
            "usdc": row["quote_usdc"], "valid_until": now + QUOTE_VALID}


def on_order_imported(store, order, now=None):
    """An order block for a Contract Check product was imported."""
    row = get(store, order["id"])
    if not row:
        return
    if row["product"] == "cc_custom" and row["state"] == "quote_ready":
        set_state(store, row["id"], "accepted", now=now, note="quote accepted online")
        set_state(store, row["id"], "payment_pending", now=now)


def on_paid(store, order, now=None):
    row = get(store, order["id"])
    if row and row["state"] == "payment_pending":
        set_state(store, row["id"], "paid", now=now, note="payment verified on-chain")


def custom_quote_atomic(store, rid, now):
    """The approved USDC amount (atomic) for a Custom order, if its quote is valid at `now`."""
    row = get(store, rid)
    if not row or row["product"] != "cc_custom" or not row["quote_approved_at"]:
        return None, None
    if row["state"] not in ("quote_ready", "accepted", "payment_pending"):
        return None, row
    if now > int(row["quote_expires_at"] or 0):
        return None, row
    return str_to_atomic(row["quote_usdc"], 6), row
