import json
import unittest
from pathlib import Path

from solwhale_pay.store import Store
from solwhale_pay.verify import memo_order_ids, parse_payment
from tests.helpers import (MINT, PAYER, RECIP_ATA, RECIPIENT, T0, Env, fake_sig, make_cfg, sol_tx, usdc_tx)

FIX = Path(__file__).parent / "fixtures"


class ParsePayment(unittest.TestCase):
    cfg = make_cfg()

    def test_sol(self):
        p = parse_payment(sol_tx(100_000_000), self.cfg, "SOL")
        self.assertEqual(p["amount"], 100_000_000)
        self.assertEqual(p["payer"], PAYER)
        self.assertIsNone(parse_payment(sol_tx(100_000_000), self.cfg, "USDC"))

    def test_sol_wrong_recipient_or_failed(self):
        self.assertIsNone(parse_payment(sol_tx(5, recipient="Other1111111111111111111111111111111111111"), self.cfg, "SOL"))
        self.assertIsNone(parse_payment(sol_tx(5, err={"InstructionError": [0, "x"]}), self.cfg, "SOL"))

    def test_usdc(self):
        p = parse_payment(usdc_tx(15_000_000), self.cfg, "USDC")
        self.assertEqual((p["amount"], p["mint"]), (15_000_000, MINT))

    def test_usdc_wrong_mint_owner(self):
        self.assertIsNone(parse_payment(usdc_tx(15_000_000, mint="FakeMint1111111111111111111111111111111111"), self.cfg, "USDC"))
        self.assertIsNone(parse_payment(usdc_tx(15_000_000, owner="Someone1111111111111111111111111111111111"), self.cfg, "USDC"))

    def test_memo_ids(self):
        self.assertEqual(memo_order_ids(sol_tx(1, memo="pay SWP-ABCDE234 thanks")), ["SWP-ABCDE234"])
        self.assertEqual(memo_order_ids(sol_tx(1, memo="SWP-ABCDE234")), ["SWP-ABCDE234"])
        self.assertEqual(memo_order_ids(sol_tx(1, memo="FOOSWP-ABCDE234")), [])
        # A longer look-alike is a different ID, not a substring hit on SWP-ABCDE234
        self.assertEqual(memo_order_ids(sol_tx(1, memo="SWP-ABCDE234X")), ["SWP-ABCDE234X"])
        self.assertNotIn("SWP-ABCDE234", memo_order_ids(sol_tx(1, memo="SWP-ABCDE234X")))
        self.assertEqual(memo_order_ids(sol_tx(1, memo="prefix-SWP-ABCDE234-suffix")), [])
        self.assertEqual(memo_order_ids(sol_tx(1)), [])
        raw = sol_tx(1)  # raw (unparsed) memo instruction, base58 data
        from solwhale_pay.base58 import b58encode
        raw["transaction"]["message"]["instructions"].append(
            {"programId": "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo", "data": b58encode(b"SWP-ZZZZZ222")})
        self.assertEqual(memo_order_ids(raw), ["SWP-ZZZZZ222"])

    def test_real_mainnet_usdc_fixture(self):
        """Real finalized mainnet tx (public data): 24,900.0035 USDC to 13AFx.. owner."""
        tx = json.loads((FIX / "real_usdc_transfer.json").read_text())
        cfg = make_cfg(allow_unapproved_recipient=True, payment={**make_cfg().raw["payment"], "recipient": "13AFxMPkcuZ8nmmhbYWpCfCW7QiWavgCasnj9i48hDsa"})
        p = parse_payment(tx, cfg, "USDC")
        self.assertEqual(p["amount"], 24_900_003_500)
        self.assertEqual(p["payer"], "CDf6xGYwXewzHHypf9ptYW95UR3EFoz3VWR83nwaZN4f")
        self.assertIsNone(parse_payment(tx, make_cfg(), "USDC"))  # not our address

    def test_real_mainnet_sol_fixture(self):
        tx = json.loads((FIX / "real_sol_transfer.json").read_text())
        cfg = make_cfg(allow_unapproved_recipient=True, payment={**make_cfg().raw["payment"], "recipient": "6NakjRfFsyZffo3kcA7bw96iNLt42S8qEvDYhacPWyNt"})
        p = parse_payment(tx, cfg, "SOL")
        self.assertGreater(p["amount"], 500 * 10**9)  # scanner reported 513.10 SOL
        self.assertEqual(p["amount"], tx["meta"]["postBalances"][p["keys"].index(cfg.recipient)] - tx["meta"]["preBalances"][p["keys"].index(cfg.recipient)])


class ReferencePath(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.addCleanup(self.e.store.db.close)

    def pay(self, o, n=1, tx=None, status="finalized", **kw):
        sig = fake_sig(n)
        self.e.rpc.add(sig, tx, [o["reference"], RECIP_ATA], status=status)
        return sig

    def test_usdc_reference_paid(self):
        o = self.e.order(cur="USDC")
        sig = self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 1)
        row = self.e.store.get_order(o["id"])
        self.assertEqual((row["status"], row["signature"], row["match_method"]), ("paid", sig, "reference"))
        self.assertEqual(self.e.paid, [o["id"]])

    def test_sol_reference_paid_overpay_ok(self):
        q = {"usd": 100.0, "amount_atomic": 100_000_000, "expires_at": __import__("tests.helpers", fromlist=["T0"]).T0 + 900, "source": "t"}
        o = self.e.order(tier="alerts_30d", cur="SOL", quote=q)
        self.pay(o, tx=sol_tx(o["amount_atomic"] + 12345, reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 1)

    def test_underpaid_not_accepted(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"] - 1, reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 0)
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "reference")
        self.assertIn("underpaid", row["note"])

    def test_wrong_mint_wrong_recipient_failed_tx_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, 1, usdc_tx(o["amount_atomic"], reference=o["reference"], mint="Fake1111111111111111111111111111111111111"))
        self.pay(o, 2, usdc_tx(o["amount_atomic"], reference=o["reference"], owner="Else1111111111111111111111111111111111111"))
        self.pay(o, 3, usdc_tx(o["amount_atomic"], reference=o["reference"], err={"InstructionError": [0, "x"]}))
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_sol_paid_for_usdc_order_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=sol_tx(10**9, reference=o["reference"]))
        self.assertEqual(self.e.v.run_once(), 0)

    def test_not_finalized_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"]), status="confirmed")
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_payment_before_order_rejected(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"], block_time=T0 - 3600))
        self.assertEqual(self.e.v.run_once(), 0)

    def test_late_payment_needs_review(self):
        o = self.e.order(cur="USDC")
        late = o["expires_at"] + 10
        self.pay(o, tx=usdc_tx(o["amount_atomic"], reference=o["reference"], block_time=late))
        self.e.now = late + 5
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "needs_review")
        self.assertEqual(self.e.paid, [])

    def test_reference_must_be_in_tx_keys(self):
        o = self.e.order(cur="USDC")
        self.pay(o, tx=usdc_tx(o["amount_atomic"]))  # indexed under reference but key absent
        self.assertEqual(self.e.v.run_once(), 0)

    def test_idempotent_and_signature_single_use(self):
        o1, o2 = self.e.order(cur="USDC"), self.e.order(cur="USDC")
        sig = fake_sig(1)
        tx = usdc_tx(o1["amount_atomic"], reference=o1["reference"])
        tx["transaction"]["message"]["accountKeys"] += [{"pubkey": o2["reference"], "signer": False, "writable": False}]
        self.e.rpc.add(sig, tx, [o1["reference"], o2["reference"], RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)   # one payment settles exactly one order
        self.assertEqual(self.e.v.run_once(), 0)   # re-running does nothing
        statuses = sorted(self.e.store.get_order(o["id"])["status"] for o in (o1, o2))
        self.assertEqual(statuses, ["paid", "pending"])
        self.assertEqual(len(self.e.paid), 1)
        self.assertEqual(self.e.store.q("SELECT COUNT(*) c FROM payments")[0]["c"], 1)

    def test_settle_direct_double_use(self):
        o = self.e.order(cur="USDC")
        s = self.e.store
        self.assertTrue(s.settle(o["id"], "SIG", 1, MINT, PAYER, T0, "reference", T0))
        self.assertFalse(s.settle(o["id"], "SIG", 1, MINT, PAYER, T0, "reference", T0))


class MemoAndUniquePath(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.addCleanup(self.e.store.db.close)

    def test_memo_match(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(7), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order(o["id"])["match_method"], "memo")

    def test_memo_underpaid_not_matched(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(7), usdc_tx(o["amount_atomic"] - 1, memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "memo")
        self.assertIn("underpaid", row["note"])

    def test_memo_for_other_currency_order_not_matched(self):
        q = {"usd": 100.0, "amount_atomic": 100_000_000, "expires_at": __import__("tests.helpers", fromlist=["T0"]).T0 + 900, "source": "t"}
        o = self.e.order(cur="SOL", tier="alerts_30d", quote=q)
        self.e.rpc.add(fake_sig(7), usdc_tx(10**9, memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)

    def test_memo_lookalike_id_does_not_settle(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(7), usdc_tx(o["amount_atomic"], memo=o["id"] + "X"), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_unfinalized_sig_does_not_advance_memo_cursor(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA], status="confirmed")
        self.assertEqual(self.e.v.run_once(), 0)
        # cursor must not skip this sig; once it is finalized it should still be seen
        self.e.rpc.sigs[RECIP_ATA][0]["confirmationStatus"] = "finalized"
        self.assertEqual(self.e.v.run_once(), 1)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")

    def test_plain_price_without_reference_not_matched(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"]), [RECIP_ATA])  # no memo/ref
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_unique_amount_path_gone_even_if_config_tries_to_enable_it(self):
        e = Env(payment={**make_cfg().raw["payment"], "unique_amount_fallback": True})
        self.addCleanup(e.store.db.close)
        self.e = e
        o = e.order(cur="USDC")
        self.assertIsNone(o["unique_atomic"])
        e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"]), [RECIP_ATA])
        self.assertEqual(e.v.run_once(), 0)
        self.assertEqual(e.store.get_order(o["id"])["status"], "pending")

    def test_cursor_skips_old_and_rescan_is_idempotent(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(7), [RECIP_ATA])  # unrelated incoming transfer
        self.e.v.run_once()
        n_tx = len([c for c in self.e.rpc.calls if c[0] == "tx"])
        self.e.v.run_once()
        self.assertEqual(len([c for c in self.e.rpc.calls if c[0] == "tx"]), n_tx)  # cursor: no refetch
        self.e.rpc.add(fake_sig(2), usdc_tx(o["amount_atomic"], memo=o["id"]), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 1)

    def test_old_transactions_before_order_ignored(self):
        o = self.e.order(cur="USDC")
        self.e.rpc.add(fake_sig(1), usdc_tx(o["amount_atomic"], memo=o["id"], block_time=T0 - 5000), [RECIP_ATA])
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "pending")

    def test_attach_sig_without_ref_or_memo_needs_review_never_unlocks(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(9)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"]), [RECIP_ATA])  # exact amount, no ref/memo
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertFalse(res["auto_unlocked"])
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "pasted_sig")
        self.assertIn("no reference or memo", row["note"])
        self.assertEqual(row["paid_atomic"], o["amount_atomic"])
        # poll must not later unlock it
        self.assertEqual(self.e.v.run_once(), 0)
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "needs_review")

    def test_attach_sig_overpay_without_identifiers_still_not_unlocked(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(10)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"] + 10**6), [RECIP_ATA])
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertFalse(res["auto_unlocked"])
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "needs_review")

    def test_attach_sig_with_reference_pays(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(11)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"], reference=o["reference"]), [RECIP_ATA])
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertTrue(res["auto_unlocked"])
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "paid")
        self.assertEqual(self.e.store.get_order(o["id"])["match_method"], "reference")

    def test_attach_sig_with_memo_underpaid_needs_review(self):
        o = self.e.order(cur="USDC")
        sig = fake_sig(12)
        self.e.rpc.add(sig, usdc_tx(o["amount_atomic"] - 1, memo=o["id"]), [RECIP_ATA])
        res = self.e.v.attach_signature(o["id"], sig)
        self.assertTrue(res["ok"])
        self.assertFalse(res["auto_unlocked"])
        row = self.e.store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["match_method"], "memo")
        self.assertIn("underpaid", row["note"])

    def test_expiry_sweep(self):
        o = self.e.order(cur="USDC")
        self.e.now = o["expires_at"] + self.e.cfg.grace_seconds + 1
        self.e.v.run_once()
        self.assertEqual(self.e.store.get_order(o["id"])["status"], "expired")


class Delivery(unittest.TestCase):
    def test_access_record_and_hook(self):
        import os, subprocess, sys, tempfile
        from solwhale_pay.delivery import deliver
        with tempfile.TemporaryDirectory() as d:
            os.environ["SWP_DATA_DIR"] = d
            hook = Path(d) / "hook.py"
            hook.write_text("import sys,json; r=json.load(sys.stdin); open(sys.argv[1],'w').write(r['order_id'])")
            out = Path(d) / "hook_out.txt"
            os.environ["SWP_DELIVERY_HOOK_CMD"] = f"{sys.executable} {hook} {out}"
            try:
                e = Env()
                self.addCleanup(e.store.db.close)
                e.cfg.data_dir = Path(d)
                o = e.order(cur="USDC", contact="a@b.co")
                e.store.settle(o["id"], "S", o["amount_atomic"], MINT, PAYER, T0, "reference", T0 + 5)
                row = e.store.get_order(o["id"])
                st = deliver(e.cfg, row, log=lambda m: None)
                self.assertEqual(st["hook"], "ok")
                self.assertEqual(out.read_text(), o["id"])
                rec = json.loads((Path(d) / "access" / f"{o['id']}.json").read_text())
                self.assertEqual(rec["contact"], "a@b.co")
                self.assertEqual(rec["subject"], RECIPIENT)
                self.assertEqual((os.stat(Path(d) / "access" / f"{o['id']}.json").st_mode & 0o777), 0o600)
                self.assertTrue((Path(d) / "deliveries.jsonl").exists())
            finally:
                os.environ.pop("SWP_DELIVERY_HOOK_CMD", None)
                os.environ.pop("SWP_DATA_DIR", None)

    def test_hook_failure_does_not_lose_payment(self):
        import os, tempfile
        from solwhale_pay.delivery import deliver
        with tempfile.TemporaryDirectory() as d:
            os.environ["SWP_DELIVERY_HOOK_CMD"] = "/nonexistent/binary"
            try:
                e = Env()
                self.addCleanup(e.store.db.close)
                e.cfg.data_dir = Path(d)
                o = e.order(cur="USDC")
                e.store.settle(o["id"], "S2", 1, MINT, PAYER, T0, "reference", T0 + 5)
                st = deliver(e.cfg, e.store.get_order(o["id"]), log=lambda m: None)
                self.assertTrue(st["hook"].startswith("error"))
                self.assertEqual(e.store.get_order(o["id"])["status"], "paid")
            finally:
                os.environ.pop("SWP_DELIVERY_HOOK_CMD", None)


if __name__ == "__main__":
    unittest.main()
