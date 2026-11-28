"""SQLite order store. Lives under data/ (gitignored), never in the repo."""
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, tier_id TEXT NOT NULL, currency TEXT NOT NULL,
  amount_atomic INTEGER NOT NULL, unique_atomic INTEGER, reference TEXT NOT NULL UNIQUE,
  contact TEXT, subject TEXT, webhook_url TEXT, status TEXT NOT NULL,
  created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
  paid_at INTEGER, signature TEXT, paid_atomic INTEGER, match_method TEXT,
  access_code TEXT, last_checked INTEGER DEFAULT 0, note TEXT,
  overpayment_atomic INTEGER, credit_json TEXT, delivered_at INTEGER, payer TEXT,
  sol_quote_usd TEXT, sol_quote_expires_at INTEGER, sol_quote_source TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS orders_unique_pending
  ON orders(currency, unique_atomic) WHERE status='pending' AND unique_atomic IS NOT NULL;
CREATE TABLE IF NOT EXISTS payments(
  signature TEXT PRIMARY KEY, order_id TEXT NOT NULL, amount_atomic INTEGER, mint TEXT,
  payer TEXT, block_time INTEGER, recorded_at INTEGER NOT NULL, outcome TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""
NEW_COLS = {
    "webhook_url": "TEXT", "overpayment_atomic": "INTEGER", "credit_json": "TEXT",
    "delivered_at": "INTEGER", "payer": "TEXT", "sol_quote_usd": "TEXT",
    "sol_quote_expires_at": "INTEGER", "sol_quote_source": "TEXT",
    # "web" for orders imported from the online checkout's signed intake email; NULL for CLI orders.
    "source": "TEXT",
}


class Store:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()
        if self.path != ":memory:":
            os.chmod(self.path, 0o600)

    def _migrate(self):
        cols = {r["name"] for r in self.q("PRAGMA table_info(orders)")}
        for col, typ in NEW_COLS.items():
            if col not in cols:
                self.db.execute(f"ALTER TABLE orders ADD COLUMN {col} {typ}")

    def q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def get_order(self, order_id):
        r = self.q("SELECT * FROM orders WHERE id=?", (order_id,))
        return dict(r[0]) if r else None

    def pending(self):
        return [dict(r) for r in self.q("SELECT * FROM orders WHERE status='pending' ORDER BY created_at")]

    def list_orders(self, limit=200, status=None):
        if status:
            return [dict(r) for r in self.q(
                "SELECT * FROM orders WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit))]
        return [dict(r) for r in self.q("SELECT * FROM orders ORDER BY created_at DESC LIMIT ?", (limit,))]

    def overdue(self, now, sla_seconds):
        cutoff = int(now) - int(sla_seconds)
        return [dict(r) for r in self.q(
            "SELECT * FROM orders WHERE status='paid' AND delivered_at IS NULL AND paid_at IS NOT NULL AND paid_at <= ?",
            (cutoff,))]

    def signature_used(self, sig):
        return bool(self.q("SELECT 1 FROM payments WHERE signature=?", (sig,)))

    def kv_get(self, k):
        r = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return r[0]["v"] if r else None

    def kv_set(self, k, v):
        with self.lock:
            self.db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def insert_order(self, o):
        row = {
            "webhook_url": None, "sol_quote_usd": None, "sol_quote_expires_at": None,
            "sol_quote_source": None, "source": None, "payer": None, **o,
        }
        if row.get("sol_quote_usd") is not None:
            row["sol_quote_usd"] = str(row["sol_quote_usd"])
        with self.lock:
            self.db.execute(
                "INSERT INTO orders(id,tier_id,currency,amount_atomic,unique_atomic,reference,contact,subject,"
                "webhook_url,status,created_at,expires_at,access_code,sol_quote_usd,sol_quote_expires_at,sol_quote_source,source,payer)"
                " VALUES(:id,:tier_id,:currency,:amount_atomic,:unique_atomic,:reference,:contact,:subject,"
                ":webhook_url,'pending',:created_at,:expires_at,:access_code,:sol_quote_usd,:sol_quote_expires_at,:sol_quote_source,:source,:payer)",
                row)

    def replace_payment(self, o):
        """New payment details for a still-pending order (SOL re-quote / Custom acceptance)."""
        with self.lock:
            cur = self.db.execute(
                "UPDATE orders SET currency=?, amount_atomic=?, reference=?, created_at=?, expires_at=?, "
                "sol_quote_usd=?, sol_quote_expires_at=?, sol_quote_source=? WHERE id=? AND status='pending'",
                (o["currency"], o["amount_atomic"], o["reference"], o["created_at"], o["expires_at"],
                 None if o.get("sol_quote_usd") is None else str(o["sol_quote_usd"]),
                 o.get("sol_quote_expires_at"), o.get("sol_quote_source"), o["id"]))
            return cur.rowcount == 1

    def count_pending(self):
        return self.q("SELECT COUNT(*) c FROM orders WHERE status='pending'")[0]["c"]

    def touch(self, order_id, now=None):
        with self.lock:
            self.db.execute("UPDATE orders SET last_checked=? WHERE id=?", (int(time.time() if now is None else now), order_id))

    def settle(self, order_id, sig, paid_atomic, mint, payer, block_time, method, now,
               outcome="paid", note=None, overpayment_atomic=0, credit_json=None):
        """Atomically record a payment signature and update the order. Returns True if this call recorded the signature."""
        credit_s = json.dumps(credit_json) if isinstance(credit_json, dict) else credit_json
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                try:
                    self.db.execute(
                        "INSERT INTO payments(signature,order_id,amount_atomic,mint,payer,block_time,recorded_at,outcome)"
                        " VALUES(?,?,?,?,?,?,?,?)", (sig, order_id, paid_atomic, mint, payer, block_time, now, outcome))
                except sqlite3.IntegrityError:
                    self.db.execute("ROLLBACK")
                    return False
                if outcome == "paid":
                    cur = self.db.execute(
                        "UPDATE orders SET status='paid', paid_at=?, signature=?, paid_atomic=?, match_method=?, "
                        "payer=?, overpayment_atomic=?, credit_json=?, note=? "
                        "WHERE id=? AND status='pending'",
                        (now, sig, paid_atomic, method, payer, overpayment_atomic, credit_s, note, order_id))
                    if cur.rowcount != 1:
                        self.db.execute("ROLLBACK")
                        return False
                else:
                    self.db.execute(
                        "UPDATE orders SET status='needs_review', signature=?, paid_atomic=?, match_method=?, "
                        "payer=?, overpayment_atomic=?, credit_json=?, note=? "
                        "WHERE id=? AND status='pending'",
                        (sig, paid_atomic, method, payer, overpayment_atomic, credit_s, note, order_id))
                self.db.execute("COMMIT")
                return True
            except Exception:
                try:
                    self.db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def mark_delivered(self, order_id, now=None, note=None):
        with self.lock:
            if note:
                self.db.execute("UPDATE orders SET delivered_at=?, note=? WHERE id=? AND status='paid'",
                                (int(now or time.time()), note, order_id))
            else:
                self.db.execute("UPDATE orders SET delivered_at=? WHERE id=? AND status='paid'",
                                (int(now or time.time()), order_id))
            return self.get_order(order_id)

    def add_credit(self, order_id, credit, note=None):
        with self.lock:
            row = self.get_order(order_id)
            if not row:
                return None
            from .credit import merge_credit, credit_note
            merged = merge_credit(row.get("credit_json"), credit)
            text = " | ".join(x for x in (row.get("note"), note, credit_note(merged)) if x)
            self.db.execute("UPDATE orders SET credit_json=?, note=? WHERE id=?",
                            (json.dumps(merged), text, order_id))
            return self.get_order(order_id)

    def expire_old(self, now, grace):
        with self.lock:
            cur = self.db.execute(
                "UPDATE orders SET status='expired' WHERE status='pending' AND expires_at + ? < ?",
                (grace, now))
            return cur.rowcount
