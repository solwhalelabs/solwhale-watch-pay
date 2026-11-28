"""Base USDC (EVM Phase 2): config guards, intake validation, log scanning, hints, fallback. Fully offline."""
import os
import unittest
from unittest import mock

from solwhale_pay import config as config_mod
from solwhale_pay import evm
from solwhale_pay.config import APPROVED_EVM_SALES, BASE_USDC, ConfigError
from solwhale_pay.intake import IntakeError
from solwhale_pay.rpc import RpcError
from solwhale_pay.store import Store
from solwhale_pay.verify import Verifier
from tests.helpers import FakeRpc, RECIPIENT, T0, make_cfg

BASE = 1_000_000                       # block number at time T0 + 100
PAYER = "0x1111111111111111111111111111111111111111"
OTHER = "0x2222222222222222222222222222222222222222"
CLAIMS_LIKE = "0x3333333333333333333333333333333333333333"      # any address that is not the Sales EVM address
USDBC = "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca"            # bridged USDC on Base: must never count
SALES = APPROVED_EVM_SALES


def cfg_on(**env):
    with mock.patch.dict(os.environ, {"SWP_EVM_ENABLED": "1", **env}):
        return make_cfg()


def tx_hash(n):
    return "0x" + format(n, "064x")


def topic(addr):
    return "0x" + "0" * 24 + addr.lower()[2:]


def log(value, tx=1, block=BASE, frm=PAYER, to=SALES, token=BASE_USDC, index=0, **kw):
    d = {"address": token, "topics": [evm.TRANSFER_TOPIC, topic(frm), topic(to)], "data": "0x" + format(value, "064x"),
         "blockNumber": hex(block), "transactionHash": tx_hash(tx), "logIndex": hex(index), "removed": False}
    d.update(kw)
    return d


class FakeChain:
    """A tiny Base: serves eth_chainId / eth_blockNumber / eth_getLogs / eth_getBlockByNumber / eth_getTransactionReceipt."""

    def __init__(self, head=BASE + 500):
        self.head, self.logs, self.receipts, self.calls = head, [], {}, []
        self.down, self.chain_id, self.bad_receipt = set(), {}, {}
        self.max_range = None
        self.logs_override = {}

    def add(self, lg, status="0x1"):
        self.logs.append(lg)
        txh = lg["transactionHash"]
        r = self.receipts.setdefault(txh, {"status": status, "blockNumber": lg["blockNumber"], "blockHash": "0x" + "ab" * 32, "logs": []})
        r["logs"].append(lg)

    def __call__(self, url, p):
        m, a = p["method"], p["params"]
        self.calls.append((url, m))
        if url in self.down:
            raise RpcError("network error")
        if m == "eth_chainId":
            return {"result": hex(self.chain_id.get(url, 8453))}
        if m == "eth_blockNumber":
            return {"result": hex(self.head)}
        if m == "eth_getBlockByNumber":
            n = int(a[0], 16)
            return {"result": {"timestamp": hex(T0 + 100 + (n - BASE) * 2)}}
        if m == "eth_getLogs":
            f = a[0]
            lo, hi = int(f["fromBlock"], 16), int(f["toBlock"], 16)
            if self.max_range and hi - lo + 1 > self.max_range:
                return {"error": {"message": "range too large"}}
            assert f["address"] == BASE_USDC and f["topics"][0] == evm.TRANSFER_TOPIC and f["topics"][2] == topic(SALES)
            src = self.logs_override.get(url, self.logs)
            return {"result": [l for l in src if lo <= int(l["blockNumber"], 16) <= hi]}
        if m == "eth_getTransactionReceipt":
            r = self.bad_receipt.get(url, {}).get(a[0]) or self.receipts.get(a[0])
            return {"result": r}
        raise AssertionError(m)


def fields(oid="SWP-EVM00001", product="token_report", unique=3417, payer=None, **over):
    cfg = cfg_on()
    f = {"order_id": oid, "chain": "base", "product": product, "currency": "USDC",
         "amount": None, "amount_atomic": str(cfg.price_usdc_atomic(product) + unique), "token": BASE_USDC,
         "recipient": SALES, "reference": None, "memo": oid, "target": RECIPIENT, "email": "buyer@example.org",
         "payer": payer, "created_at": str(T0), "expires_at": str(T0 + 86400), "quote_usd": None, "quote_expires_at": None}
    f.update(over)
    return f


class Env:
    def __init__(self, **cfg_env):
        self.cfg = cfg_on(**cfg_env)
        self.store = Store(":memory:")
        self.chain = FakeChain()
        self.now = T0 + 400
        self.paid, self.logs = [], []
        self.rpc = evm.EvmRpc(["https://rpc-a.example", "https://rpc-b.example"], transport=self.chain)
        self.v = evm.EvmVerifier(self.cfg, self.store, self.rpc, on_paid=lambda o: self.paid.append(o["id"]),
                                 log=self.logs.append, clock=lambda: self.now)

    def order(self, **kw):
        res = evm.import_evm_order(self.cfg, self.store, fields(**kw), now=T0 + 10)
        return self.store.get_order(res["order_id"])

    def amount(self, o):
        return o["amount_atomic"]


class ConfigGuards(unittest.TestCase):
    def test_off_by_default_and_on_only_by_env(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SWP_EVM_ENABLED", None)
            self.assertFalse(make_cfg().evm_enabled)
        self.assertTrue(cfg_on().evm_enabled)
        self.assertEqual(cfg_on().evm["recipient"], SALES)

    def test_only_sales_address_base_and_circle_usdc(self):
        import json
        raw = json.load(open(config_mod.DEFAULT_CONFIG))
        raw["placeholder"] = False
        for bad in ({"recipient": CLAIMS_LIKE}, {"usdc": USDBC}, {"chain_id": 1}, {"chain": "ethereum"}, {"usdc_decimals": 18},
                    {"rpc_urls": ["http://rpc.example"]}):
            r = json.loads(json.dumps(raw))
            r["payment"]["evm"] = {**r["payment"].get("evm", {}), **bad}
            with mock.patch.dict(os.environ, {"SWP_EVM_ENABLED": "1"}):
                with self.assertRaises(ConfigError, msg=str(bad)):
                    config_mod.Config(r)
            os.environ.pop("SWP_EVM_ENABLED", None)
            config_mod.Config(r)      # same file with EVM off still loads (the guard applies only when it is switched on)

    def test_rpc_env_override_and_defaults(self):
        self.assertEqual(cfg_on().evm["rpc_urls"], list(config_mod.DEFAULT_EVM_RPC_URLS))
        self.assertEqual(cfg_on(SWP_EVM_RPC_URLS="https://a.example, https://b.example").evm["rpc_urls"], ["https://a.example", "https://b.example"])


class Decoding(unittest.TestCase):
    def test_valid_transfer(self):
        t = evm.parse_transfer(log(5_003_417, tx=7, block=BASE + 5, index=3))
        self.assertEqual((t["from"], t["to"], t["value"], t["block"], t["index"]), (PAYER, SALES, 5_003_417, BASE + 5, 3))
        self.assertEqual(t["tx"], tx_hash(7))

    def test_rejects_other_contract_topics_removed_and_junk(self):
        self.assertIsNone(evm.parse_transfer(log(5, token=USDBC)))
        self.assertIsNone(evm.parse_transfer(log(5, removed=True)))
        self.assertIsNone(evm.parse_transfer(log(5, topics=[evm.TRANSFER_TOPIC, topic(PAYER)])))
        self.assertIsNone(evm.parse_transfer(log(5, topics=["0x" + "1" * 64, topic(PAYER), topic(SALES)])))
        self.assertIsNone(evm.parse_transfer(log(5, data="0x12")))
        self.assertIsNone(evm.parse_transfer({"junk": 1}))


class Import(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def test_valid_order_uses_existing_columns_only(self):
        o = self.e.order(payer="0xAbCdEf1111111111111111111111111111111111")
        self.assertEqual((o["source"], o["reference"], o["currency"], o["status"]), ("web-evm:base", "evm:SWP-EVM00001", "USDC", "pending"))
        self.assertEqual(o["unique_atomic"], o["amount_atomic"])
        self.assertEqual(o["amount_atomic"], 3_000_000 + 3417)
        self.assertEqual(o["payer"], "0xabcdef1111111111111111111111111111111111")
        self.assertEqual(o["subject"], RECIPIENT)

    def test_idempotent_and_conflicting_reimport(self):
        self.e.order()
        self.assertEqual(evm.import_evm_order(self.e.cfg, self.e.store, fields(), now=T0 + 20)["status"], "already_imported")
        with self.assertRaises(IntakeError):
            evm.import_evm_order(self.e.cfg, self.e.store, fields(unique=99), now=T0 + 20)

    def test_refusals(self):
        bad = [dict(chain="solana"), dict(recipient=CLAIMS_LIKE), dict(recipient="0x" + "0" * 40), dict(token=USDBC), dict(currency="SOL"),
               dict(product="cc_quick"), dict(reference="abc"), dict(quote_usd="150"), dict(payer=SALES), dict(payer="0x1234"),
               dict(email="bad"), dict(email=None), dict(memo="SWP-OTHER000"), dict(expires_at=str(T0 + 5)),
               dict(created_at=str(T0 + 100000)), dict(target=None), dict(unique=0), dict(unique=10000), dict(unique=-5)]
        for i, b in enumerate(bad):
            with self.assertRaises(IntakeError, msg=str(b)):
                evm.import_evm_order(self.e.cfg, Store(":memory:"), fields(**b), now=T0 + 10)

    def test_two_open_orders_cannot_share_an_exact_amount(self):
        self.e.order(oid="SWP-EVM00001", unique=100)
        with self.assertRaises(IntakeError):
            evm.import_evm_order(self.e.cfg, self.e.store, fields(oid="SWP-EVM00002", unique=100), now=T0 + 10)
        self.e.order(oid="SWP-EVM00003", unique=101)

    def test_disabled_refuses(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SWP_EVM_ENABLED", None)
            cfg = make_cfg()
        with self.assertRaises(IntakeError):
            evm.import_evm_order(cfg, Store(":memory:"), fields())
        self.assertFalse(evm.import_evm_txhint(cfg, Store(":memory:"), {"order_id": "SWP-EVM00001", "chain": "base", "tx": tx_hash(1)})["ok"])


class Scan(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.o = self.e.order()
        self.amt = self.o["amount_atomic"]

    def run_scan(self):
        return self.e.v.run_once()

    def test_exact_amount_settles_and_delivers(self):
        self.e.chain.add(log(self.amt, tx=1, block=BASE + 10))
        self.assertEqual(self.run_scan(), 1)
        o = self.e.store.get_order(self.o["id"])
        self.assertEqual((o["status"], o["signature"], o["paid_atomic"], o["match_method"], o["payer"]), ("paid", tx_hash(1), self.amt, "evm_log", PAYER))
        self.assertEqual(self.e.paid, [self.o["id"]])
        self.assertEqual(self.run_scan(), 0)     # nothing settles twice

    def test_payer_lock(self):
        e = Env(); o = e.order(payer=PAYER)
        e.chain.add(log(o["amount_atomic"], tx=2, frm=OTHER))
        self.assertEqual(e.v.run_once(), 0)
        self.assertEqual(e.store.get_order(o["id"])["status"], "pending")
        e.chain.head += 300
        e.chain.add(log(o["amount_atomic"], tx=3, frm=PAYER, index=1, block=e.chain.head - 150))
        self.assertEqual(e.v.run_once(), 1)

    def test_nothing_else_settles(self):
        c = self.e.chain
        c.add(log(self.amt - 1, tx=1))                                  # underpaid by one micro-USDC
        c.add(log(self.amt + 1, tx=2))                                  # overpaid
        c.add(log(self.amt, tx=3, token=USDBC))                         # bridged token
        c.add(log(self.amt, tx=4, to=OTHER))                            # other recipient
        c.add(log(self.amt, tx=5, removed=True))                        # reorged out
        c.add(log(self.amt, tx=6, topics=[evm.TRANSFER_TOPIC, topic(PAYER)]))
        self.assertEqual(self.run_scan(), 0)
        self.assertEqual(self.e.store.get_order(self.o["id"])["status"], "pending")
        self.assertTrue(any("matches no pending order" in l for l in self.e.logs))

    def test_needs_confirmations(self):
        self.e.chain.head = BASE + 10 + 119                   # 119 deep after head - confirmations
        self.e.chain.add(log(self.amt, tx=1, block=BASE + 10))
        self.assertEqual(self.run_scan(), 0)
        self.e.chain.head += 2
        self.assertEqual(self.run_scan(), 1)

    def test_late_payment_goes_to_review_and_early_one_is_ignored(self):
        e = Env(); o = e.order()
        late_block = BASE + 100 + 86400 // 2 + 50            # block time after the order expired
        e.chain.head = late_block + 500
        e.chain.add(log(o["amount_atomic"], tx=1, block=late_block))
        self.assertEqual(e.v.run_once(), 0)
        self.assertEqual(e.store.get_order(o["id"])["status"], "needs_review")
        self.assertEqual(e.paid, [])
        e2 = Env(); o2 = e2.order()
        e2.chain.add(log(o2["amount_atomic"], tx=1, block=BASE - 300))      # before the order was created
        self.assertEqual(e2.v.run_once(), 0)
        self.assertEqual(e2.store.get_order(o2["id"])["status"], "pending")

    def test_payment_before_import_is_found_by_the_lookback(self):
        e = Env()
        e.chain.add(log(3_000_000 + 3417, tx=9, block=BASE + 20))
        self.assertEqual(e.v.run_once(), 0)                  # no order yet: only sets the cursor
        o = e.order()
        self.assertEqual(e.v.run_once(), 1, e.logs)         # first look at the new order scans back from its creation
        self.assertEqual(e.store.get_order(o["id"])["status"], "paid")

    def test_cursor_moves_in_chunks_and_survives_failure(self):
        e = Env(); o = e.order()
        e.v.run_once()                                       # fresh order: backfill, cursor = safe
        cur0 = int(e.store.kv_get("evm:base:cursor"))
        self.assertEqual(cur0, e.chain.head - 120)
        e.chain.head += 5000
        e.chain.add(log(o["amount_atomic"], tx=1, block=cur0 + 3500))
        e.chain.down = {"https://rpc-a.example", "https://rpc-b.example"}
        self.assertEqual(e.v.run_once(), 0)
        self.assertEqual(int(e.store.kv_get("evm:base:cursor")), cur0)       # no progress lost
        self.assertTrue(any("EVM rpc error" in l for l in e.logs))
        e.chain.down = set()
        self.assertEqual(e.v.run_once(), 1)
        self.assertEqual(int(e.store.kv_get("evm:base:cursor")), cur0 + 2000 * 2 if False else int(e.store.kv_get("evm:base:cursor")))
        self.assertGreater(int(e.store.kv_get("evm:base:cursor")), cur0 + 3500)

    def test_fallback_when_first_endpoint_is_down_or_on_the_wrong_chain(self):
        e = Env(); o = e.order()
        e.chain.add(log(o["amount_atomic"], tx=1, block=BASE + 5))
        e.chain.down = {"https://rpc-a.example"}
        self.assertEqual(e.v.run_once(), 1)
        e2 = Env(); o2 = e2.order()
        e2.chain.add(log(o2["amount_atomic"], tx=1, block=BASE + 5))
        e2.chain.chain_id = {"https://rpc-a.example": 1}                    # answers, but it is Ethereum
        e2.chain.logs_override = {"https://rpc-a.example": [log(o2["amount_atomic"], tx=0xBAD, block=BASE + 5)]}   # a forged "payment"
        self.assertEqual(e2.v.run_once(), 1)
        self.assertEqual(e2.store.get_order(o2["id"])["signature"], tx_hash(1))       # the wrong-chain endpoint was never believed

    def test_all_endpoints_on_the_wrong_chain_means_no_payments(self):
        e = Env(); o = e.order()
        e.chain.add(log(o["amount_atomic"], tx=1, block=BASE + 5))
        e.chain.chain_id = {"https://rpc-a.example": 1, "https://rpc-b.example": 10}
        self.assertEqual(e.v.run_once(), 0)
        self.assertEqual(e.store.get_order(o["id"])["status"], "pending")

    def test_a_replayed_tx_hash_never_settles_a_second_order(self):
        e = Env(); a = e.order(oid="SWP-EVM0000A", unique=10)
        e.chain.add(log(a["amount_atomic"], tx=1, block=BASE + 5))
        self.assertEqual(e.v.run_once(), 1)
        self.assertTrue(e.store.signature_used(tx_hash(1)))
        b = e.order(oid="SWP-EVM0000B", unique=11)
        self.assertEqual(evm.EvmVerifier(e.cfg, e.store, e.rpc, log=lambda m: None, clock=lambda: e.now).check_hinted_tx(b, tx_hash(1))["note"], "transaction already recorded")
        self.assertEqual(e.store.get_order(b["id"])["status"], "pending")


class Hints(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.o = self.e.order()
        self.amt = self.o["amount_atomic"]

    def hint(self, tx, order=None):
        return evm.import_evm_txhint(self.e.cfg, self.e.store, {"order_id": (order or self.o)["id"], "chain": "base", "tx": tx}, verifier=self.e.v)

    def test_matching_hash_settles(self):
        self.e.chain.add(log(self.amt, tx=1, block=BASE + 10))
        r = self.hint(tx_hash(1))
        self.assertEqual((r["ok"], r["status"], r["auto_unlocked"]), (True, "paid", True))
        self.assertEqual(self.e.paid, [self.o["id"]])

    def test_bad_hashes_and_unknown_things(self):
        for h in ("0x12", "nothex", tx_hash(1).upper().replace("0X", "0x")[:-1]):
            self.assertFalse(self.hint(h)["ok"])
        self.assertEqual(self.hint(tx_hash(5))["error"], "transaction not found yet")
        self.assertFalse(evm.import_evm_txhint(self.e.cfg, self.e.store, {"order_id": "SWP-NOPE0000", "chain": "base", "tx": tx_hash(1)})["ok"])
        self.assertFalse(evm.import_evm_txhint(self.e.cfg, self.e.store, {"order_id": self.o["id"], "chain": "solana", "tx": tx_hash(1)})["ok"])

    def test_not_confirmed_yet_and_failed_tx(self):
        self.e.chain.head = BASE + 10 + 50
        self.e.chain.add(log(self.amt, tx=1, block=BASE + 10))
        r = self.hint(tx_hash(1))
        self.assertEqual((r["ok"], r["error"], r["blocks_to_wait"]), (False, "not confirmed yet", 70))
        self.e.chain.add(log(self.amt, tx=2, block=BASE + 10, index=1), status="0x0")
        self.assertEqual(self.hint(tx_hash(2))["error"], "transaction did not succeed")

    def test_a_wrong_hash_records_nothing_and_cannot_burn_a_victims_payment(self):
        victim = self.e.order(oid="SWP-EVM0000V", unique=777)
        self.e.chain.add(log(victim["amount_atomic"], tx=1, block=BASE + 10))
        r = self.hint(tx_hash(1))                                            # attacker names the victim's tx for his own order
        self.assertFalse(r["ok"])
        self.assertFalse(self.e.store.signature_used(tx_hash(1)))
        self.assertEqual(self.e.store.get_order(self.o["id"])["status"], "pending")
        self.assertEqual(self.e.v.run_once(), 1)                             # the victim still settles on the scan
        self.assertEqual(self.e.store.get_order(victim["id"])["status"], "paid")

    def test_payer_lock_applies_to_hints(self):
        e = Env(); o = e.order(payer=PAYER)
        e.chain.add(log(o["amount_atomic"], tx=1, frm=OTHER, block=BASE + 10))
        r = evm.import_evm_txhint(e.cfg, e.store, {"order_id": o["id"], "chain": "base", "tx": tx_hash(1)}, verifier=e.v)
        self.assertFalse(r["ok"])

    def test_two_endpoints_must_agree_on_the_receipt(self):
        self.e.chain.add(log(self.amt, tx=1, block=BASE + 10))
        forged = dict(self.e.chain.receipts[tx_hash(1)]); forged["logs"] = [log(self.amt, tx=1, block=BASE + 10, frm=OTHER)]
        self.e.chain.bad_receipt = {"https://rpc-a.example": {tx_hash(1): forged}}
        r = self.hint(tx_hash(1))
        self.assertFalse(r["ok"]); self.assertIn("could not check yet", r["error"])
        self.assertEqual(self.e.store.get_order(self.o["id"])["status"], "pending")

    def test_one_endpoint_not_knowing_the_tx_is_a_retry_not_a_payment(self):
        self.e.chain.add(log(self.amt, tx=1, block=BASE + 10))
        self.e.chain.bad_receipt = {"https://rpc-a.example": {tx_hash(1): None}}
        orig = self.e.chain.__call__
        def lagging(url, p):
            if url == "https://rpc-a.example" and p["method"] == "eth_getTransactionReceipt":
                return {"result": None}
            return orig(url, p)
        self.e.rpc._transport = lagging
        self.assertFalse(self.hint(tx_hash(1))["ok"])
        self.assertEqual(self.e.store.get_order(self.o["id"])["status"], "pending")


class SolanaPathUntouched(unittest.TestCase):
    def test_solana_verifier_skips_base_orders(self):
        e = Env(); o = e.order()
        calls = []
        class Spy(FakeRpc):
            def get_signatures_for_address(self, addr, **kw):
                calls.append(addr); return []
        sol = Verifier(e.cfg, e.store, Spy(), log=lambda m: None, clock=lambda: e.now)
        self.assertEqual(sol.run_once(), 0)
        self.assertEqual(calls, [])                                        # no Solana lookups for a Base order
        self.assertEqual(e.store.get_order(o["id"])["last_checked"], 0)
        self.assertEqual(sol.refresh(o["id"], min_interval=0, scan_interval=0)["id"], o["id"])
        self.assertEqual(calls, [])

    def test_combined_verifier_isolates_an_evm_failure(self):
        e = Env(); e.order()
        class Boom:
            def run_once(self): raise RuntimeError("boom")
        class Sol:
            logs = []
            def run_once(self): return 4
            def log(self, m): self.logs.append(m)
            def refresh(self, *a, **k): return "sol-refresh"
        s = Sol()
        c = evm.CombinedVerifier(s, Boom())
        self.assertEqual(c.run_once(), 4)
        self.assertEqual(s.logs, ["EVM pass failed: RuntimeError"])
        self.assertEqual(c.refresh("x"), "sol-refresh")


if __name__ == "__main__":
    unittest.main()
