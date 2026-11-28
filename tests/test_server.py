import json
import threading
import unittest
import urllib.error
import urllib.request

from solwhale_pay.server import RateLimiter, make_handler, serve
from http.server import ThreadingHTTPServer
from tests.helpers import RECIP_ATA, RECIPIENT, T0, Env, fake_sig, usdc_tx


class ServerTests(unittest.TestCase):
    def setUp(self):
        import time
        self.e = Env()
        self.e.v.clock = time.time  # server uses real time for order creation
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.e.cfg, self.e.store, self.e.v, RateLimiter(3, 60)))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.e.store.db.close)

    def req(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                                   headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_config_endpoint(self):
        code, j = self.req("GET", "/api/config")
        self.assertEqual(code, 200)
        self.assertEqual(j["recipient"], RECIPIENT)
        self.assertTrue(j["orders_open"])

    def test_order_flow_and_status(self):
        code, o = self.req("POST", "/api/orders", {"tier": "alerts_30d", "currency": "USDC", "contact": "buyer@example.com"})
        self.assertEqual(code, 201)
        self.assertTrue(o["solana_pay_url"].startswith("solana:" + RECIPIENT))
        code, st = self.req("GET", "/api/orders/" + o["order_id"])
        self.assertEqual((code, st["status"]), (200, "pending"))
        self.assertNotIn("access_code", st)   # code is never shown before payment
        import time
        row = self.e.store.get_order(o["order_id"])
        self.e.rpc.add(fake_sig(1), usdc_tx(row["amount_atomic"], reference=row["reference"], block_time=int(time.time())), [row["reference"], RECIP_ATA])
        self.e.store.touch(o["order_id"], 0)
        self.e.v.cfg.data_dir = __import__("pathlib").Path(__import__("tempfile").mkdtemp())
        self.e.v.on_paid = lambda order: None
        code, st = self.req("GET", "/api/orders/" + o["order_id"])
        self.assertEqual(st["status"], "paid")
        self.assertNotIn("access_code", st)  # order ID is a public memo; access code is email-only
        self.assertTrue(st["access_expires_at"])

    def test_bad_requests(self):
        self.assertEqual(self.req("POST", "/api/orders", {"tier": "x", "currency": "USDC"})[0], 400)
        self.assertEqual(self.req("POST", "/api/orders", raw=b"not json")[0], 400)
        self.assertEqual(self.req("POST", "/api/orders", raw=b"[1]")[0], 400)
        self.assertEqual(self.req("GET", "/api/orders/SWP-AAAAAAAA")[0], 404)
        self.assertEqual(self.req("GET", "/nope")[0], 404)
        self.assertEqual(self.req("GET", "/api/orders/../../etc/passwd")[0], 404)

    def test_rate_limit(self):
        codes = [self.req("POST", "/api/orders", {"tier": "alerts_30d", "currency": "USDC", "contact": "buyer@example.com"})[0] for _ in range(5)]
        self.assertEqual(codes, [201, 201, 201, 429, 429])

    def test_orders_api_rejects_webhook_field(self):
        code, body = self.req("POST", "/api/orders", {
            "tier": "alerts_30d", "currency": "USDC", "contact": "buyer@example.com",
            "webhook": "https://example.com/hook",
        })
        self.assertEqual(code, 400)
        self.assertIn("email-only", (body.get("error") or "").lower())
        code, body = self.req("POST", "/api/orders", {
            "tier": "alerts_30d", "currency": "USDC", "contact": "buyer@example.com",
            "webhook_url": "https://example.com/hook",
        })
        self.assertEqual(code, 400)
        self.assertEqual(self.e.store.pending(), [])

    def test_placeholder_blocks_orders(self):
        self.e.cfg.placeholder, self.e.cfg.allow_placeholder = True, False
        self.assertEqual(self.req("POST", "/api/orders", {"tier": "alerts_30d", "currency": "USDC", "contact": "buyer@example.com"})[0], 503)


if __name__ == "__main__":
    unittest.main()
