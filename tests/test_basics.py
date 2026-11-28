import json
import re
import os
import unittest
from pathlib import Path

from solwhale_pay import config as config_mod
from solwhale_pay.base58 import b58decode, b58encode, is_on_curve, is_valid_pubkey, random_pubkey
from solwhale_pay.orders import OrderError, create_order, payment_request
from solwhale_pay.solanapay import amount_to_str, build_url, str_to_atomic
from solwhale_pay.store import Store
from tests.helpers import MINT, RECIPIENT, make_cfg


class Base58(unittest.TestCase):
    def test_roundtrip_and_known(self):
        self.assertEqual(len(b58decode(RECIPIENT)), 32)
        self.assertEqual(b58encode(b58decode(RECIPIENT)), RECIPIENT)
        self.assertEqual(b58encode(b"\0\0ab"), "11" + b58encode(b"ab"))
        with self.assertRaises(ValueError):
            b58decode("0OIl")

    def test_curve_check(self):
        self.assertTrue(is_on_curve(b58decode(RECIPIENT)))   # a real wallet key is on the curve
        self.assertTrue(is_on_curve(b58decode(MINT)))
        self.assertFalse(is_on_curve(b"\xff" * 32))

    def test_random_pubkey(self):
        a, b = random_pubkey(), random_pubkey()
        self.assertNotEqual(a, b)
        self.assertTrue(is_valid_pubkey(a) and is_on_curve(b58decode(a)))


class SolanaPay(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(amount_to_str(15_770_000, 6), "15.77")
        self.assertEqual(amount_to_str(100_000_000, 9), "0.1")
        self.assertEqual(amount_to_str(15_000_000, 6), "15")
        self.assertEqual(str_to_atomic("0.10", 9), 100_000_000)
        with self.assertRaises(ValueError):
            str_to_atomic("0.0000000001", 9)
        with self.assertRaises(ValueError):
            str_to_atomic("-1", 6)

    def test_url(self):
        u = build_url(RECIPIENT, 15_000_000, 6, "REF", spl_token=MINT, label="A B", message="m&n", memo="SWP-1")
        self.assertEqual(u, f"solana:{RECIPIENT}?amount=15&spl-token={MINT}&reference=REF&label=A%20B&message=m%26n&memo=SWP-1")
        u = build_url(RECIPIENT, 1, 9, "REF")
        self.assertIn("amount=0.000000001", u)
        self.assertNotIn("spl-token", u)


class Orders(unittest.TestCase):
    def setUp(self):
        self.cfg, self.store = make_cfg(), Store(":memory:")
        self.addCleanup(self.store.db.close)

    def test_create_and_request(self):
        o = create_order(self.cfg, self.store, "alerts_30d", "USDC", contact="buyer@example.com", now=1000)
        self.assertIsNone(o["unique_atomic"])
        self.assertTrue(o["id"].startswith("SWP-"))
        req = payment_request(self.cfg, o)
        self.assertIn("reference=" + o["reference"], req["solana_pay_url"])
        self.assertIn("memo=" + o["id"], req["solana_pay_url"])
        self.assertEqual(req["amount"], "9")
        self.assertNotIn("manual_exact_amount", req)
        self.assertEqual(self.store.get_order(o["id"])["status"], "pending")

    def test_unique_amount_fallback_is_ignored_with_no_switch(self):
        cfg = make_cfg(payment={**make_cfg().raw["payment"], "unique_amount_fallback": True})
        o = create_order(cfg, self.store, "alerts_30d", "USDC", contact="buyer@example.com", now=1000)
        self.assertIsNone(o["unique_atomic"])
        self.assertNotIn("manual_exact_amount", payment_request(cfg, o))
        self.assertFalse(hasattr(cfg, "unique_fallback") and cfg.unique_fallback)

    def test_validation(self):
        for kw in [dict(tier_id="nope", currency="USDC"), dict(tier_id="alerts_30d", currency="BTC"),
                   dict(tier_id="alerts_30d", currency="USDC", contact="<script>")]:
            with self.assertRaises(OrderError):
                create_order(self.cfg, self.store, kw.pop("tier_id"), kw.pop("currency"), **kw)
        with self.assertRaises(OrderError):  # report needs a valid subject
            create_order(self.cfg, self.store, "wallet_report", "USDC", subject="not-an-address", contact="a@b.co")
        with self.assertRaises(OrderError):
            create_order(self.cfg, self.store, "alerts_30d", "USDC", contact="no-email")
        o = create_order(self.cfg, self.store, "wallet_report", "USDC", subject=RECIPIENT, contact="a@b.co")
        self.assertEqual(o["subject"], RECIPIENT)

    def test_many_pending_orders_share_the_list_price(self):
        amounts = [create_order(self.cfg, self.store, "alerts_30d", "USDC", contact="buyer@example.com")["amount_atomic"]
                   for _ in range(8)]
        self.assertEqual(len(set(amounts)), 1)

    def test_create_order_refuses_webhook(self):
        for url in ("https://example.com/hook", "http://127.0.0.1:9/hook", "http://example.com/hook"):
            with self.assertRaises(OrderError) as ctx:
                create_order(self.cfg, self.store, "alerts_30d", "USDC", contact="buyer@example.com",
                             webhook=url)
            self.assertIn("email-only", str(ctx.exception).lower())
        self.assertEqual(self.store.pending(), [])
        o = create_order(self.cfg, self.store, "alerts_30d", "USDC", contact="buyer@example.com")
        self.assertIsNone(o.get("webhook_url"))

    def test_cli_new_order_rejects_webhook_flag(self):
        from solwhale_pay.cli import main
        with self.assertRaises(SystemExit) as ctx:
            main(["new-order", "--tier", "alerts_30d", "--currency", "USDC",
                  "--email", "buyer@example.com", "--webhook", "https://example.com/hook"])
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertEqual(self.store.pending(), [])

    def test_references_unique(self):
        refs = {create_order(self.cfg, self.store, "alerts_30d", "USDC", contact="buyer@example.com")["reference"] for _ in range(20)}
        self.assertEqual(len(refs), 20)


class ConfigTests(unittest.TestCase):
    ROOT = Path(config_mod.ROOT)

    def test_default_config_valid_and_placeholder(self):
        cfg = config_mod.load()
        self.assertFalse(cfg.placeholder)
        self.assertTrue(cfg.orders_allowed())
        self.assertFalse(cfg.public_api)
        self.assertEqual(cfg.recipient, RECIPIENT)

    def test_site_config_in_sync(self):
        site = json.loads((Path(config_mod.ROOT) / "site" / "config.json").read_text())
        self.assertEqual(site, config_mod.load().public(), "run: python3 -m solwhale_pay build-site")

    def test_no_secret_fields_published(self):
        txt = json.dumps(config_mod.load().public()).lower()
        for bad in ("secret", "private_key", "seed phrase", "token_hook", "api-key", "apikey"):
            self.assertNotIn(bad, txt)

    def test_bad_recipient_rejected(self):
        with self.assertRaises(config_mod.ConfigError):
            make_cfg(payment={"recipient": "nope", "usdc_mint": MINT})



    def test_no_cash_refund_promise(self):
        refund = (
            "No cash refunds. Overpayments are credited as extra reports or alert time. "
            "A verified order not delivered within 24h is delivered or credited. "
            "Late payments are reviewed by hand. Refund requests are reviewed, with no promise of a refund."
        )
        # Page/FAQ refund wording (same terms, slightly different sentences).
        page_refund = (
            "There are no cash refunds. Overpayments are credited as extra reports or alert time. "
            "If a verified order is not delivered within 24 hours, we deliver it or credit the order. "
            "Late payments are reviewed by hand. Questions or refunds: "
            '<a class="support-link" href="mailto:support@solwhalelabs.com">support@solwhalelabs.com</a>. '
            "Refund requests are reviewed. This does not promise a cash refund."
        )
        exact = [self.ROOT / "config" / "product.json", self.ROOT / "site" / "config.json",
                 self.ROOT / "docs" / "OPERATOR.md", self.ROOT / "docs" / "ARCHITECTURE.md"]
        forbidden = ("full refund is sent to the paying wallet", "refunded in full to the paying wallet",
                     "cash refunds are available")
        for path in exact:
            if not path.exists():
                continue
            text = path.read_text()
            self.assertIn(refund, text, msg=f"{path}: missing exact refund wording")
            low = text.lower()
            for phrase in forbidden:
                self.assertNotIn(phrase, low, msg=f"{path}: cash-refund promise")
        html = (self.ROOT / "site" / "index.html").read_text()
        self.assertIn(page_refund, html)
        for phrase in forbidden:
            self.assertNotIn(phrase, html.lower())

    def test_no_amount_match_switch_or_third_party_market_feed(self):
        skip = {".git", "__pycache__", "data"}
        offenders = []
        for pth in self.ROOT.rglob("*"):
            if not pth.is_file() or any(part in skip for part in pth.parts):
                continue
            if pth.suffix in {".pyc", ".png", ".jpg", ".sqlite", ".db"}:
                continue
            if "tests" in pth.parts:
                continue
            try:
                text = pth.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            low = text.lower()
            rel = str(pth.relative_to(self.ROOT))
            if "dexscreener" in low:
                offenders.append((rel, "dexscreener"))
            if "5-30 s" in low or "5-30s" in low:
                offenders.append((rel, "timed delivery"))
            if pth.name != "qrcode.js" and "instant" in low and "not instant" not in low:
                # allow comments that explicitly forbid instant delivery
                if "don't promise instant" in low or "do not promise instant" in low:
                    pass
                else:
                    offenders.append((rel, "instant"))
        self.assertEqual(offenders, [], f"forbidden wording in {offenders}")
        prod = (self.ROOT / "config" / "product.json").read_text()
        self.assertNotIn("unique_amount_fallback", prod)
        html = (self.ROOT / "site" / "index.html").read_text().lower()
        self.assertNotIn("rss", html); self.assertNotIn("webhook", html)
        self.assertIn("a web page for alerts is not built yet", html)
        self.assertNotIn("delivered by email digest, a private rss feed, the web page", html)
        self.assertIn("on-chain data only", html)

    def test_pay_to_matches_in_repo_fixture(self):
        cfg = config_mod.load()
        fixture = json.loads((self.ROOT / "config" / "pay_to.example.json").read_text())
        self.assertEqual(cfg.recipient, fixture["pay_to"])
        self.assertEqual(cfg.recipient, config_mod.APPROVED_SALES)
        self.assertEqual(cfg.pay_to_file.resolve(), (self.ROOT / "config" / "pay_to.example.json").resolve())

    def test_helpers_load_recipient_via_config(self):
        from tests.helpers import RECIPIENT
        self.assertEqual(RECIPIENT, config_mod.APPROVED_SALES)
        self.assertEqual(RECIPIENT, config_mod.load().recipient)

    def test_recipient_allowlist_refuses_other_addresses(self):
        other = "CDf6xGYwXewzHHypf9ptYW95UR3EFoz3VWR83nwaZN4f"
        with self.assertRaises(config_mod.ConfigError) as ctx:
            make_cfg(payment={**make_cfg().raw["payment"], "recipient": other, "usdc_mint": MINT})
        self.assertIn("approved Sales", str(ctx.exception))
        ok = make_cfg(payment={**make_cfg().raw["payment"], "recipient": config_mod.APPROVED_SALES, "usdc_mint": MINT})
        self.assertEqual(ok.recipient, config_mod.APPROVED_SALES)

    def test_unapproved_recipient_env_var_does_not_bypass_allowlist(self):
        other = "CDf6xGYwXewzHHypf9ptYW95UR3EFoz3VWR83nwaZN4f"
        prev = os.environ.get("SWP_ALLOW_UNAPPROVED_RECIPIENT")
        os.environ["SWP_ALLOW_UNAPPROVED_RECIPIENT"] = "1"
        try:
            with self.assertRaises(config_mod.ConfigError) as ctx:
                make_cfg(payment={**make_cfg().raw["payment"], "recipient": other, "usdc_mint": MINT})
            self.assertIn("approved Sales", str(ctx.exception))
        finally:
            if prev is None:
                os.environ.pop("SWP_ALLOW_UNAPPROVED_RECIPIENT", None)
            else:
                os.environ["SWP_ALLOW_UNAPPROVED_RECIPIENT"] = prev
        self.assertNotIn("SWP_ALLOW_UNAPPROVED_RECIPIENT",
                         (self.ROOT / "solwhale_pay" / "config.py").read_text())

    def test_published_prices_and_pay_to_fixture(self):
        fixture = json.loads((self.ROOT / "config" / "pay_to.example.json").read_text())
        html = (self.ROOT / "site" / "index.html").read_text()
        self.assertIn("5 USDC", html)
        self.assertIn("3 USDC", html)
        self.assertIn("9 USDC", html)
        self.assertNotIn("12 USDC", html)  # bundle_5 is not offered online
        self.assertIn('"USDC": "12.00"', (self.ROOT / "config" / "product.json").read_text())
        self.assertNotIn("10 USDC", html)
        self.assertNotIn("15 USDC", html)
        self.assertNotIn("20 USDC", html)
        ours = (self.ROOT / "config" / "product.json").read_text()
        self.assertNotIn(fixture["pay_to"], ours)
        self.assertIn("pay_to_file", ours)
        self.assertNotIn("analytics/", ours)
        self.assertNotIn("../..", ours)
        cfg_src = (self.ROOT / "solwhale_pay" / "config.py").read_text()
        self.assertNotIn("analytics/", cfg_src)
        self.assertNotIn("../..", cfg_src)

    def test_approved_prices(self):
        cfg = config_mod.load()
        self.assertEqual(cfg.price_usdc_atomic("wallet_report"), 5_000_000)
        self.assertEqual(cfg.price_usdc_atomic("token_report"), 3_000_000)
        self.assertEqual(cfg.price_usdc_atomic("bundle_5"), 12_000_000)
        self.assertEqual(cfg.price_usdc_atomic("alerts_30d"), 9_000_000)
        self.assertEqual(cfg.credit_unit_usdc_atomic(), 2_400_000)  # 12 USDC / 5 credits


class CreditAndQuote(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()

    def test_overpay_maps_to_credit_units(self):
        from solwhale_pay.credit import credit_for, credit_note
        # wallet report 5 USDC; pay 17 USDC -> 2 extra units (2 credits) + 2 USDC residual -> 0 extra pack-units (unit 2.40)
        order = {"amount_atomic": 5_000_000, "tier_id": "wallet_report", "currency": "USDC"}
        c = credit_for(self.cfg, order, 17_000_000)
        self.assertEqual(c["overpayment_atomic"], 12_000_000)
        self.assertEqual(c["extra_units"], 2)
        self.assertEqual(c["extra_credits"], 2)  # 2 * 1 credit; residual 2 USDC < 2.40 unit
        self.assertTrue(c["notice"])  # > 1 USDC
        self.assertIn("credit", credit_note(c))

        # residual 3 USDC on a 5 USDC order: 8 USDC paid -> 1 pack credit (2.40) leftover 0.60
        c = credit_for(self.cfg, order, 8_000_000)
        self.assertEqual(c["extra_units"], 0)
        self.assertEqual(c["residual_credits"], 1)
        self.assertEqual(c["extra_credits"], 1)

    def test_alerts_overpay_maps_to_days(self):
        from solwhale_pay.credit import credit_for
        order = {"amount_atomic": 9_000_000, "tier_id": "alerts_30d", "currency": "USDC"}
        c = credit_for(self.cfg, order, 18_000_000)
        self.assertEqual(c["extra_access_days"], 30)
        self.assertEqual(c["extra_units"], 1)

    def test_sol_quote_stored_and_late_quote_needs_review(self):
        from solwhale_pay.orders import create_order
        from solwhale_pay.store import Store
        from tests.helpers import Env, usdc_tx, fake_sig, RECIP_ATA, T0
        q = {"usd": 100.0, "amount_atomic": 50_000_000, "expires_at": T0 + 15 * 60, "source": "raydium_sol_usdc_reserves"}
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        o = create_order(self.cfg, store, "alerts_30d", "SOL", contact="buyer@example.com", now=T0, quote=q)
        self.assertEqual(o["amount_atomic"], 50_000_000)
        self.assertEqual(o["sol_quote_expires_at"], T0 + 900)
        # pay after quote expiry but still inside a long ttl — needs_review
        e = Env()
        e.store, e.v.store = store, store
        # rebuild verifier bound to this store
        from solwhale_pay.verify import Verifier
        e.v = Verifier(self.cfg, store, e.rpc, on_paid=lambda o: e.paid.append(o["id"]), log=lambda m: None, clock=lambda: e.now)
        from tests.helpers import sol_tx
        sig = fake_sig(9)
        late_bt = T0 + 20 * 60
        e.rpc.add(sig, sol_tx(o["amount_atomic"], reference=o["reference"], block_time=late_bt), [o["reference"]])
        e.now = late_bt + 5
        self.assertEqual(e.v.run_once(), 0)
        row = store.get_order(o["id"])
        self.assertEqual(row["status"], "needs_review")
        self.assertIn("quote expired", row["note"])
        self.assertEqual(e.paid, [])

    def test_overdue_flag(self):
        from solwhale_pay.store import Store
        from solwhale_pay.cli import _flags
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        o = create_order(self.cfg, store, "token_report", "USDC", contact="buyer@example.com", subject=__import__("tests.helpers", fromlist=["RECIPIENT"]).RECIPIENT, now=1000)
        store.settle(o["id"], "SIG", o["amount_atomic"], None, "Payer", 1000, "reference", 1000)
        row = store.get_order(o["id"])
        self.assertNotIn("OVERDUE", _flags(self.cfg, row, now=1000 + 23 * 3600))
        self.assertIn("OVERDUE", _flags(self.cfg, row, now=1000 + 25 * 3600))
        store.mark_delivered(o["id"], now=1000 + 26 * 3600)
        self.assertNotIn("OVERDUE", _flags(self.cfg, store.get_order(o["id"]), now=1000 + 48 * 3600))


if __name__ == "__main__":
    unittest.main()


class SalesPage(unittest.TestCase):
    ROOT = Path(config_mod.ROOT)

    def test_recipient_lives_only_in_config(self):
        """The Sales receiving address is one config value, used by the verifier and (via
        generated site/config.json) the page. It must not be hardcoded in source."""
        addr = config_mod.load().recipient
        self.assertTrue(is_valid_pubkey(addr))
        self.assertEqual(RECIPIENT, addr)
        allowed = {
            self.ROOT / "config" / "product.json",
            self.ROOT / "config" / "pay_to.example.json",  # in-repo default pay-to fixture
            self.ROOT / "site" / "config.json",  # generated by: python3 -m solwhale_pay build-site
            self.ROOT / "site" / "index.html",  # static copy names the Sales address
            self.ROOT / "solwhale_pay" / "config.py",  # allowlist pin
        }
        skip_dirs = {".git", "__pycache__", "data"}
        offenders = []
        for p in self.ROOT.rglob("*"):
            if not p.is_file() or any(part in skip_dirs for part in p.parts):
                continue
            if p.resolve() in {a.resolve() for a in allowed}:
                continue
            # Signed intake-email fixtures (made by the order Worker) must carry the Sales address.
            if p.parent.resolve() == (self.ROOT / "tests" / "fixtures" / "intake").resolve():
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if addr in text:
                offenders.append(str(p.relative_to(self.ROOT)))
        self.assertEqual(offenders, [], f"receiving address hardcoded in {offenders}")

    def test_published_emails_are_allowlisted(self):
        allowed = {
            "hello@solwhalelabs.com",
            "support@solwhalelabs.com",
            "orders@solwhalelabs.com",
        }
        email_re = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        files = []
        for r in (self.ROOT / "site", self.ROOT / "docs", self.ROOT / "README.md"):
            if r.is_file():
                files.append(r)
            elif r.is_dir():
                files.extend(
                    p for p in r.rglob("*")
                    if p.is_file() and p.suffix.lower() in {".html", ".md", ".txt"}
                )
        offenders = []
        for path in files:
            for addr in email_re.findall(path.read_text(encoding="utf-8")):
                if addr.lower() not in allowed:
                    offenders.append(f"{path.relative_to(self.ROOT)}:{addr}")
        self.assertEqual(offenders, [], f"email not on the allowlist: {offenders}")

    def test_nfa_is_footer_only(self):
        html = (self.ROOT / "site" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"Not financial advice\.", html)), 1)
        start, end = html.find("<footer"), html.find("</footer>")
        self.assertGreaterEqual(start, 0)
        self.assertGreater(end, start)
        self.assertIn("Not financial advice.", html[start:end + len("</footer>")])
        self.assertNotIn("Not financial advice.", html[: html.find("<body")])
        lead = re.search(r'id="product-summary">([^<]+)', html)
        self.assertIsNotNone(lead)
        self.assertNotIn("financial advice", lead.group(1).lower())


    def test_checkout_open_online_wording(self):
        html = (self.ROOT / "site" / "index.html").read_text()
        low = html.lower()
        self.assertNotIn("checkout is not open yet", low)
        self.assertNotIn("do not send funds until checkout opens", low)
        self.assertNotIn("not for sale until checkout opens", low)
        self.assertNotIn("draft-banner", html)
        self.assertNotRegex(html, r"email your order|email to order|order email|email us|confirm the credits")
        self.assertIn("Do not send funds until the checkout shows", html)
        self.assertNotIn("5 report credits", html)
        self.assertNotIn("bundle_5", json.dumps(config_mod.load().public()))
        self.assertFalse(config_mod.load().placeholder)
        self.assertTrue(config_mod.load().orders_allowed())
        self.assertFalse(config_mod.load().public_api)
        self.assertFalse(hasattr(config_mod.load(), "unique_fallback") and config_mod.load().unique_fallback)
        self.assertIn("hello@solwhalelabs.com", html)
        self.assertIn("support@solwhalelabs.com", html)
        self.assertIn("This does not promise a cash refund.", html)
        self.assertNotIn("webhook", html.lower())
        self.assertNotIn("Telegram", html)
        self.assertNotIn("TBD", html)
        self.assertNotIn("SWW-", html)
        self.assertNotIn("sample-report-blurb", html)
        self.assertNotIn("TODO(", html)
        self.assertNotIn("[TELEGRAM", html)
        self.assertNotIn("BotFather", html)
        self.assertNotIn("full refund is sent to the paying wallet", html.lower())

    def test_eight_sections_in_order(self):
        html = (self.ROOT / "site" / "index.html").read_text()
        ids = ["product-headline", "what", "products", "sample", "how-to-pay", "status", "faq", "disclaimer"]
        pos = [html.index(f'id="{i}"') for i in ids]
        self.assertEqual(pos, sorted(pos))
        self.assertIn("On-chain Solana reports from our data sources", html)
        self.assertNotRegex(html.lower(), r"\bpublic\b")
        self.assertIn("not a full indexer", html)
        self.assertIn("not financial, investment, legal or tax advice", html.lower())
        self.assertNotIn("walletconnect", html.lower())
        self.assertNotIn("PLACEHOLDER COPY", html)
