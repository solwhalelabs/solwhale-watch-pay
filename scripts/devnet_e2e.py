#!/usr/bin/env python3
"""OPTIONAL end-to-end test (SOL only) against devnet or a local solana-test-validator (E2E_RPC=http://127.0.0.1:8899).
Note: the public devnet RPC currently answers requestAirdrop with HTTP 410, so a local validator is the practical option. Needs `pip install cryptography` (test-only dependency).

Generates a THROWAWAY in-memory devnet keypair (never written to disk), airdrops devnet SOL to it,
sends a Solana Pay style transfer (reference as a read-only key + memo = order ID) to a throwaway
recipient, then runs the real verifier against devnet RPC. Devnet only; no mainnet, no real funds.
Usage: python3 scripts/devnet_e2e.py"""
import base64
import json
import os
import struct
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from solwhale_pay import config as config_mod
from solwhale_pay.base58 import b58decode, b58encode
from solwhale_pay.orders import create_order
from solwhale_pay.rpc import RpcClient
from solwhale_pay.store import Store
from solwhale_pay.verify import Verifier

DEVNET = os.environ.get("E2E_RPC", "https://api.devnet.solana.com")  # or http://127.0.0.1:8899 for a local test validator
SYSTEM = b"\0" * 32
MEMO = b58decode("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr")


def shortvec(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def new_key():
    k = Ed25519PrivateKey.generate()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return k, pub


def main():
    rpc = RpcClient(DEVNET)
    payer_k, payer = new_key()
    _, recipient = new_key()           # throwaway recipient: its private key is discarded immediately
    raw = json.load(open(config_mod.DEFAULT_CONFIG))
    raw.update({"placeholder": False, "network": {"cluster": "test", "rpc_url": DEVNET}})
    raw["payment"]["recipient"] = b58encode(recipient)
    # Test script only: allow the throwaway local-validator recipient for this process.
    # Production code has no equivalent switch.
    addr = raw["payment"]["recipient"]
    prev_allow = config_mod.ALLOWED_RECIPIENTS
    config_mod.ALLOWED_RECIPIENTS = frozenset(prev_allow | {addr})
    try:
        cfg = config_mod.Config(raw)
    finally:
        config_mod.ALLOWED_RECIPIENTS = prev_allow
    store = Store(":memory:")
    order = create_order(cfg, store, "alerts", "SOL")
    price = order["amount_atomic"]
    print("order", order["id"], "price lamports", price)

    sig = rpc.call("requestAirdrop", [b58encode(payer), price + 10_000_000])
    for _ in range(40):
        st = rpc.call("getSignatureStatuses", [[sig]])["value"][0]
        if st and st.get("confirmationStatus") == "finalized":
            break
        time.sleep(1.5)
    else:
        sys.exit("airdrop not finalized (devnet faucet rate limit?) - try again later")

    mode = os.environ.get("E2E_MODE", "reference")  # "reference" or "memo" (no reference key: memo-only path)
    ref = b58decode(order["reference"])
    keys = [payer, recipient, ref, SYSTEM, MEMO] if mode == "reference" else [payer, recipient, SYSTEM, MEMO]
    msg = bytes([1, 0, len(keys) - 2]) + shortvec(len(keys)) + b"".join(keys)
    msg += b58decode(rpc.call("getLatestBlockhash", [{"commitment": "finalized"}])["value"]["blockhash"])
    if mode == "reference":
        xfer = bytes([3]) + shortvec(3) + bytes([0, 1, 2]) + shortvec(12) + struct.pack("<IQ", 2, price)
        memo_prog = 4
    else:
        xfer = bytes([2]) + shortvec(2) + bytes([0, 1]) + shortvec(12) + struct.pack("<IQ", 2, price)
        memo_prog = 3
    memo = order["id"].encode()
    memo_ix = bytes([memo_prog]) + shortvec(0) + shortvec(len(memo)) + memo
    msg += shortvec(2) + xfer + memo_ix
    tx = shortvec(1) + payer_k.sign(msg) + msg
    txsig = rpc.call("sendTransaction", [base64.b64encode(tx).decode(), {"encoding": "base64"}])
    print("sent", txsig)

    v = Verifier(cfg, store, rpc, on_paid=lambda o: print("on_paid hook fired for", o["id"]))
    for i in range(30):                 # wait for finality (~13-30 s on devnet, seconds locally)
        if v.run_once():
            break
        print("waiting for finalized...", i)
        time.sleep(3)
    row = store.get_order(order["id"])
    print("RESULT:", row["status"], row["match_method"], row["signature"] == txsig)
    ok = row["status"] == "paid" and row["signature"] == txsig and row["match_method"] == mode
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
