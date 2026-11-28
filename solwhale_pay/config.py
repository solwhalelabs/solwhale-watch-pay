"""Config loading and validation. The config file holds no secrets; env vars override paths/RPC.

The receiving address is read from the JSON file in payment.pay_to_file
(default: config/pay_to.example.json) or $SWP_PAY_TO_FILE / $SOLWHALE_PRODUCT_JSON.
Config load then checks it against the approved Sales allowlist and refuses to start
on any other value (including payment.recipient or a pay_to file / env path that
points elsewhere). There is no environment variable that bypasses the allowlist.
"""
import json
import os
import re
from pathlib import Path

from .base58 import is_valid_pubkey
from .rpc import validate_rpc_url
from .solanapay import str_to_atomic

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "product.json"
SOL_DECIMALS = 9
CURRENCIES = ("USDC", "SOL")
DEFAULT_PAY_TO_FILE = ROOT / "config" / "pay_to.example.json"
# Only this Sales account may receive payments. A wrong env path or leftover recipient must not start.
APPROVED_SALES = "EswD7FenHrwKLHpfNkEXZctd1Luz5yLKEsUjFv1TCA4H"
ALLOWED_RECIPIENTS = frozenset({APPROVED_SALES})
# EVM (Base) USDC payments, Phase 2. Off unless SWP_EVM_ENABLED=1. Only the Sales EVM address may receive;
# the token is Circle's native USDC on Base (https://developers.circle.com/stablecoins/usdc-contract-addresses).
# Addresses are compared lowercase. There is no setting that changes these; a config naming another one refuses to start.
APPROVED_EVM_SALES = "0x672791c02ff009e8ba37a4c59ed9e2e0f67d201d"
BASE_CHAIN_ID = 8453
BASE_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
DEFAULT_EVM_RPC_URLS = ("https://base-rpc.publicnode.com", "https://mainnet.base.org")


class ConfigError(Exception):
    pass


def resolve_pay_to_file(raw, root=ROOT):
    env = os.environ.get("SWP_PAY_TO_FILE") or os.environ.get("SOLWHALE_PRODUCT_JSON")
    if env:
        return Path(env)
    specified = (raw.get("payment") or {}).get("pay_to_file")
    if specified:
        p = Path(specified)
        return p if p.is_absolute() else (root / p)
    return DEFAULT_PAY_TO_FILE


def load_pay_to(raw, root=ROOT):
    """Return the Sales receiving address from the configured pay_to file."""
    path = resolve_pay_to_file(raw, root)
    if not path.is_file():
        raise ConfigError(f"pay_to file not found: {path}. Set SWP_PAY_TO_FILE or payment.pay_to_file.")
    with open(path) as f:
        pro = json.load(f)
    addr = pro.get("pay_to", "")
    if not is_valid_pubkey(addr):
        raise ConfigError(f"{path}: pay_to is not a valid Solana address")
    return addr, path.resolve()


class Config:
    def __init__(self, raw: dict, root=None):
        self.raw = raw
        self.root = Path(root) if root else ROOT
        pay = raw.get("payment", {})
        # Tests may inject a recipient to avoid touching the pro file; production configs must not.
        if pay.get("recipient"):
            if not is_valid_pubkey(pay["recipient"]):
                raise ConfigError("payment.recipient is not a valid Solana address")
            self.recipient = pay["recipient"]
            self.pay_to_file = None
        else:
            self.recipient, self.pay_to_file = load_pay_to(raw, self.root)
        self.usdc_mint = pay.get("usdc_mint", "")
        self.usdc_decimals = int(pay.get("usdc_decimals", 6))
        self.ttl_seconds = int(pay.get("order_ttl_minutes", 1440)) * 60
        self.sol_quote_seconds = int(pay.get("sol_quote_valid_minutes", 15)) * 60
        self.grace_seconds = int(pay.get("expiry_grace_minutes", 60)) * 60
        self.skew = int(pay.get("clock_skew_seconds", 120))
        self.delivery_sla_seconds = int(pay.get("delivery_sla_hours", 24)) * 3600
        self.overpay_notice = {k: int(v) for k, v in pay.get("overpayment_notice_atomic", {}).items()}
        self.tiers = {t["id"]: t for t in raw.get("tiers", [])}
        self.cc = load_contract_check(self.root)
        for t in self.cc.get("products", []):
            self.tiers[t["id"]] = {
                "needs_subject": None, "needs_email": True, "credits": 0, "access_days": None,
                "fulfil": "manual", **t, "service": "contract_check",
            }
        self.placeholder = bool(raw.get("placeholder", False))
        self.public_api = bool(raw.get("site", {}).get("public_api", False))
        env_rpc = (os.environ.get("SOLANA_RPC_URL") or "").strip()
        file_rpc = str((raw.get("network") or {}).get("rpc_url") or "").strip()
        self.rpc_url = env_rpc or file_rpc
        self.data_dir = Path(os.environ.get("SWP_DATA_DIR") or (self.root / "data"))
        self.allow_placeholder = os.environ.get("SWP_ALLOW_PLACEHOLDER") == "1"
        pro = os.environ.get("SWP_PRO_ROOT") or (raw.get("delivery") or {}).get("pro_root") or ""
        pro = str(pro).strip()
        if pro:
            self.pro_root = Path(pro)
            if not self.pro_root.is_absolute():
                self.pro_root = (self.root / self.pro_root).resolve()
        else:
            self.pro_root = None
        env_recipient = os.environ.get("SWP_RECIPIENT")
        if env_recipient:
            if not is_valid_pubkey(env_recipient):
                raise ConfigError("SWP_RECIPIENT is not a valid Solana address")
            self.recipient = env_recipient
        self._check_recipient_allowlist()
        self._load_evm(pay.get("evm") or {})
        self.validate()

    def _load_evm(self, ev):
        """Base USDC settings. Enabled only by the SWP_EVM_ENABLED=1 environment switch (never by the file).
        When enabled, anything but the approved Sales address, the Circle USDC contract and chain 8453 refuses to start."""
        self.evm_enabled = os.environ.get("SWP_EVM_ENABLED") == "1"
        urls = [u.strip() for u in (os.environ.get("SWP_EVM_RPC_URLS") or "").split(",") if u.strip()] \
            or list(ev.get("rpc_urls") or DEFAULT_EVM_RPC_URLS)
        self.evm = {
            "chain": str(ev.get("chain", "base")), "chain_id": int(ev.get("chain_id", BASE_CHAIN_ID)),
            "recipient": str(ev.get("recipient", APPROVED_EVM_SALES)).lower(),
            "usdc": str(ev.get("usdc", BASE_USDC)).lower(), "usdc_decimals": int(ev.get("usdc_decimals", 6)),
            "rpc_urls": urls, "confirmations": int(ev.get("confirmations", 120)),
            "log_chunk": int(ev.get("log_chunk", 2000)), "max_chunks_per_poll": int(ev.get("max_chunks_per_poll", 10)),
            "max_lookback_blocks": int(ev.get("max_lookback_blocks", 50000)), "block_seconds": int(ev.get("block_seconds", 2)),
        }
        if not self.evm_enabled:
            return
        e = self.evm
        if (e["chain"], e["chain_id"]) != ("base", BASE_CHAIN_ID):
            raise ConfigError("payment.evm: only Base (chain ID 8453) is supported")
        if e["recipient"] != APPROVED_EVM_SALES:
            raise ConfigError("payment.evm.recipient is not the approved Sales EVM address; refusing to start")
        if e["usdc"] != BASE_USDC or e["usdc_decimals"] != 6:
            raise ConfigError("payment.evm.usdc is not Circle's native USDC on Base; refusing to start")
        if not (1 <= e["confirmations"] <= 10000 and 10 <= e["log_chunk"] <= 10000 and e["max_chunks_per_poll"] >= 1):
            raise ConfigError("payment.evm: confirmations or log settings out of range")
        try:
            e["rpc_urls"] = [validate_rpc_url(u) for u in e["rpc_urls"]]
        except ValueError as ex:
            raise ConfigError("payment.evm.rpc_urls: " + str(ex)) from ex
        if not e["rpc_urls"]:
            raise ConfigError("payment.evm.rpc_urls is empty")

    def _check_recipient_allowlist(self):
        """Refuse to start unless the loaded address is the approved Sales account.

        There is no environment variable or runtime switch that bypasses this check.
        Tests that parse fixture transactions to another owner temporarily add that
        address to this module's ALLOWED_RECIPIENTS in tests/helpers.py only.
        """
        if self.recipient in ALLOWED_RECIPIENTS:
            return
        raise ConfigError(
            "recipient is not the approved Sales address; refusing to start. "
            "Check payment.pay_to_file, payment.recipient, SWP_PAY_TO_FILE, SOLWHALE_PRODUCT_JSON and SWP_RECIPIENT."
        )

    def decimals(self, currency):
        return self.usdc_decimals if currency == "USDC" else SOL_DECIMALS

    def price_usdc_atomic(self, tier_id):
        t = self.tiers[tier_id]
        raw = t.get("prices", {}).get("USDC") or t.get("price_usdc")
        return str_to_atomic(str(raw), self.usdc_decimals)

    def price_atomic(self, tier_id, currency):
        if currency != "USDC":
            raise ConfigError("SOL amounts are quoted at order time; there is no fixed SOL list price")
        return self.price_usdc_atomic(tier_id)

    def credit_unit_usdc_atomic(self):
        """USDC atomic units per credit, from the 5-credit pack if present, else the cheapest 1-credit product."""
        if "bundle_5" in self.tiers and self.tiers["bundle_5"].get("credits"):
            return self.price_usdc_atomic("bundle_5") // int(self.tiers["bundle_5"]["credits"])
        ones = [tid for tid, t in self.tiers.items() if int(t.get("credits") or 0) == 1]
        if not ones:
            return self.usdc_decimals and 10 ** self.usdc_decimals
        return min(self.price_usdc_atomic(tid) for tid in ones)

    def overpay_notice_atomic(self, currency):
        return int(self.overpay_notice.get(currency, 0))

    def validate(self):
        try:
            self.rpc_url = validate_rpc_url(self.rpc_url)
        except ValueError as e:
            raise ConfigError(str(e)) from e
        if not is_valid_pubkey(self.usdc_mint):
            raise ConfigError("payment.usdc_mint is not a valid mint address")
        if not self.tiers:
            raise ConfigError("no tiers configured")
        for tid, t in self.tiers.items():
            try:
                self.price_usdc_atomic(tid)
            except Exception:
                raise ConfigError(f"tier {tid}: bad or missing USDC price")

    def orders_allowed(self):
        """Public/HTTP checkout. The operator CLI may create orders even while this is false."""
        return (not self.placeholder) or self.allow_placeholder

    def refund_terms(self, tier_id):
        """Per-product refund and policy lines shown at checkout."""
        t = self.tiers[tier_id]
        terms = t.get("refund_terms")
        if not terms:
            raise ConfigError(f"tier {tier_id}: refund_terms missing")
        return list(terms)

    def public_contract_check(self):
        """Public fields for the Contract Check checkout page (its own products and policy)."""
        out = []
        for t in self.tiers.values():
            if t.get("service") != "contract_check":
                continue
            out.append({"id": t["id"], "tier": t["tier"], "name": t["name"], "description": t.get("description"),
                        "quoted": bool(t.get("quoted")), "prices": {"USDC": t["prices"]["USDC"]},
                        "refund_terms": list(t["refund_terms"])})
        return out

    def public(self):
        """Fields safe to publish on the static sales page."""
        tiers = []
        for t in self.tiers.values():
            if t.get("service") == "contract_check":
                continue
            if t.get("online") is False:
                continue
            tiers.append({
                "id": t["id"], "name": t["name"], "description": t["description"],
                "access_days": t.get("access_days"), "needs_subject": t.get("needs_subject"),
                "needs_email": t.get("needs_email"), "credits": t.get("credits"),
                "prices": {"USDC": t.get("prices", {}).get("USDC") or str(t.get("price_usdc"))},
            })
        prod = self.raw.get("product", {})
        return {
            "placeholder": self.placeholder,
            "public_api": self.public_api,
            "product": {"name": prod.get("name"), "headline": prod.get("headline"),
                        "summary": prod.get("summary"),
                        "source_url": prod.get("source_url"), "contact": prod.get("contact"),
                        "refund_policy": prod.get("refund_policy")},
            "cluster": self.raw.get("network", {}).get("cluster"),
            "recipient": self.recipient,
            "usdc_mint": self.usdc_mint,
            "tiers": tiers,
            "delivery_instructions": self.raw.get("delivery", {}).get("instructions"),
            "api_base": self.raw.get("site", {}).get("api_base", ""),
        }


def load_contract_check(root=ROOT):
    """Contract Check products (config/contract_check.json or $SWP_CC_CONFIG). Missing file: none."""
    env = os.environ.get("SWP_CC_CONFIG")
    p = Path(env) if env else Path(root) / "config" / "contract_check.json"
    if not p.is_file():
        return {}
    with open(p) as f:
        cc = json.load(f)
    for t in cc.get("products", []):
        if not t.get("refund_terms"):
            raise ConfigError(f"{t.get('id')}: Contract Check product needs its own refund_terms")
        text = " ".join(t["refund_terms"]).lower()
        if "no cash refunds" in text or "overpayments are credited" in text:
            raise ConfigError(f"{t.get('id')}: Contract Check must not use the Watch refund text")
    return cc


def load(path=None) -> Config:
    p = Path(path or os.environ.get("SWP_CONFIG") or DEFAULT_CONFIG)
    with open(p) as f:
        return Config(json.load(f), root=p.parent.parent if p.name == "product.json" else ROOT)
