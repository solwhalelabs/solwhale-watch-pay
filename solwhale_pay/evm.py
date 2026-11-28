"""EVM payments, Phase 2: native USDC on Base, read-only. Off unless SWP_EVM_ENABLED=1.

Nothing here signs or sends anything. A payment settles an order only when a USDC `Transfer` log on the
Base USDC contract, to the Sales EVM address, carries the order's exact amount (the Worker adds 1 to 9999
micro-USDC to the list price so the amount identifies the order), from the declared payer if one was
declared, at least `confirmations` blocks deep, and the transaction hash never settled anything before.
Anything else (other amount, other token, other recipient) is never auto-matched; stray transfers to the
Sales address are logged for the operator.

RPC: free public endpoints in order (PublicNode, then mainnet.base.org). Each endpoint's chain ID is checked
(8453) before it is used. When two endpoints answer for a receipt, they must agree.
"""
import json
import re
import time
import urllib.error
import urllib.request

from .config import APPROVED_EVM_SALES, BASE_CHAIN_ID, BASE_USDC, EVM_ADDRESS_RE
from .rpc import RpcError, validate_rpc_url
from .verify import Verifier

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TX_HASH_RE = re.compile(r"^0x[0-9a-f]{64}$")
EVM_SOURCE = "web-evm:base"
MAX_UNIQUE = 9999            # micro-USDC added to the list price: at most 0.009999 USDC


def is_evm_order(order):
    return (order.get("source") or "") == EVM_SOURCE


def _hex_int(v):
    if not isinstance(v, str) or not re.fullmatch(r"0x[0-9a-fA-F]{1,64}", v):
        raise RpcError("unexpected RPC value")
    return int(v, 16)


class EvmRpc:
    """Read-only JSON-RPC client with ordered fallback. `transport(url, payload) -> dict` is injectable for tests."""

    def __init__(self, urls, chain_id=BASE_CHAIN_ID, timeout=20, transport=None):
        try:
            self.urls = [validate_rpc_url(u) for u in urls]
        except ValueError as e:
            raise RpcError(str(e)) from e
        if not self.urls:
            raise RpcError("no EVM RPC URL configured")
        self.chain_id, self.timeout = chain_id, timeout
        self._transport = transport or self._http
        self._chain_ok = set()
        self._id = 0

    @classmethod
    def from_config(cls, cfg):
        return cls(cfg.evm["rpc_urls"], chain_id=cfg.evm["chain_id"])

    def _http(self, url, payload):
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={
            "content-type": "application/json", "user-agent": "solwhale-watch-pay/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise RpcError(f"HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise RpcError(f"network error {type(e).__name__}") from None

    def _one(self, url, method, params, check_chain=True):
        self._id += 1
        data = self._transport(url, {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        if not isinstance(data, dict):
            raise RpcError(f"{method}: bad answer")
        if data.get("error"):
            raise RpcError(f"{method}: {(data['error'] or {}).get('message')}")
        if check_chain and url not in self._chain_ok:
            cid = self._one(url, "eth_chainId", [], check_chain=False)
            if _hex_int(cid) != self.chain_id:
                raise RpcError("endpoint is not on the expected chain")
            self._chain_ok.add(url)
        return data.get("result")

    def call(self, method, params):
        """First endpoint that answers."""
        last = None
        for url in self.urls:
            try:
                return self._one(url, method, params)
            except RpcError as e:
                last = e
        raise last or RpcError(method + ": failed")

    def call_two(self, method, params):
        """Answers from up to two endpoints (the first two that respond)."""
        out, last = [], None
        for url in self.urls:
            try:
                out.append(self._one(url, method, params))
            except RpcError as e:
                last = e
            if len(out) == 2:
                break
        if not out:
            raise last or RpcError(method + ": failed")
        return out

    def block_number(self):
        return _hex_int(self.call("eth_blockNumber", []))

    def block_timestamp(self, number):
        b = self.call("eth_getBlockByNumber", [hex(number), False])
        if not b:
            raise RpcError("block not available yet")
        return _hex_int(b["timestamp"])

    def get_logs(self, from_block, to_block, address, topics):
        res = self.call("eth_getLogs", [{"address": address, "fromBlock": hex(from_block),
                                         "toBlock": hex(to_block), "topics": topics}])
        if not isinstance(res, list):
            raise RpcError("eth_getLogs: bad answer")
        return res

    def receipt(self, tx_hash):
        """The receipt, or None if no endpoint knows the transaction. With two endpoints answering, they must agree."""
        answers = self.call_two("eth_getTransactionReceipt", [tx_hash])
        if all(a is None for a in answers):
            return None
        if any(a is None for a in answers):
            raise RpcError("endpoints disagree about this transaction; retry later")
        if len(answers) == 2 and _receipt_key(answers[0]) != _receipt_key(answers[1]):
            raise RpcError("endpoints disagree about this receipt; retry later")
        return answers[0]


def _receipt_key(r):
    logs = [(str(l.get("address", "")).lower(), [str(t).lower() for t in l.get("topics", [])], str(l.get("data", "")).lower(),
             str(l.get("logIndex", ""))) for l in r.get("logs", [])]
    return json.dumps([r.get("status"), str(r.get("blockHash", "")).lower(), str(r.get("blockNumber")), logs])


def parse_transfer(log, usdc=BASE_USDC):
    """A USDC Transfer log -> {"from","to","value","tx","block","index"}, or None for anything else."""
    try:
        if log.get("removed") or str(log["address"]).lower() != usdc:
            return None
        t = [str(x).lower() for x in log["topics"]]
        if len(t) != 3 or t[0] != TRANSFER_TOPIC or not all(re.fullmatch(r"0x[0-9a-f]{64}", x) for x in t):
            return None
        data = str(log["data"]).lower()
        if not re.fullmatch(r"0x[0-9a-f]{64}", data):
            return None
        return {"from": "0x" + t[1][-40:], "to": "0x" + t[2][-40:], "value": int(data, 16),
                "tx": str(log["transactionHash"]).lower(), "block": _hex_int(log["blockNumber"]),
                "index": _hex_int(log["logIndex"]) if log.get("logIndex") is not None else 0}
    except (KeyError, TypeError, ValueError, RpcError):
        return None


def pad_topic(address):
    return "0x" + "0" * 24 + address.lower()[2:]


class EvmVerifier(Verifier):
    """Settles Base USDC orders. Reuses Verifier._accept (expiry, skew, needs_review, delivery)."""

    def __init__(self, cfg, store, rpc, on_paid=None, log=print, clock=time.time):
        super().__init__(cfg, store, rpc, on_paid=on_paid, log=log, clock=clock)
        self.e = cfg.evm

    # -- matching --
    def _pending(self):
        return [o for o in self.store.pending() if is_evm_order(o)]

    def _order_for(self, pend, tr):
        for o in pend:
            if o["amount_atomic"] != tr["value"]:
                continue
            if o.get("payer") and o["payer"].lower() != tr["from"]:
                continue
            return o
        return None

    def _settle(self, order, tr):
        if self.store.signature_used(tr["tx"]):
            return False
        bt = self.rpc.block_timestamp(tr["block"])
        p = {"amount": tr["value"], "payer": tr["from"], "block_time": bt, "mint": self.e["usdc"]}
        return self._accept(order, tr["tx"], p, "evm_log")

    def _scan_range(self, pend, start, end):
        """Scan [start, end] in chunks. Returns (newly_paid, last_block_done). Raises RpcError (nothing lost: callers
        only advance their cursor after a chunk completes)."""
        paid, chunk, frm, done = 0, self.e["log_chunk"], start, start - 1
        topics = [TRANSFER_TOPIC, None, pad_topic(self.e["recipient"])]
        while frm <= end:
            to = min(frm + chunk - 1, end)
            for log in self.rpc.get_logs(frm, to, self.e["usdc"], topics):
                tr = parse_transfer(log, self.e["usdc"])
                if not tr or tr["to"] != self.e["recipient"] or tr["value"] <= 0:
                    continue
                o = self._order_for(pend, tr)
                if o is None:
                    if not self.store.signature_used(tr["tx"]):
                        self.log(f"EVM transfer to Sales matches no pending order: tx={tr['tx'][:12]}.. value={tr['value']} (operator may review)")
                    continue
                if self._settle(o, tr):
                    paid += 1
                if self.store.get_order(o["id"])["status"] != "pending":
                    pend = [x for x in pend if x["id"] != o["id"]]
            done, frm = to, to + 1
        return paid, done

    def _block_for_time(self, head, ts, now):
        """Rough block number at time ts (Base makes a block about every 2 seconds), erring early."""
        back = max(0, int((now - ts) / max(1, self.e["block_seconds"]))) + 150
        return max(0, min(head, head - back), head - self.e["max_lookback_blocks"])

    # -- polling --
    def scan(self):
        pend = self._pending()
        head = self.rpc.block_number()
        safe = head - self.e["confirmations"]
        cur_key = "evm:" + self.e["chain"] + ":cursor"
        now = int(self.clock())
        paid = 0
        # 1) Orders never checked before: look back from their creation, so a payment made before the order
        #    was imported (email lag) is still found.
        fresh = [o for o in pend if not o.get("last_checked")]
        if fresh:
            t0 = min(o["created_at"] for o in fresh) - self.cfg.skew - 600
            start = self._block_for_time(head, t0, now)
            if start <= safe:
                n, _ = self._scan_range(pend, start, safe)
                paid += n
            for o in fresh:
                self.store.touch(o["id"], now)
            pend = self._pending()
        # 2) New confirmed blocks since the cursor.
        cursor = self.store.kv_get(cur_key)
        if cursor is None:
            self.store.kv_set(cur_key, str(max(safe, 0)))
            return paid
        frm = int(cursor) + 1
        if pend and frm <= safe:
            end = min(safe, frm + self.e["log_chunk"] * self.e["max_chunks_per_poll"] - 1)
            while frm <= end:
                to = min(frm + self.e["log_chunk"] - 1, end)
                n, done = self._scan_range(pend, frm, to)
                paid += n
                self.store.kv_set(cur_key, str(done))
                pend = self._pending()
                if not pend:
                    break
                frm = done + 1
        elif not pend and frm <= safe:
            self.store.kv_set(cur_key, str(safe))      # nothing waiting: skip ahead
        return paid

    def run_once(self):
        self.store.expire_old(int(self.clock()), self.cfg.grace_seconds)
        with self._lock:
            try:
                n = self.scan()
            except RpcError as e:
                self.log(f"EVM rpc error: {e}")
                n = 0
            self._last_scan = self.clock()
        return n

    # -- a buyer-submitted transaction hash: only a pointer --
    def check_hinted_tx(self, order, tx_hash):
        """The buyer's browser gave a transaction hash for this order. The same rules as the scan apply.
        A hash that does not match records nothing (so nobody can burn another buyer's transaction)."""
        tx_hash = (tx_hash or "").lower()
        if not TX_HASH_RE.match(tx_hash):
            return {"ok": False, "error": "bad transaction hash"}
        if self.store.signature_used(tx_hash):
            return {"ok": True, "status": order["status"], "note": "transaction already recorded"}
        with self._lock:
            r = self.rpc.receipt(tx_hash)
            if r is None:
                return {"ok": False, "error": "transaction not found yet"}
            if r.get("status") != "0x1":
                return {"ok": False, "error": "transaction did not succeed"}
            bn = _hex_int(r["blockNumber"])
            head = self.rpc.block_number()
            if head - bn < self.e["confirmations"]:
                return {"ok": False, "error": "not confirmed yet",
                        "blocks_to_wait": self.e["confirmations"] - (head - bn)}
            for log in r.get("logs", []):
                tr = parse_transfer(log, self.e["usdc"])
                if not tr or tr["to"] != self.e["recipient"] or tr["value"] != order["amount_atomic"]:
                    continue
                if order.get("payer") and order["payer"].lower() != tr["from"]:
                    continue
                tr["tx"] = tx_hash
                paid = self._settle(order, tr)
                return {"ok": True, "status": self.store.get_order(order["id"])["status"], "auto_unlocked": bool(paid)}
        return {"ok": False, "error": "transaction does not pay this order's exact amount to the Sales address"}


# ---- intake (called from intake.import_order / import_txhint for chain != "solana") ----
def _disabled():
    from .intake import IntakeError
    return IntakeError("EVM orders are not enabled in this version")


def import_evm_order(cfg, store, f, now=None):
    """Validate a verified (signed) Base order block against this repo's config and insert it."""
    from .base58 import is_valid_pubkey
    from . import intake as I
    from .orders import CONTACT_RE, _rand
    if not cfg.evm_enabled:
        raise _disabled()
    e, now = cfg.evm, int(now or time.time())
    if f["chain"] != e["chain"]:
        raise I.IntakeError("not a Base order")
    oid = f["order_id"] or ""
    if not I.ORDER_ID_RE.match(oid) or f["memo"] != oid:
        raise I.IntakeError("bad order ID or memo")
    if (f["recipient"] or "").lower() != e["recipient"] or e["recipient"] != APPROVED_EVM_SALES:
        raise I.IntakeError("recipient is not this checkout's Sales EVM address")
    if f["currency"] != "USDC" or (f["token"] or "").lower() != e["usdc"]:
        raise I.IntakeError("Base orders are USDC only, on Circle's USDC contract")
    tier = cfg.tiers.get(f["product"] or "")
    if not tier or tier.get("service") == "contract_check" or tier.get("quoted"):
        raise I.IntakeError("this product cannot be paid on Base")
    if f["reference"] is not None or f["quote_usd"] is not None or f["quote_expires_at"] is not None:
        raise I.IntakeError("a Base order carries no Solana reference or SOL quote")
    need, target = tier.get("needs_subject"), f["target"]
    if need:
        if not (target and is_valid_pubkey(target)):
            raise I.IntakeError("this product needs a valid wallet or mint address")
    elif target is not None:
        raise I.IntakeError("this product takes no target")
    email = f["email"]
    if not (email and I.EMAIL_RE.match(email) and CONTACT_RE.match(email) and len(email) <= 64):
        raise I.IntakeError("bad delivery email")
    payer = f["payer"]
    if payer is not None:
        if not EVM_ADDRESS_RE.match(payer) or payer.lower() in (e["recipient"], "0x" + "0" * 40):
            raise I.IntakeError("bad payer address")
        payer = payer.lower()
    created, expires = I._int(f["created_at"], "created_at"), I._int(f["expires_at"], "expires_at")
    if created > now + I.FUTURE_SKEW:
        raise I.IntakeError("order is dated in the future")
    if expires != created + I.ORDER_TTL:
        raise I.IntakeError("order timing does not match the checkout rules")
    amount = I._int(f["amount_atomic"], "amount_atomic")
    price = cfg.price_usdc_atomic(f["product"])
    if not (1 <= amount - price <= MAX_UNIQUE):
        raise I.IntakeError("amount is not the list price plus the order's identifying amount")
    existing = store.get_order(oid)
    if existing:
        if existing["amount_atomic"] == amount and existing["tier_id"] == f["product"] and is_evm_order(existing):
            return {"order_id": oid, "status": "already_imported"}
        raise I.IntakeError("an order with this ID already exists with different details")
    prefix = cfg.raw.get("delivery", {}).get("access_code_prefix", "SWP")
    row = {
        "id": oid, "tier_id": f["product"], "currency": "USDC", "amount_atomic": amount, "unique_atomic": amount,
        "reference": "evm:" + oid, "contact": email, "subject": target if need else None, "webhook_url": None,
        "created_at": created, "expires_at": expires, "payer": payer, "source": EVM_SOURCE,
        "access_code": f"{prefix}-{_rand(4)}-{_rand(4)}-{_rand(4)}-{_rand(4)}",
    }
    import sqlite3
    try:
        store.insert_order(row)
    except sqlite3.IntegrityError:
        raise I.IntakeError("another open order already uses this exact amount")
    return {"order_id": oid, "status": "imported", "currency": "USDC", "chain": e["chain"],
            "amount_atomic": amount, "expires_at": expires}


def import_evm_txhint(cfg, store, h, rpc=None, verifier=None):
    """A buyer's transaction hash for a Base order (already signature-checked by intake)."""
    if not cfg.evm_enabled:
        return {"ok": False, "error": "EVM orders are not enabled in this version"}
    o = store.get_order(h["order_id"])
    if not o:
        return {"ok": False, "error": "unknown order; import the order email first"}
    if not is_evm_order(o) or h["chain"] != cfg.evm["chain"]:
        return {"ok": False, "error": "this order is not a Base order"}
    if o["status"] != "pending":
        return {"ok": True, "status": o["status"], "note": "order is not pending"}
    v = verifier or EvmVerifier(cfg, store, rpc or EvmRpc.from_config(cfg))
    try:
        return v.check_hinted_tx(o, h["tx"])
    except RpcError as e:
        return {"ok": False, "error": f"could not check yet: {e}"}


class CombinedVerifier:
    """Runs the Solana verifier and, when enabled, the EVM verifier. A failure of the EVM pass never stops the
    Solana pass. Everything else (status endpoint, hinted signatures, operator commands) is the Solana verifier's."""

    def __init__(self, sol, evm):
        self._sol, self._evm = sol, evm

    def run_once(self):
        n = self._sol.run_once()
        try:
            n += self._evm.run_once()
        except Exception as e:
            self._sol.log(f"EVM pass failed: {type(e).__name__}")
        return n

    def __getattr__(self, name):
        return getattr(self._sol, name)
