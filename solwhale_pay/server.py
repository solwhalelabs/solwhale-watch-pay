"""Tiny HTTP API (stdlib). Endpoints:
  GET  /api/config            public tiers/prices/recipient (no secrets exist in config)
  POST /api/orders            {tier, currency, contact?, subject?} -> payment request
  GET  /api/orders/<id>       status (throttled on-chain re-check); no access code (order ID is public on-chain)
  GET  /healthz
The server never signs, never holds keys, and only issues read-only RPC calls."""
import json
import re
from pathlib import Path
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .orders import OrderError, create_order, payment_request

ORDER_PATH = re.compile(r"^/api/orders/(SWP-[A-Z0-9]{6,16})$")
MAX_BODY = 4096


class RateLimiter:
    def __init__(self, limit, window, clock=time.time):
        self.limit, self.window, self.clock = limit, window, clock
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key):
        now = self.clock()
        with self.lock:
            q = self.hits[key]
            while q and q[0] < now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


def status_view(cfg, o):
    view = {"order_id": o["id"], "status": o["status"], "tier": o["tier_id"], "currency": o["currency"],
            "created_at": o["created_at"], "expires_at": o["expires_at"]}
    if o["status"] == "paid":
        tier = cfg.tiers[o["tier_id"]]
        days = tier.get("access_days")
        # The order ID is the on-chain memo, so it is not a secret. Never return the
        # access code (or any report URL) from this unauthenticated endpoint.
        view.update({
            "signature": o["signature"], "paid_at": o["paid_at"],
            "access_expires_at": (o["paid_at"] + days * 86400) if days else None,
            "delivery_instructions": cfg.raw.get("delivery", {}).get("instructions"),
        })
    elif o["status"] == "needs_review":
        view["message"] = "A payment was found but needs manual review. Contact support with your order ID."
    elif o["status"] == "pending" and o.get("note"):
        view["message"] = "A matching transfer was seen but is not accepted yet (for example: amount too low). Check the amount."
    return view


SITE_DIR = Path(__file__).resolve().parent.parent / "site"
CTYPES = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "application/javascript",
          ".json": "application/json"}


def make_handler(cfg, store, verifier, order_limiter=None, max_pending=500, serve_site=False):
    order_limiter = order_limiter or RateLimiter(10, 3600)
    origin = cfg.raw.get("site", {}).get("allowed_origin", "")
    if origin.startswith("PLACEHOLDER"):
        origin = ""

    class H(BaseHTTPRequestHandler):
        server_version = "swp/0.1"

        def log_message(self, fmt, *a):  # no IPs / bodies in logs
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.send_header("cache-control", "no-store")
            if origin:
                self.send_header("access-control-allow-origin", origin)
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            if origin:
                self.send_header("access-control-allow-origin", origin)
                self.send_header("access-control-allow-methods", "GET, POST, OPTIONS")
                self.send_header("access-control-allow-headers", "content-type")
            self.end_headers()

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/healthz":
                return self._send(200, {"ok": True})
            if path == "/api/config":
                return self._send(200, {**cfg.public(), "orders_open": cfg.orders_allowed()})
            m = ORDER_PATH.match(path)
            if m:
                o = verifier.refresh(m.group(1))
                if not o:
                    return self._send(404, {"error": "unknown order"})
                return self._send(200, status_view(cfg, o))
            if serve_site and self._static(path):
                return
            self._send(404, {"error": "not found"})

        def _static(self, path):
            name = "index.html" if path in ("/", "") else path.lstrip("/")
            f = (SITE_DIR / name).resolve()
            if SITE_DIR not in f.parents or not f.is_file() or f.suffix not in CTYPES:
                return False
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("content-type", CTYPES[f.suffix])
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return True

        def do_POST(self):
            if self.path.split("?")[0] != "/api/orders":
                return self._send(404, {"error": "not found"})
            if not cfg.orders_allowed():
                return self._send(503, {"error": "ordering is not open yet"})
            ip = self.client_address[0]
            if not order_limiter.allow(ip):
                return self._send(429, {"error": "too many orders; try again later"})
            if store.count_pending() >= max_pending:
                return self._send(503, {"error": "busy; try again later"})
            try:
                n = int(self.headers.get("content-length") or 0)
                if n <= 0 or n > MAX_BODY:
                    raise ValueError
                data = json.loads(self.rfile.read(n))
                if not isinstance(data, dict):
                    raise ValueError
            except (ValueError, json.JSONDecodeError):
                return self._send(400, {"error": "invalid JSON body"})
            if "webhook" in data or "webhook_url" in data:
                return self._send(400, {"error": "webhooks are not available at launch; alerts are email-only"})
            try:
                o = create_order(cfg, store, str(data.get("tier", "")), str(data.get("currency", "")),
                                 contact=(data.get("contact") or None), subject=(data.get("subject") or None))
            except OrderError as e:
                return self._send(400, {"error": str(e)})
            self._send(201, payment_request(cfg, o))

    return H


def serve(cfg, store, verifier, host="127.0.0.1", port=8787, serve_site=False):
    httpd = ThreadingHTTPServer((host, port), make_handler(cfg, store, verifier, serve_site=serve_site))
    return httpd
