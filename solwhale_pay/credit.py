"""Overpayment credits. There are no cash refunds; extras become credit units, reports, or alert days."""
import json


def credit_for(cfg, order, paid_atomic):
    """Map an overpayment onto solwhale-pro credit units (and/or extra alert days).

    - Whole extra list prices of the same product become extra units of that product
      (reports/credits or 30-day alert periods).
    - Residual USDC (or residual SOL valued at the order's stored SOL quote) is converted
      into credit units using the 5-credit pack implied unit (12 USDC / 5).
    """
    price = int(order["amount_atomic"])
    paid = int(paid_atomic)
    over = max(0, paid - price)
    tier = cfg.tiers[order["tier_id"]]
    if tier.get("service") == "contract_check":
        # Contract Check terms: the excess is refunded on request, otherwise credited toward a later
        # review. No Watch credits or alert days.
        return {
            "overpayment_atomic": over, "extra_units": 0, "extra_credits": 0, "extra_access_days": 0,
            "residual_atomic": over, "residual_usdc_atomic": _residual_usdc_atomic(cfg, order, over),
            "residual_credits": 0, "leftover_usdc_atomic": 0, "notice": over > 0,
            "policy": "contract_check_refund_on_request_or_review_credit",
        }
    extra_units = (paid // price - 1) if paid >= price and price else 0
    residual = (paid % price) if paid >= price and price else 0
    tier = cfg.tiers[order["tier_id"]]
    credits_per = int(tier.get("credits") or 0)
    days = tier.get("access_days")
    extra_credits = extra_units * credits_per
    extra_access_days = (int(days) * extra_units) if days else 0
    residual_usdc = _residual_usdc_atomic(cfg, order, residual)
    unit = cfg.credit_unit_usdc_atomic()
    residual_credits = (residual_usdc // unit) if unit and residual_usdc else 0
    leftover_usdc = residual_usdc - residual_credits * unit if unit else residual_usdc
    extra_credits += residual_credits
    notice = over >= cfg.overpay_notice_atomic(order["currency"]) if over else False
    return {
        "overpayment_atomic": over,
        "extra_units": extra_units,
        "extra_credits": extra_credits,
        "extra_access_days": extra_access_days,
        "residual_atomic": residual,
        "residual_usdc_atomic": residual_usdc,
        "residual_credits": residual_credits,
        "leftover_usdc_atomic": leftover_usdc,
        "notice": bool(notice),
    }


def _residual_usdc_atomic(cfg, order, residual_atomic):
    if residual_atomic <= 0:
        return 0
    if order["currency"] == "USDC":
        return residual_atomic
    usd = order.get("sol_quote_usd")
    if not usd:
        return 0
    # residual lamports -> USDC atomic via the stored quote (no new oracle read)
    return int(residual_atomic * float(usd) * (10 ** cfg.usdc_decimals) / (10 ** 9))


def credit_note(credit):
    if not credit or credit.get("overpayment_atomic", 0) <= 0:
        return None
    bits = []
    if credit.get("policy") == "contract_check_refund_on_request_or_review_credit":
        return (f"Contract Check overpayment {credit['overpayment_atomic']} atomic "
                f"(~{credit['residual_usdc_atomic']} USDC atomic): refund on request, otherwise credit toward a later review")
    if credit.get("extra_credits"):
        bits.append(f"+{credit['extra_credits']} credit(s)")
    if credit.get("extra_access_days"):
        bits.append(f"+{credit['extra_access_days']} alert-day(s)")
    if credit.get("extra_units") and not credit.get("extra_credits") and not credit.get("extra_access_days"):
        bits.append(f"+{credit['extra_units']} extra unit(s) of the same product")
    if credit.get("leftover_usdc_atomic"):
        bits.append(f"leftover {credit['leftover_usdc_atomic']} USDC atomic (not a whole credit)")
    if credit.get("notice"):
        bits.append("NOTICE: overpayment exceeds the operator notice threshold")
    return "; ".join(bits) or "overpayment recorded"


def merge_credit(existing, added):
    cur = json.loads(existing) if isinstance(existing, str) and existing else (existing or {})
    for k in ("extra_credits", "extra_access_days", "extra_units", "overpayment_atomic",
              "residual_atomic", "residual_usdc_atomic", "residual_credits", "leftover_usdc_atomic"):
        cur[k] = int(cur.get(k) or 0) + int(added.get(k) or 0)
    cur["notice"] = bool(cur.get("notice") or added.get("notice"))
    return cur
