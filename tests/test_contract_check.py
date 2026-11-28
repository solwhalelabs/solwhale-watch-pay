"""Contract Check: per-product refund terms, request import, quote codes, states and the clock."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from solwhale_pay import cc, config as config_mod, intake
from solwhale_pay.credit import credit_for, credit_note
from solwhale_pay.store import Store
from solwhale_pay.verify import Verifier
from tests.helpers import make_cfg, sol_tx, usdc_tx
from tests.test_intake import FakeRpc

FX = Path(__file__).parent / "fixtures" / "intake"
PUB = bytes.fromhex((FX / "pubkey.hex").read_text().strip())
META = json.loads((FX / "meta.json").read_text())
RAW = {p.stem: p.read_text() for p in FX.glob("*.eml")}
T0 = META["t0"]
NOW = T0 + 60

CC_TERMS = [
    "Quick security review; not a full audit; no guarantee that the code is safe.",
    "Full refund if we decline, or if you cancel before we start.",
    "Full refund if delivery is more than 2 days late, including after a late delivery.",
    "No refund once the report is delivered on time.",
    "Overpayments: the excess is refunded on request, otherwise credited toward a later review.",
    "One free re-check of the listed findings if a fix commit arrives within 14 days of delivery.",
    "Questions or refunds: support@solwhalelabs.com.",
]


class RefundTermsPerProduct(unittest.TestCase):
    """Safety condition 2: every Contract Check product carries Contract Check's own terms."""

    def setUp(self):
        self.cfg = make_cfg()

    def test_each_cc_product_has_contract_check_terms(self):
        for pid in ("cc_quick", "cc_standard", "cc_custom"):
            with self.subTest(product=pid):
                terms = self.cfg.refund_terms(pid)
                self.assertEqual(terms, CC_TERMS)
                text = " ".join(terms).lower()
                self.assertNotIn("no cash refunds", text)
                self.assertNotIn("overpayments are credited", text)
                self.assertNotIn("extra reports or alert time", text)

    def test_watch_products_keep_their_own_terms(self):
        watch = self.cfg.raw["product"]["refund_policy"]
        for pid in ("wallet_report", "token_report", "bundle_5", "alerts_30d"):
            self.assertEqual(self.cfg.refund_terms(pid), [watch])
            self.assertNotIn(watch, CC_TERMS)

    def test_prices_locked(self):
        self.assertEqual({p: self.cfg.tiers[p]["prices"]["USDC"] for p in ("cc_quick", "cc_standard", "cc_custom")},
                         {"cc_quick": "49.00", "cc_standard": "149.00", "cc_custom": "299.00"})
        self.assertTrue(self.cfg.tiers["cc_custom"]["quoted"])

    def test_public_views_are_separate(self):
        self.assertNotIn("cc_quick", [t["id"] for t in self.cfg.public()["tiers"]])
        pub = self.cfg.public_contract_check()
        self.assertEqual([t["id"] for t in pub], ["cc_quick", "cc_standard", "cc_custom"])
        for t in pub:
            self.assertEqual(t["refund_terms"], CC_TERMS)

    def test_loader_refuses_watch_text_or_missing_terms(self):
        base = json.loads((config_mod.ROOT / "config" / "contract_check.json").read_text())
        for bad in ("No cash refunds. Overpayments are credited as extra reports or alert time.", None):
            raw = json.loads(json.dumps(base))
            raw["products"][1]["refund_terms"] = [bad] if bad else []
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
                json.dump(raw, f)
            old = os.environ.get("SWP_CC_CONFIG")
            os.environ["SWP_CC_CONFIG"] = f.name
            try:
                with self.assertRaises(config_mod.ConfigError):
                    config_mod.load_contract_check()
            finally:
                os.unlink(f.name)
                if old is None:
                    os.environ.pop("SWP_CC_CONFIG", None)
                else:
                    os.environ["SWP_CC_CONFIG"] = old


class ContractCheckFlow(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.store = Store(":memory:")

    def _imp(self, name, now=NOW):
        return intake.import_order(self.cfg, self.store, RAW[name], pubkey=PUB, now=now)

    def _verifier(self, rpc, clock):
        return Verifier(self.cfg, self.store, rpc, on_paid=lambda o: None, log=lambda m: None, clock=lambda: clock)

    def test_quick_usdc_import_and_pay_starts_clock(self):
        r = self._imp("cc_quick_usdc")
        self.assertEqual((r["request"], r["status"], r["state"]), ("imported", "imported", "payment_pending"))
        o = self.store.get_order(r["order_id"])
        self.assertEqual((o["tier_id"], o["amount_atomic"], o["contact"], o["subject"]), ("cc_quick", 49_000_000, "dev@example.org", None))
        self.assertEqual(o["expires_at"], o["created_at"] + 86400)
        req = cc.get(self.store, o["id"])
        self.assertEqual(req["registry_opt_in"], 0)
        self.assertIsNone(req["registry_opt_in_confirmation"])
        self.assertEqual(self._imp("cc_quick_usdc")["request"], "already_imported")
        tx = usdc_tx(49_000_000, reference=o["reference"], block_time=NOW + 30)
        rpc = FakeRpc({"s1": tx}, {o["reference"]: [{"signature": "s1", "confirmationStatus": "finalized", "err": None}]})
        self.assertEqual(self._verifier(rpc, NOW + 90).run_once(), 1)
        req = cc.get(self.store, o["id"])
        self.assertEqual(req["state"], "paid")
        self.assertEqual(req["clock_started_at"], NOW + 90)

    def test_amount_alone_never_matches(self):
        r = self._imp("cc_quick_usdc")
        o = self.store.get_order(r["order_id"])
        rpc = FakeRpc({"s1": usdc_tx(49_000_000, block_time=NOW + 30)}, {})
        self.assertEqual(self._verifier(rpc, NOW + 90).run_once(), 0)
        self.assertEqual(self.store.get_order(o["id"])["status"], "pending")

    def test_standard_sol_24h_session_15min_quote_and_registry(self):
        r = self._imp("cc_standard_sol")
        o = self.store.get_order(r["order_id"])
        self.assertEqual(o["currency"], "SOL")
        self.assertEqual(o["expires_at"], o["created_at"] + 86400)
        self.assertEqual(o["sol_quote_expires_at"], o["created_at"] + 900)
        self.assertEqual(o["amount_atomic"], intake.lamports_for(149_000_000, float(o["sol_quote_usd"])))
        req = cc.get(self.store, o["id"])
        self.assertEqual(req["registry_opt_in"], 1)
        self.assertIn("public registry entry", req["registry_opt_in_confirmation"])

    def test_tampered_request_block_refused(self):
        t = intake.email_text(RAW["cc_quick_usdc"])
        start = t.index(intake.CC_BEGIN) + len(intake.CC_BEGIN) + 1
        bad = t[:start] + ("A" if t[start] != "A" else "B") + t[start + 1:]
        with self.assertRaises(intake.IntakeError):
            intake.import_order(self.cfg, self.store, bad, pubkey=PUB, now=NOW)
        self.assertEqual(self.store.list_orders(), [])

    def test_overpay_uses_contract_check_policy(self):
        r = self._imp("cc_quick_usdc")
        o = self.store.get_order(r["order_id"])
        c = credit_for(self.cfg, o, 60_000_000)
        self.assertEqual(c["policy"], "contract_check_refund_on_request_or_review_credit")
        self.assertEqual((c["overpayment_atomic"], c["extra_credits"], c["extra_access_days"]), (11_000_000, 0, 0))
        self.assertIn("refund on request", credit_note(c))

    def test_custom_quote_flow_end_to_end(self):
        rid = META["cc_custom"]
        r = self._imp("cc_custom_request")
        self.assertEqual((r["request"], r["state"]), ("imported", "submitted"))
        self.assertNotIn("status", r)                 # no order or payment yet
        # acceptance before an approved quote is refused
        with self.assertRaises(intake.IntakeError):
            self._imp("cc_custom_accept_usdc")
        cc.set_state(self.store, rid, "scoping", now=NOW)
        p = META["quote_payload"]
        cc.draft_quote(self.store, rid, p["u"], p["d"], p["s"], self.cfg, now=NOW)
        self.assertEqual(cc.get(self.store, rid)["state"], "quote_approval")     # internal state
        seed = bytes.fromhex(META["quote_seed_hex"])
        q = cc.approve_quote(self.store, rid, seed, now=p["i"])
        self.assertEqual(q["quote_code"], META["quote_code"])                    # same code the Worker accepted
        self.assertTrue(q["link"].startswith("https://solwhalelabs.com/contract-check/#quote="))
        self.assertEqual(cc.get(self.store, rid)["state"], "quote_ready")
        a = self._imp("cc_custom_accept_usdc")
        self.assertEqual(a["status"], "imported")
        o = self.store.get_order(rid)
        self.assertEqual((o["amount_atomic"], o["contact"], o["tier_id"]), (450_000_000, "dev@example.org", "cc_custom"))
        self.assertEqual(cc.get(self.store, rid)["state"], "payment_pending")
        self.assertIsNone(cc.get(self.store, rid)["clock_started_at"])

    def test_expired_quote_refused(self):
        rid = META["cc_custom"]
        self._imp("cc_custom_request")
        cc.set_state(self.store, rid, "scoping", now=NOW)
        p = META["quote_payload"]
        cc.draft_quote(self.store, rid, p["u"], p["d"], p["s"], self.cfg, now=NOW)
        cc.approve_quote(self.store, rid, bytes.fromhex(META["quote_seed_hex"]), now=p["i"] - 8 * 86400)
        with self.assertRaises(intake.IntakeError):
            self._imp("cc_custom_accept_usdc")

    def test_quote_draft_limits(self):
        rid = META["cc_custom"]
        self._imp("cc_custom_request")
        cc.set_state(self.store, rid, "scoping", now=NOW)
        for usdc in ("298.99", "5000.01", "450", "abc"):
            with self.subTest(usdc=usdc), self.assertRaises(Exception):
                cc.draft_quote(self.store, rid, usdc, "5 days", "scope", self.cfg, now=NOW)

    def test_state_machine_and_tier_change_pauses_clock(self):
        r = self._imp("cc_quick_usdc")
        rid = r["order_id"]
        with self.assertRaises(cc.CCError):
            cc.set_state(self.store, rid, "quote_ready", now=NOW)
        cc.set_state(self.store, rid, "paid", now=NOW + 10)
        self.assertEqual(cc.get(self.store, rid)["clock_started_at"], NOW + 10)
        cc.set_state(self.store, rid, "needs_tier_change", now=NOW + 20)
        self.assertIsNone(cc.get(self.store, rid)["clock_started_at"])
        cc.set_state(self.store, rid, "paid", now=NOW + 30, note="resolved")
        self.assertEqual(cc.get(self.store, rid)["clock_started_at"], NOW + 30)
        self.assertIn("quote_approval", cc.INTERNAL_STATES)

    def test_quote_key_file_rules(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "quote.key"
            pub = cc.keygen(p)
            self.assertEqual(len(pub), 64)
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(cc.load_quote_key(p)), 32)
            with self.assertRaises(cc.CCError):
                cc.keygen(p)
            os.chmod(p, 0o644)
            with self.assertRaises(cc.CCError):
                cc.load_quote_key(p)


if __name__ == "__main__":
    unittest.main()
