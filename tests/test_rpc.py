"""RPC URL hardening: no silent default, reject empty and cleartext non-loopback URLs."""
import inspect
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from solwhale_pay import config as config_mod
from solwhale_pay import quote as quote_mod
from solwhale_pay import rpc as rpc_mod
from solwhale_pay.quote import quote_sol
from solwhale_pay.rpc import RpcClient, RpcError, validate_rpc_url
from tests.helpers import make_cfg

PINNED_RPC = "https://api.mainnet-beta.solana.com"


class RpcHardening(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in ("SOLANA_RPC_URL", "SWP_PRO_ROOT")}
        os.environ.pop("SOLANA_RPC_URL", None)
        os.environ.pop("SWP_PRO_ROOT", None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_empty_url_rejected(self):
        with self.assertRaises(RpcError):
            RpcClient("")
        with self.assertRaises(RpcError):
            RpcClient(None)
        with self.assertRaises(ValueError):
            validate_rpc_url("   ")
        raw = json.loads((Path(config_mod.ROOT) / "config" / "product.json").read_text())
        raw["network"]["rpc_url"] = ""
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.Config(raw)
        self.assertIn("empty", str(ctx.exception).lower())
        raw.pop("network")
        with self.assertRaises(config_mod.ConfigError):
            config_mod.Config(raw)

    def test_http_non_loopback_rejected(self):
        for url in (
            "http://api.mainnet-beta.solana.com",
            "http://example.com",
            "http://8.8.8.8:8899",
        ):
            with self.assertRaises(RpcError):
                RpcClient(url)
            raw = json.loads((Path(config_mod.ROOT) / "config" / "product.json").read_text())
            raw["network"]["rpc_url"] = url
            with self.assertRaises(config_mod.ConfigError):
                config_mod.Config(raw)
        # Loopback HTTP is allowed for tests / a local validator.
        self.assertEqual(RpcClient("http://127.0.0.1:8899").url, "http://127.0.0.1:8899")
        self.assertEqual(RpcClient("http://localhost:8899").url, "http://localhost:8899")
        self.assertEqual(RpcClient("http://[::1]:8899").url, "http://[::1]:8899")

    def test_no_default_rpc(self):
        self.assertFalse(hasattr(rpc_mod, "DEFAULT_RPC"))
        param = inspect.signature(RpcClient.__init__).parameters["url"]
        self.assertIs(param.default, inspect.Parameter.empty)
        with self.assertRaises(TypeError):
            RpcClient()
        cfg = config_mod.load()
        self.assertEqual(cfg.rpc_url, PINNED_RPC)
        prod = json.loads((Path(config_mod.ROOT) / "config" / "product.json").read_text())
        self.assertEqual(prod["network"]["rpc_url"], PINNED_RPC)

    def test_quote_uses_configured_rpc_url(self):
        cfg = make_cfg()
        self.assertEqual(cfg.rpc_url, PINNED_RPC)
        seen = {}

        class Capture:
            def __init__(self, url, **_kw):
                seen["url"] = url

            def call(self, method, params):
                if method != "getTokenAccountBalance":
                    raise AssertionError(f"unexpected RPC method {method}")
                vault = params[0]
                if vault == quote_mod.SOL_VAULT:
                    return {"value": {"uiAmountString": "100"}}
                return {"value": {"uiAmountString": "15000"}}

        with patch("solwhale_pay.rpc.RpcClient", Capture):
            q = quote_sol(cfg, 5_000_000)
        self.assertEqual(seen["url"], cfg.rpc_url)
        self.assertEqual(seen["url"], PINNED_RPC)
        self.assertEqual(q["source"], "raydium_sol_usdc_reserves")
        self.assertEqual(q["usd"], 150.0)
        self.assertGreater(q["amount_atomic"], 0)
