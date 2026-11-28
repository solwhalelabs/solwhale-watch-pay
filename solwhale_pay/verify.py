"""Read-only on-chain payment verification.

Matching is by Solana Pay reference key or order-ID memo ONLY. There is no amount-based matching path.
After a reference or memo match, the amount is validated: underpayment goes to needs_review;
overpayment is accepted and credited. A payment with neither reference nor memo is not auto-matched;
an operator may attach its signature for manual review (never auto-unlocked).

Both paths require: finalized, tx succeeded, correct recipient + mint, block time not before the order,
and a signature that has never settled an order before (enforced by a DB primary key).
"""
import re
import threading
import time

from . import delivery as delivery_mod
from .base58 import b58decode
from .credit import credit_for, credit_note
from .rpc import RpcError

MEMO_PROGRAMS = {"MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr", "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo"}
ORDER_ID_RE = re.compile(r"SWP-[A-Z0-9]{6,16}")
# Whole memo or a complete token, not a substring of a longer identifier.
ORDER_ID_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9-])(SWP-[A-Z0-9]{6,16})(?![A-Za-z0-9-])")


def memo_order_ids(tx):
    """Order IDs found in any SPL Memo instruction (top-level or inner).

    A memo matches only if the full memo text (stripped) is the order ID, or the ID
    appears as a complete token — not as a substring of a longer string.
    """
    insts = list(((tx.get("transaction") or {}).get("message") or {}).get("instructions", []))
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        insts += inner.get("instructions", [])
    found = []
    for ins in insts:
        text = None
        if ins.get("program") == "spl-memo" and isinstance(ins.get("parsed"), str):
            text = ins["parsed"]
        elif ins.get("programId") in MEMO_PROGRAMS and ins.get("data"):
            try:
                text = b58decode(ins["data"]).decode("utf-8", "ignore")
            except ValueError:
                pass
        if not text:
            continue
        stripped = text.strip()
        if ORDER_ID_RE.fullmatch(stripped):
            found.append(stripped)
        else:
            found += ORDER_ID_TOKEN_RE.findall(text)
    return found


def _keys(tx):
    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in msg.get("accountKeys", [])]
    la = (tx.get("meta") or {}).get("loadedAddresses") or {}
    extra = list(la.get("writable", [])) + list(la.get("readonly", []))
    meta = tx.get("meta") or {}
    if extra and len(keys) < len(meta.get("preBalances", [])):
        keys += extra
    return keys


def parse_payment(tx, cfg, currency):
    """Net amount (atomic units) received by cfg.recipient in this tx, or None. Pure function."""
    if not tx or not tx.get("meta") or tx["meta"].get("err") is not None:
        return None
    meta, keys = tx["meta"], _keys(tx)
    payer = keys[0] if keys else None
    if currency == "SOL":
        if cfg.recipient not in keys:
            return None
        i = keys.index(cfg.recipient)
        delta = meta["postBalances"][i] - meta["preBalances"][i]
        mint = None
    else:
        def tot(entries):
            return sum(int(e["uiTokenAmount"]["amount"]) for e in entries or []
                       if e.get("owner") == cfg.recipient and e.get("mint") == cfg.usdc_mint)
        delta = tot(meta.get("postTokenBalances")) - tot(meta.get("preTokenBalances"))
        mint = cfg.usdc_mint
    if delta <= 0:
        return None
    return {"amount": delta, "payer": payer, "block_time": tx.get("blockTime"), "mint": mint, "keys": keys}


def _is_evm(order):
    """Base USDC orders (source "web-evm:*") are settled by evm.EvmVerifier, never by the Solana checks."""
    return (order.get("source") or "").startswith("web-evm")


class Verifier:
    def __init__(self, cfg, store, rpc, on_paid=None, log=print, clock=time.time):
        self.cfg, self.store, self.rpc, self.log, self.clock = cfg, store, rpc, log, clock
        self.on_paid = on_paid or (lambda order: delivery_mod.deliver(cfg, order, log))
        self._lock = threading.Lock()
        self._last_scan = 0.0

    # -- shared acceptance logic --
    def _accept(self, order, sig, p, method):
        now = int(self.clock())
        bt = p["block_time"]
        if bt is None or bt < order["created_at"] - self.cfg.skew:
            return False  # payment predates the order (or has no time): never match
        reasons = []
        late = bt > order["expires_at"]
        if late:
            reasons.append("paid after order expiry; manual review")
        qexp = order.get("sol_quote_expires_at")
        if order["currency"] == "SOL" and qexp and bt > int(qexp):
            late = True
            reasons.append("SOL payment arrived after the 15-minute quote expired; manual review")
        under = p["amount"] < order["amount_atomic"]
        if under:
            reasons.append(
                f"underpaid: received {p['amount']} < {order['amount_atomic']} atomic; manual review")
        review = late or under
        credit = credit_for(self.cfg, order, p["amount"]) if not under else None
        cn = credit_note(credit) if credit else None
        note_bits = list(reasons)
        if cn:
            note_bits.append(cn)
        note = " | ".join(note_bits) or None
        ok = self.store.settle(order["id"], sig, p["amount"], p["mint"], p["payer"], bt, method, now,
                               outcome="needs_review" if review else "paid",
                               note=note,
                               overpayment_atomic=(credit or {}).get("overpayment_atomic") or 0,
                               credit_json=credit if credit and credit.get("overpayment_atomic") else None)
        if ok and not review:
            fresh = self.store.get_order(order["id"])
            self.log(f"PAID {order['id']} via {method} sig={sig[:12]}.. {cn or ''}".rstrip())
            if self.cfg.tiers.get(order["tier_id"], {}).get("service") == "contract_check":
                from . import cc as cc_mod
                cc_mod.on_paid(self.store, fresh, now=now)
            self.on_paid(fresh)
            return True
        if ok and review:
            why = "underpaid" if under else "LATE/QUOTE"
            self.log(f"{why} payment for {order['id']}; marked needs_review")
        return False

    def check_reference(self, order):
        """Path 1. Returns True if the order became paid."""
        self.store.touch(order["id"], self.clock())
        cur = order["currency"]
        for s in self.rpc.get_signatures_for_address(order["reference"], limit=10):
            sig = s["signature"]
            if s.get("err") is not None or s.get("confirmationStatus", "finalized") != "finalized":
                continue
            if self.store.signature_used(sig):
                continue
            tx = self.rpc.get_transaction(sig)
            if tx is None:
                continue
            p = parse_payment(tx, self.cfg, cur)
            if not p or order["reference"] not in p["keys"]:
                continue
            if self._accept(order, sig, p, "reference"):
                return True
            if self.store.get_order(order["id"])["status"] != "pending":
                return False  # underpaid/late already recorded as needs_review
        return False

    def _sources(self, currency):
        if currency == "SOL":
            return [self.cfg.recipient]
        key = "ata:" + self.cfg.usdc_mint
        cached = self.store.kv_get(key)
        if cached:
            return cached.split(",")
        accts = self.rpc.get_token_accounts_by_owner(self.cfg.recipient, self.cfg.usdc_mint)
        if accts:
            self.store.kv_set(key, ",".join(accts))
        return accts

    def scan_memo(self):
        """Scan incoming transfers to the receiving account(s) for a memo carrying the order ID."""
        paid = 0
        for cur in ("SOL", "USDC"):
            pend = [o for o in self.store.pending() if o["currency"] == cur and not _is_evm(o)]
            if not pend:
                continue
            by_id = {o["id"]: o for o in pend}
            t0 = min(o["created_at"] for o in pend) - self.cfg.skew
            for addr in self._sources(cur):
                paid += self._scan_address(addr, cur, by_id, t0)
        return paid

    def _scan_address(self, addr, cur, by_id, t0):
        ckey = "cursor:" + addr
        cursor = self.store.kv_get(ckey)
        newest, before, paid, hold_cursor = None, None, 0, False
        for _page in range(5):
            sigs = self.rpc.get_signatures_for_address(addr, limit=50, before=before, until=cursor)
            if not sigs:
                break
            if newest is None:
                newest = sigs[0]["signature"]
            for s in sigs:
                if s.get("blockTime") and s["blockTime"] < t0:
                    continue
                status = s.get("confirmationStatus")
                if s.get("err") is not None:
                    continue
                if status is not None and status != "finalized":
                    hold_cursor = True  # do not advance the cursor past a not-yet-finalized sig
                    continue
                if self.store.signature_used(s["signature"]):
                    continue
                tx = self.rpc.get_transaction(s["signature"])
                if tx is None:
                    raise RpcError("transaction not available yet; cursor not advanced")
                p = parse_payment(tx, self.cfg, cur)
                if not p:
                    continue
                order = None
                for oid in memo_order_ids(tx):
                    o = by_id.get(oid)
                    if o:
                        order = o
                        break
                if not order:
                    continue
                if self._accept(order, s["signature"], p, "memo"):
                    paid += 1
                by_id.pop(order["id"], None)
            if len(sigs) < 50 or (sigs[-1].get("blockTime") or 0) < t0:
                break
            before = sigs[-1]["signature"]
        if newest and not hold_cursor:
            self.store.kv_set(ckey, newest)
        return paid

    def run_once(self):
        """One full pass: expire stale orders, reference-check each pending order, memo scan."""
        self.store.expire_old(int(self.clock()), self.cfg.grace_seconds)
        n = 0
        with self._lock:
            for o in self.store.pending():
                if _is_evm(o):
                    continue
                try:
                    n += 1 if self.check_reference(o) else 0
                except RpcError as e:
                    self.log(f"rpc error checking {o['id']}: {e}")
            try:
                n += self.scan_memo()
            except RpcError as e:
                self.log(f"rpc error in memo scan: {e}")
            self._last_scan = self.clock()
        return n

    def refresh(self, order_id, min_interval=8, scan_interval=10):
        """Throttled on-demand check used by the status endpoint."""
        o = self.store.get_order(order_id)
        if not o or o["status"] != "pending" or _is_evm(o):
            return o
        with self._lock:
            now = self.clock()
            try:
                if now - (o["last_checked"] or 0) >= min_interval:
                    self.check_reference(o)
                if self.store.get_order(order_id)["status"] == "pending" and now - self._last_scan >= scan_interval:
                    self._last_scan = now
                    self.scan_memo()
            except RpcError as e:
                self.log(f"rpc error refreshing {order_id}: {e}")
        return self.store.get_order(order_id)

    def check_hinted_signature(self, order, signature):
        """A signature reported by the buyer's browser (online checkout). Treated only as a pointer:
        it must be finalized, pay the Sales address in the order's currency, and carry this order's
        reference or memo. Otherwise nothing is recorded (no needs_review from an unverified hint)."""
        with self._lock:
            tx = self.rpc.get_transaction(signature)
            if tx is None:
                return {"ok": False, "error": "transaction not found or not finalized yet"}
            p = parse_payment(tx, self.cfg, order["currency"])
            if not p:
                return {"ok": False, "error": "transaction is not a payment to the Sales address in this currency"}
            has_ref = order["reference"] in p["keys"]
            has_memo = order["id"] in memo_order_ids(tx)
            if not (has_ref or has_memo):
                return {"ok": False, "error": "transaction does not carry this order's reference or memo"}
            paid = self._accept(order, signature, p, "reference" if has_ref else "memo")
            row = self.store.get_order(order["id"])
            return {"ok": True, "status": row["status"], "auto_unlocked": bool(paid)}

    def attach_signature(self, order_id, signature, operator_note=None):
        """Operator-assisted review of a pasted transaction signature.

        If the tx carries this order's reference or memo, the usual amount rules apply
        (underpay -> needs_review, sufficient amount may auto-unlock).
        If it has neither, the payment is recorded as needs_review with an operator note
        and is never auto-unlocked, even when the amount matches.
        """
        o = self.store.get_order(order_id)
        if not o or o["status"] != "pending":
            return {"ok": False, "error": "unknown or not pending"}
        if self.store.signature_used(signature):
            return {"ok": False, "error": "signature already used"}
        tx = self.rpc.get_transaction(signature)
        p = parse_payment(tx, self.cfg, o["currency"]) if tx else None
        if not p:
            return {"ok": False, "error": "transaction is not a matching payment to our recipient"}
        has_ref = o["reference"] in p["keys"]
        has_memo = o["id"] in memo_order_ids(tx)
        if has_ref or has_memo:
            paid = self._accept(o, signature, p, "reference" if has_ref else "memo")
            row = self.store.get_order(order_id)
            return {"ok": True, "status": row["status"], "auto_unlocked": bool(paid)}
        # No reference or memo: manual review only; never auto-unlock.
        now = int(self.clock())
        note = operator_note or (
            "pasted signature has no reference or memo; manual review; not auto-unlocked")
        ok = self.store.settle(o["id"], signature, p["amount"], p["mint"], p["payer"],
                               p["block_time"], "pasted_sig", now,
                               outcome="needs_review", note=note)
        row = self.store.get_order(order_id)
        return {"ok": bool(ok), "status": row["status"] if row else None, "auto_unlocked": False,
                "error": None if ok else "could not record signature"}
