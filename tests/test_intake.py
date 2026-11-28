"""Online-checkout intake: Ed25519 verification, locked prices, import into the store, matching."""
import os
import unittest
from pathlib import Path

from solwhale_pay import intake
from solwhale_pay.ed25519 import verify
from solwhale_pay.store import Store
from solwhale_pay.verify import Verifier
from tests.helpers import make_cfg, sol_tx, usdc_tx

FX = Path(__file__).parent / "fixtures" / "intake"
PUB = bytes.fromhex((FX / "pubkey.hex").read_text().strip())   # throwaway test key; private part discarded
RAW = {p.stem: p.read_text() for p in FX.glob("*.eml")}   # base64 UTF-8 MIME, as the Worker sends
TXT = {k: intake.email_text(v) for k, v in RAW.items()}
USDC_EML = RAW["order_usdc"]
SOL_EML = RAW["order_sol"]
TXHINT_EML = RAW["txhint_sol"]
NOW = 1800000000 + 60


class FakeRpc:
    def __init__(self, txs=None, ref_sigs=None):
        self.txs, self.ref_sigs = txs or {}, ref_sigs or {}

    def get_signatures_for_address(self, addr, limit=10, before=None, until=None):
        return self.ref_sigs.get(addr, [])

    def get_transaction(self, sig):
        return self.txs.get(sig)

    def get_token_accounts_by_owner(self, owner, mint):
        return ["ATAreciP1ent1111111111111111111111111111111"]


class Ed25519Tests(unittest.TestCase):
    def test_rfc8032_vector_1(self):
        pk = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertTrue(verify(pk, b"", sig))
        self.assertFalse(verify(pk, b"\x00", sig))
        self.assertFalse(verify(pk, b"", sig[:63] + b"\x01"))
        self.assertFalse(verify(pk[:31], b"", sig))


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.store = Store(":memory:")

    def test_parse_verified_usdc(self):
        self.assertIn("Content-Transfer-Encoding: base64", USDC_EML)
        self.assertNotIn("BEGIN SWL ORDER", USDC_EML)          # encoded on the wire
        f = intake.parse_order_email(TXT["order_usdc"], PUB)
        self.assertEqual(f["product"], "wallet_report")
        self.assertEqual(f["amount_atomic"], "5000000")
        self.assertIsNone(f["quote_usd"])

    def test_import_usdc_then_idempotent(self):
        r = intake.import_order(self.cfg, self.store, USDC_EML, pubkey=PUB, now=NOW)
        self.assertEqual(r["status"], "imported")
        o = self.store.get_order(r["order_id"])
        self.assertEqual(o["amount_atomic"], 5_000_000)
        self.assertEqual(o["contact"], "buyer@example.org")
        self.assertEqual(o["source"], "web")
        self.assertEqual(o["status"], "pending")
        self.assertEqual(intake.import_order(self.cfg, self.store, USDC_EML, pubkey=PUB, now=NOW)["status"], "already_imported")

    def test_import_sol_quote(self):
        r = intake.import_order(self.cfg, self.store, SOL_EML, pubkey=PUB, now=NOW)
        o = self.store.get_order(r["order_id"])
        self.assertEqual(o["currency"], "SOL")
        self.assertEqual(o["sol_quote_expires_at"], o["created_at"] + 900)
        self.assertEqual(o["amount_atomic"], intake.lamports_for(3_000_000, float(o["sol_quote_usd"])))

    def test_tampered_or_forged_is_refused(self):
        t = TXT["order_usdc"]
        for bad in (t.replace("amount_atomic: 5000000", "amount_atomic: 1000"),
                    t.replace("email: buyer@example.org", "email: other@example.org"),
                    t.replace("product: wallet_report", "product: token_report")):
            self.assertNotEqual(bad, t)
            with self.assertRaises(intake.IntakeError):
                intake.import_order(self.cfg, self.store, bad, pubkey=PUB, now=NOW)
        with self.assertRaises(intake.IntakeError):
            intake.import_order(self.cfg, self.store, USDC_EML, pubkey=bytes(32), now=NOW)
        with self.assertRaises(intake.IntakeError):
            intake.import_order(self.cfg, self.store, "hello", pubkey=PUB, now=NOW)
        self.assertEqual(self.store.list_orders(), [])

    def test_locked_price_checked_against_this_config(self):
        f = intake.parse_order_email(TXT["order_usdc"], PUB)
        cfg = make_cfg()
        cfg.tiers["wallet_report"] = {**cfg.tiers["wallet_report"], "prices": {"USDC": "6.00"}}
        with self.assertRaises(intake.IntakeError):
            intake.validate_solana(cfg, f, now=NOW)

    def test_field_rules(self):
        base = intake.parse_order_email(TXT["order_usdc"], PUB)
        cases = [{"recipient": "CDf6xGYwXewzHHypf9ptYW95UR3EFoz3VWR83nwaZN4f"}, {"memo": "SWP-OTHER000"},
                 {"target": None}, {"email": "bad"}, {"token": None}, {"payer": "0x" + "1" * 40},
                 {"created_at": str(NOW + 3600)}, {"expires_at": str(NOW + 999999)}]
        for c in cases:
            with self.subTest(c=c), self.assertRaises(intake.IntakeError):
                intake.validate_solana(self.cfg, {**base, **c}, now=NOW)

    def test_missing_pubkey_env(self):
        old = os.environ.pop("SWP_ORDER_PUBKEY", None)
        try:
            with self.assertRaises(intake.IntakeError):
                intake.public_key()
            self.assertEqual(intake.public_key(PUB.hex()), PUB)
        finally:
            if old is not None:
                os.environ["SWP_ORDER_PUBKEY"] = old

    def _verifier(self, rpc):
        paid = []
        v = Verifier(self.cfg, self.store, rpc, on_paid=paid.append, log=lambda m: None, clock=lambda: NOW + 120)
        return v, paid

    def test_imported_order_paid_by_reference_exact_amount(self):
        r = intake.import_order(self.cfg, self.store, USDC_EML, pubkey=PUB, now=NOW)
        o = self.store.get_order(r["order_id"])
        tx = usdc_tx(5_000_000, reference=o["reference"], block_time=NOW + 30)
        rpc = FakeRpc({"sigA": tx}, {o["reference"]: [{"signature": "sigA", "confirmationStatus": "finalized", "err": None}]})
        v, paid = self._verifier(rpc)
        self.assertEqual(v.run_once(), 1)
        self.assertEqual(self.store.get_order(o["id"])["status"], "paid")
        self.assertEqual(len(paid), 1)

    def test_imported_order_underpaid_goes_to_review(self):
        r = intake.import_order(self.cfg, self.store, USDC_EML, pubkey=PUB, now=NOW)
        o = self.store.get_order(r["order_id"])
        tx = usdc_tx(4_000_000, reference=o["reference"], block_time=NOW + 30)
        rpc = FakeRpc({"sigA": tx}, {o["reference"]: [{"signature": "sigA", "confirmationStatus": "finalized", "err": None}]})
        v, paid = self._verifier(rpc)
        v.run_once()
        self.assertEqual(self.store.get_order(o["id"])["status"], "needs_review")
        self.assertEqual(paid, [])

    def test_txhint_pointer_only(self):
        r = intake.import_order(self.cfg, self.store, SOL_EML, pubkey=PUB, now=NOW)
        o = self.store.get_order(r["order_id"])
        sig = intake.parse_txhint_email(TXT["txhint_sol"], PUB)["tx"]
        amt = o["amount_atomic"]
        # hinted tx without reference or memo: nothing recorded
        v, paid = self._verifier(FakeRpc({sig: sol_tx(amt, block_time=NOW + 30)}))
        res = intake.import_txhint(self.cfg, self.store, v, TXHINT_EML, pubkey=PUB)
        self.assertFalse(res["ok"])
        self.assertEqual(self.store.get_order(o["id"])["status"], "pending")
        # hinted tx with the order-ID memo: paid
        v, paid = self._verifier(FakeRpc({sig: sol_tx(amt, memo=o["id"], block_time=NOW + 30)}))
        res = intake.import_txhint(self.cfg, self.store, v, TXHINT_EML, pubkey=PUB)
        self.assertTrue(res["auto_unlocked"])
        self.assertEqual(self.store.get_order(o["id"])["status"], "paid")

    def test_email_never_needed_on_chain(self):
        f = intake.parse_order_email(TXT["order_usdc"], PUB)
        self.assertEqual(f["memo"], f["order_id"])
        self.assertNotIn("@", f["memo"] + f["reference"])

    def test_requote_replaces_pending_sol_order(self):
        r = intake.import_order(self.cfg, self.store, SOL_EML, pubkey=PUB, now=NOW)
        before = self.store.get_order(r["order_id"])
        r2 = intake.import_order(self.cfg, self.store, RAW["requote_sol"], pubkey=PUB, now=NOW + 1200)
        self.assertEqual(r2["status"], "payment_details_replaced")
        after = self.store.get_order(r["order_id"])
        self.assertNotEqual(before["reference"], after["reference"])
        self.assertEqual(after["contact"], "buyer@example.org")          # kept; the re-quote carries no email
        self.assertEqual(after["amount_atomic"], intake.lamports_for(3_000_000, float(after["sol_quote_usd"])))
        self.assertEqual(intake.import_order(self.cfg, self.store, RAW["requote_sol"], pubkey=PUB, now=NOW + 1200)["status"], "already_imported")
        # an old block can never roll the order back
        with self.assertRaises(intake.IntakeError):
            intake.import_order(self.cfg, self.store, SOL_EML, pubkey=PUB, now=NOW)

    def test_requote_alone_is_refused(self):
        with self.assertRaises(intake.IntakeError):
            intake.import_order(self.cfg, self.store, RAW["requote_sol"], pubkey=PUB, now=NOW + 1200)


if __name__ == "__main__":
    unittest.main()
