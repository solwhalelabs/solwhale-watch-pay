"""Delivery hook: runs after an order is verified paid. The payment stays recorded even if delivery fails."""
import importlib
import json
import os
import shlex
import subprocess
import time


def build_record(cfg, order):
    tier = cfg.tiers[order["tier_id"]]
    days = tier.get("access_days")
    return {
        "order_id": order["id"], "tier": order["tier_id"], "tier_name": tier["name"],
        "currency": order["currency"], "paid_atomic": order["paid_atomic"],
        "signature": order["signature"], "paid_at": order["paid_at"],
        "access_code": order["access_code"], "contact": order.get("contact"), "subject": order.get("subject"),
        "webhook": order.get("webhook_url"), "overpayment_atomic": order.get("overpayment_atomic"),
        "credit": order.get("credit_json"), "payer": order.get("payer"),
        "access_expires_at": (order["paid_at"] + days * 86400) if days else None,
    }


def deliver(cfg, order, log=print):
    """1) write access record + append deliveries.jsonl; 2) optional hook command; 3) optional python callable.
    Hook command: SWP_DELIVERY_HOOK_CMD (argv split with shlex, no shell), JSON record on stdin.
    Python hook: SWP_DELIVERY_PY='package.module:function' called with the record dict."""
    rec = build_record(cfg, order)
    d = cfg.data_dir / "access"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{order['id']}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f, indent=2)
    log_path = cfg.data_dir / "deliveries.jsonl"
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps({**rec, "delivered_at": int(time.time())}) + "\n")
    try:
        os.chmod(log_path, 0o600)
    except OSError:
        pass
    status = {"record": str(path), "hook": None, "fulfil": None}
    try:
        from .fulfil_hook import fulfil_record
        status["fulfil"] = fulfil_record(cfg, rec, log=log)
    except Exception as e:
        status["fulfil"] = {"status": "error", "error": type(e).__name__}
    cmd = os.environ.get("SWP_DELIVERY_HOOK_CMD")
    if cmd:
        try:
            r = subprocess.run(shlex.split(cmd), input=json.dumps(rec), text=True, timeout=30,
                               capture_output=True)
            status["hook"] = "ok" if r.returncode == 0 else f"exit {r.returncode}"
        except Exception as e:  # never let a hook failure lose a verified payment
            status["hook"] = f"error {type(e).__name__}"
    py = os.environ.get("SWP_DELIVERY_PY")
    if py:
        try:
            mod, fn = py.split(":")
            getattr(importlib.import_module(mod), fn)(rec)
            status["py_hook"] = "ok"
        except Exception as e:
            status["py_hook"] = f"error {type(e).__name__}"
    log(f"delivered {order['id']}: {status}")
    return status
