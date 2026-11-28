"""Fixture builders: synthetic transactions in getTransaction(jsonParsed) shape + a fake RPC."""
import copy
import json

from solwhale_pay import config as config_mod
from solwhale_pay.base58 import b58encode
from solwhale_pay.store import Store
from solwhale_pay.verify import Verifier

# Recipient is loaded from the configured pay_to file (default: config/pay_to.example.json).
RECIPIENT = config_mod.load().recipient
MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PAYER = "CDf6xGYwXewzHHypf9ptYW95UR3EFoz3VWR83nwaZN4f"
RECIP_ATA = "ATAreciP1ent1111111111111111111111111111111"
T0 = 1_800_000_000


def make_cfg(*, allow_unapproved_recipient=False, **over):
    """Build a Config. Production allowlist always applies.

    allow_unapproved_recipient is test-only: it temporarily adds a fixture owner to
    this process's ALLOWED_RECIPIENTS. There is no env var or production bypass.
    """
    with open(config_mod.DEFAULT_CONFIG) as f:
        raw = json.load(f)
    raw["placeholder"] = False
    raw.update(over)
    if not allow_unapproved_recipient:
        return config_mod.Config(raw)
    rec = (over.get("payment") or raw.get("payment") or {}).get("recipient")
    extra = {rec} if rec else set()
    prev = config_mod.ALLOWED_RECIPIENTS
    config_mod.ALLOWED_RECIPIENTS = frozenset(prev | extra)
    try:
        return config_mod.Config(raw)
    finally:
        config_mod.ALLOWED_RECIPIENTS = prev


def keys(*pks):
    return [{"pubkey": p, "signer": i == 0, "writable": True, "source": "transaction"} for i, p in enumerate(pks)]


def sol_tx(amount, reference=None, memo=None, recipient=RECIPIENT, err=None, block_time=T0 + 100):
    ks = [PAYER, recipient, "11111111111111111111111111111111"] + ([reference] if reference else [])
    insts = [{"program": "system", "programId": "1111", "parsed": {"type": "transfer"}}]
    if memo:
        insts.append({"program": "spl-memo", "programId": "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr", "parsed": memo})
    return {"slot": 1, "blockTime": block_time, "transaction": {"message": {"accountKeys": keys(*ks), "instructions": insts}, "signatures": ["x"]},
            "meta": {"err": err, "preBalances": [10**10, 5, 1] + ([0] if reference else []),
                     "postBalances": [10**10 - amount - 5000, 5 + amount, 1] + ([0] if reference else []),
                     "preTokenBalances": [], "postTokenBalances": [], "innerInstructions": []}}


def usdc_tx(amount, reference=None, memo=None, owner=RECIPIENT, mint=MINT, err=None, block_time=T0 + 100):
    ks = [PAYER, "PayerATA", RECIP_ATA, "Tokenkeg"] + ([reference] if reference else [])
    insts = [{"program": "spl-token", "programId": "Tokenkeg", "parsed": {"type": "transferChecked"}}]
    if memo:
        insts.append({"program": "spl-memo", "programId": "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr", "parsed": memo})
    def tb(i, o, amt):
        return {"accountIndex": i, "mint": mint, "owner": o, "uiTokenAmount": {"amount": str(amt), "decimals": 6}}
    return {"slot": 1, "blockTime": block_time, "transaction": {"message": {"accountKeys": keys(*ks), "instructions": insts}, "signatures": ["x"]},
            "meta": {"err": err, "preBalances": [1] * len(ks), "postBalances": [1] * len(ks),
                     "preTokenBalances": [tb(1, PAYER, 10**9), tb(2, owner, 100)],
                     "postTokenBalances": [tb(1, PAYER, 10**9 - amount), tb(2, owner, 100 + amount)], "innerInstructions": []}}


class FakeRpc:
    """addr -> list of signature entries (newest first); sig -> tx. Counts calls."""
    def __init__(self):
        self.sigs, self.txs, self.calls = {}, {}, []

    def add(self, sig, tx, addrs, block_time=None, err=None, status="finalized"):
        self.txs[sig] = tx
        for a in addrs:
            self.sigs.setdefault(a, []).insert(0, {"signature": sig, "blockTime": block_time or tx["blockTime"],
                                                   "err": err, "confirmationStatus": status})

    def get_signatures_for_address(self, address, limit=20, before=None, until=None):
        self.calls.append(("sigs", address))
        lst = self.sigs.get(address, [])
        if before:
            lst = lst[[s["signature"] for s in lst].index(before) + 1:]
        if until:
            ids = [s["signature"] for s in lst]
            if until in ids:
                lst = lst[:ids.index(until)]
        return copy.deepcopy(lst[:limit])

    def get_transaction(self, sig):
        self.calls.append(("tx", sig))
        return copy.deepcopy(self.txs.get(sig))

    def get_token_accounts_by_owner(self, owner, mint):
        return [RECIP_ATA]


class Env:
    def __init__(self, **cfg_over):
        self.cfg = make_cfg(**cfg_over)
        self.store = Store(":memory:")
        self.rpc = FakeRpc()
        self.now = T0 + 200
        self.paid = []
        self.v = Verifier(self.cfg, self.store, self.rpc, on_paid=lambda o: self.paid.append(o["id"]),
                          log=lambda m: None, clock=lambda: self.now)

    def order(self, tier="token_report", cur="USDC", **kw):
        from solwhale_pay.orders import create_order
        subj = RECIPIENT if self.cfg.tiers[tier].get("needs_subject") else None
        kw.setdefault("contact", "buyer@example.com")
        return create_order(self.cfg, self.store, tier, cur, subject=subj, now=T0, **kw)


def fake_sig(n):
    return b58encode(n.to_bytes(64, "big"))
