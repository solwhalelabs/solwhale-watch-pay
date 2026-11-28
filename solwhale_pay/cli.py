"""CLI: python3 -m solwhale_pay <command>. Read-only on chain; there is no command that signs or sends funds."""
import argparse
import json
import sys
import threading
import time

from . import config as config_mod
from .credit import credit_for, credit_note, merge_credit
from .orders import OrderError, create_order, payment_request
from .rpc import RpcClient
from .server import serve, status_view
from .store import Store
from .verify import Verifier


def _setup(args):
    cfg = config_mod.load(args.config)
    store = Store(cfg.data_dir / "orders.db")
    verifier = Verifier(cfg, store, RpcClient(cfg.rpc_url), log=lambda m: print(m, file=sys.stderr, flush=True))
    return cfg, store, verifier


def poll_loop(verifier, interval, stop=None):
    while not (stop and stop.is_set()):
        try:
            verifier.run_once()
        except Exception as e:
            print(f"poll error: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        time.sleep(interval)


def _flags(cfg, o, now=None):
    now = int(now or time.time())
    flags = []
    if o["status"] == "needs_review":
        flags.append("NEEDS_REVIEW")
    if o["status"] == "paid" and not o.get("delivered_at") and o.get("paid_at") and now - o["paid_at"] >= cfg.delivery_sla_seconds:
        flags.append("OVERDUE")
    if o.get("overpayment_atomic"):
        flags.append("OVERPAY")
    if o.get("credit_json"):
        flags.append("CREDIT")
    return flags


def _print_order(cfg, o, now=None):
    flags = ",".join(_flags(cfg, o, now)) or "-"
    credit = o.get("credit_json") or "-"
    print(o["id"], o["status"], flags, o["tier_id"], o["currency"],
          o.get("paid_atomic") or o["amount_atomic"], o.get("contact") or "-",
          o.get("payer") or "-", o.get("signature") or "-", credit)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="solwhale_pay", description=__doc__)
    ap.add_argument("--config", help="path to product.json (default: config/product.json or $SWP_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new-order", help="create an order (operator CLI; email checkout; no public API)")
    n.add_argument("--tier", required=True)
    n.add_argument("--currency", required=True, choices=["USDC", "SOL"])
    n.add_argument("--contact", "--email", dest="contact", help="buyer delivery email")
    n.add_argument("--subject", "--target", dest="subject", help="wallet address or token mint the report is about")
    c = sub.add_parser("check", help="one verification pass over all pending orders (or one order)")
    c.add_argument("order_id", nargs="?")
    s = sub.add_parser("status", help="show one order")
    s.add_argument("order_id")
    sh = sub.add_parser("show", help="status plus the Solana Pay request fields")
    sh.add_argument("order_id")
    ls = sub.add_parser("list", help="list orders (flags: OVERDUE, OVERPAY, CREDIT, NEEDS_REVIEW)")
    ls.add_argument("--status", help="pending|paid|needs_review|expired")
    ls.add_argument("--overdue", action="store_true", help="only paid orders past the 24h delivery SLA")
    p = sub.add_parser("poll", help="verification loop or a single cron-friendly pass")
    p.add_argument("--interval", type=int, default=20)
    p.add_argument("--once", action="store_true", help="run one pass and exit (for cron)")
    md = sub.add_parser("mark-delivered", help="record that the operator emailed the report or access")
    md.add_argument("order_id")
    md.add_argument("--note")
    ac = sub.add_parser("add-credit", help="add a manual credit (e.g. 24h SLA); never sends funds")
    ac.add_argument("order_id")
    ac.add_argument("--credits", type=int, default=0)
    ac.add_argument("--days", type=int, default=0)
    ac.add_argument("--note")
    att = sub.add_parser("attach-sig", help="operator: attach a pasted tx signature (needs_review if no reference/memo; never amount-matches)")
    att.add_argument("order_id")
    att.add_argument("signature")
    sv = sub.add_parser("serve", help="HTTP API (not used at launch; public_api stays false)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8787)
    sv.add_argument("--interval", type=int, default=30)
    sv.add_argument("--site", action="store_true", help="also serve site/ (same-origin; for local testing)")
    sub.add_parser("build-site", help="write site/config.json (public fields only) from the config")
    args = ap.parse_args(argv)

    cfg = config_mod.load(args.config)
    if args.cmd == "build-site":
        from pathlib import Path
        out = Path(config_mod.ROOT) / "site" / "config.json"
        out.write_text(json.dumps(cfg.public(), indent=2) + "\n")
        print(f"wrote {out}")
        return 0
    cfg, store, verifier = _setup(args)
    if args.cmd == "new-order":
        if cfg.placeholder:
            print("note: public checkout is still closed (placeholder=true); this CLI order is for the email flow",
                  file=sys.stderr)
        try:
            o = create_order(cfg, store, args.tier, args.currency, args.contact, args.subject)
        except OrderError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(json.dumps(payment_request(cfg, o), indent=2))
    elif args.cmd == "check":
        if args.order_id:
            o = verifier.refresh(args.order_id, min_interval=0, scan_interval=0)
            print(json.dumps(status_view(cfg, o) if o else {"error": "unknown order"}, indent=2))
        else:
            print(f"newly paid: {verifier.run_once()}")
    elif args.cmd in ("status", "show"):
        o = store.get_order(args.order_id)
        if not o:
            print(json.dumps({"error": "unknown order"}))
            return 1
        view = status_view(cfg, o)
        view["flags"] = _flags(cfg, o)
        if o.get("credit_json"):
            view["credit"] = json.loads(o["credit_json"]) if isinstance(o["credit_json"], str) else o["credit_json"]
        if o.get("overpayment_atomic"):
            view["overpayment_atomic"] = o["overpayment_atomic"]
        if args.cmd == "show" and o["status"] == "pending":
            view["payment"] = payment_request(cfg, o)
        print(json.dumps(view, indent=2))
    elif args.cmd == "list":
        rows = store.overdue(time.time(), cfg.delivery_sla_seconds) if args.overdue else store.list_orders(status=args.status)
        if args.overdue:
            # include needs_review as well? overdue is paid+undelivered. Also print needs_review separately if wanted.
            pass
        for o in rows:
            _print_order(cfg, o)
    elif args.cmd == "poll":
        if args.once:
            print(f"newly paid: {verifier.run_once()}")
        else:
            poll_loop(verifier, args.interval)
    elif args.cmd == "mark-delivered":
        o = store.mark_delivered(args.order_id, note=args.note)
        print(json.dumps({"order_id": args.order_id, "delivered_at": o and o.get("delivered_at")}, indent=2))
        return 0 if o and o.get("delivered_at") else 1
    elif args.cmd == "add-credit":
        added = {"extra_credits": args.credits, "extra_access_days": args.days, "overpayment_atomic": 0}
        o = store.add_credit(args.order_id, added, note=args.note or "manual SLA/operator credit")
        print(json.dumps({"order_id": args.order_id, "credit": o and o.get("credit_json")}, indent=2))
        return 0 if o else 1
    elif args.cmd == "attach-sig":
        # Operator-assisted: buyer pasted a tx signature. If it has this order's reference or memo,
        # the usual amount rules apply. If it has neither, it is recorded as needs_review and never
        # auto-unlocked.
        res = verifier.attach_signature(args.order_id, args.signature)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    elif args.cmd == "serve":
        print("warning: serve is not the launch mode; public_api is false; orders are created with the CLI", file=sys.stderr)
        httpd = serve(cfg, store, verifier, args.host, args.port, serve_site=args.site)
        threading.Thread(target=poll_loop, args=(verifier, args.interval), daemon=True).start()
        print(f"listening on http://{args.host}:{args.port} (orders_open={cfg.orders_allowed()})", file=sys.stderr)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
