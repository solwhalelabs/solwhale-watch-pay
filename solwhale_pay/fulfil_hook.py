"""Wire a verified payment to solwhale_pro.fulfil.fulfil_order / activate. Never signs or sends funds."""
import json
import os
import sys
import tempfile
from pathlib import Path


def write_paid_order(state_dir, rec):
    """Atomic update of state/paid_orders.json as specified in HANDOFF.md."""
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)
    path = state / "paid_orders.json"
    data = {}
    if path.is_file():
        with open(path) as f:
            data = json.load(f) or {}
    data[rec["order_id"]] = {
        "product": rec["tier"],
        "status": "paid",
        "tx": rec.get("signature"),
        "amount": rec.get("paid_atomic"),
        "asset": rec.get("currency"),
        "email": rec.get("contact"),
        "target": rec.get("subject"),
        "credit": rec.get("credit"),
    }
    fd, tmp = tempfile.mkstemp(dir=str(state), prefix=".paid_orders.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def fulfil_record(cfg, rec, log=print):
    """Call solwhale_pro.fulfil.fulfil_order. Failures are logged; the payment stays paid."""
    if cfg.tiers.get(rec.get("tier"), {}).get("service") == "contract_check":
        log(f"fulfil {rec['order_id']}: Contract Check is reviewed by hand (cc-list shows it as paid)")
        return {"status": "manual", "service": "contract_check"}
    root = os.environ.get("SWP_PRO_ROOT") or (str(cfg.pro_root) if cfg.pro_root else "")
    if not root:
        log(f"fulfil skipped for {rec['order_id']}: SWP_PRO_ROOT not set")
        return {"status": "skipped", "error": "SWP_PRO_ROOT not set"}
    if root not in sys.path:
        sys.path.insert(0, root)
    state_dir = os.environ.get("SWP_PRO_STATE") or str(Path(root) / "state")
    out_root = os.environ.get("SWP_PRO_OUT") or str(Path(root) / "orders")
    try:
        write_paid_order(state_dir, rec)
        from solwhale_pro.fulfil import fulfil_order  # type: ignore
        payload = {
            "order_id": rec["order_id"],
            "product": rec["tier"],
            "target": rec.get("subject"),
            "email": rec.get("contact"),
            "webhook_url": rec.get("webhook"),
        }
        result = fulfil_order(payload, out_root=out_root, state_dir=state_dir)
        log(f"fulfil {rec['order_id']}: {result.get('status')}")
        return result
    except Exception as e:
        log(f"fulfil error for {rec['order_id']}: {type(e).__name__}: {e}")
        return {"status": "error", "error": f"{type(e).__name__}"}
