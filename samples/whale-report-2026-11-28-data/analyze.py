"""Regenerates EVERY figure in the report from raw/*.json. Writes results.json. Deterministic: no network access."""
import bisect, json, os, time
from common import *

TH = CFG["threshold_usd"]
USDC, USDT = CFG["usdc"], CFG["usdt"]
SYM = {"So11111111111111111111111111111111111111112": "SOL", USDC: "USDC", USDT: "USDT"}
SYM.update({v: k for k, v in CFG["majors"].items()})
STABLE = {USDC, USDT}


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


_p = load("sol_usd_coingecko.json")["prices"]
_pt = [int(x[0] / 1000) for x in _p]
_pv = [x[1] for x in _p]


def sol_price(ts):
    """CoinGecko hourly point at or before ts."""
    i = bisect.bisect_right(_pt, ts) - 1
    return _pv[max(i, 0)], _pt[max(i, 0)]


def tsec(s):
    return iso_to_ts(s)


# ---------- A: swaps ----------
def section_a():
    sel = load("pools_selected.json")["pools"]
    raw = load("swaps_raw.json")["pools"]
    events, pools = [], []
    for addr, meta in sel.items():
        rows = raw[addr]["rows"]
        inwin = []
        for r in rows:
            a = r["attributes"]
            t = tsec(a["block_timestamp"])
            usd = float(a["volume_in_usd"])
            if WSTART <= t < WEND and usd >= TH:
                inwin.append({
                    "pool": addr, "pool_name": meta["name"], "dex": meta["dex"], "time": a["block_timestamp"], "tx": a["tx_hash"],
                    "signer": a["tx_from_address"], "kind": a["kind"],
                    "from_sym": SYM.get(a["from_token_address"], a["from_token_address"][:4] + ".."),
                    "to_sym": SYM.get(a["to_token_address"], a["to_token_address"][:4] + ".."),
                    "from_amt": float(a["from_token_amount"]), "to_amt": float(a["to_token_amount"]),
                    "from_mint": a["from_token_address"], "to_mint": a["to_token_address"],
                    "usd": usd, "anomalous": bool(a.get("is_anomalous"))})
        oldest = min((tsec(r["attributes"]["block_timestamp"]) for r in rows), default=None)
        pools.append({"pool": addr, "name": meta["name"], "dex": meta["dex"], "reserve_usd": float(meta["reserve_in_usd"]),
                      "selected_for": meta["selected_for"], "rows_returned": len(rows), "events": len(inwin),
                      "usd_total": sum(e["usd"] for e in inwin), "truncated": len(rows) >= 300,
                      "oldest_row": iso(oldest) if oldest else None})
        events += inwin
    events.sort(key=lambda e: -e["usd"])
    # SOL <-> stable net, over SOL/USDC and SOL/USDT pools
    sol_to_st = sum(e["usd"] for e in events if e["from_sym"] == "SOL" and e["to_sym"] in ("USDC", "USDT"))
    st_to_sol = sum(e["usd"] for e in events if e["to_sym"] == "SOL" and e["from_sym"] in ("USDC", "USDT"))
    n_sol_to_st = sum(1 for e in events if e["from_sym"] == "SOL" and e["to_sym"] in ("USDC", "USDT"))
    n_st_to_sol = sum(1 for e in events if e["to_sym"] == "SOL" and e["from_sym"] in ("USDC", "USDT"))
    return {"events": events, "pools": pools, "n_events": len(events), "usd_total": sum(e["usd"] for e in events),
            "sol_to_stable_usd": sol_to_st, "stable_to_sol_usd": st_to_sol, "n_sol_to_stable": n_sol_to_st, "n_stable_to_sol": n_st_to_sol,
            "n_distinct_tx": len({e["tx"] for e in events}), "any_truncated": any(p["truncated"] for p in pools), "n_anomalous": sum(1 for e in events if e["anomalous"])}


# ---------- B: exchange net flows ----------
def section_b():
    d = load("exchange_netflow.json")
    price_end, price_end_ts = sol_price(WEND)
    out, tot_sol, tot_usdc = [], 0.0, 0.0
    for w in d["wallets"]:
        title = w.get("solscan_title") or ""
        label = title.split(" | ")[0] if title else None
        s = w["sol"]
        sol_net = (s["net_raw"] / 1e9) if "net_raw" in s else (0.0 if s["tx_count"] == 0 else None)
        usdc_net, usdc_tx, ok = 0.0, 0, True
        for u in w["usdc"]:
            usdc_tx += u["tx_count"]
            if "net_raw" in u:
                usdc_net += u["net_raw"] / 1e6
            elif u["tx_count"] != 0:
                ok = False
        cont = [x.get("continuity_ok") for x in [s] + w["usdc"] if "continuity_ok" in x]
        row = {"address": w["owner"], "label": label, "solscan_title": title, "owner_program": w["owner_program"],
               "sol_tx": s["tx_count"], "sol_failed": s["failed_tx"], "sol_net": sol_net, "sol_start": (s["start_raw"] / 1e9) if "start_raw" in s else None,
               "sol_end": (s["end_raw"] / 1e9) if "end_raw" in s else None,
               "usdc_accounts": len(w["usdc"]), "usdc_tx": usdc_tx, "usdc_net": usdc_net if ok else None,
               "complete": (sol_net is not None) and ok and not s["truncated"], "continuity_ok": (all(cont) if cont else None)}
        row["net_usd"] = (sol_net * price_end + usdc_net) if row["complete"] else None
        if row["complete"]:
            tot_sol += sol_net; tot_usdc += usdc_net
        out.append(row)
    return {"wallets": out, "price_end": price_end, "price_end_ts": iso(price_end_ts), "total_sol_net": tot_sol, "total_usdc_net": tot_usdc,
            "total_net_usd": tot_sol * price_end + tot_usdc, "n_complete": sum(1 for r in out if r["complete"]),
            "total_sol_net_usd": tot_sol * price_end}


# ---------- C: block sample ----------
def parse_block(slot, b):
    ev = []
    for tx in b["transactions"]:
        meta = tx["meta"]
        if meta is None or meta.get("err") is not None:
            continue
        msg = tx["transaction"]["message"]
        keys = [k["pubkey"] if isinstance(k, dict) else k for k in msg["accountKeys"]]
        la = meta.get("loadedAddresses") or {}
        keys += la.get("writable", []) + la.get("readonly", [])
        a2m, a2o = {}, {}
        for lst in (meta.get("preTokenBalances") or [], meta.get("postTokenBalances") or []):
            for tb in lst:
                addr = keys[tb["accountIndex"]]
                a2m[addr] = tb["mint"]; a2o[addr] = tb.get("owner")
        sig = tx["transaction"]["signatures"][0]
        insts = list(msg["instructions"])
        for ii in meta.get("innerInstructions") or []:
            insts += ii["instructions"]
        for ins in insts:
            p = ins.get("parsed")
            if not isinstance(p, dict):
                continue
            prog, typ, info = ins.get("program"), p.get("type"), p.get("info", {})
            if prog == "system" and typ == "transfer":
                sol = int(info["lamports"]) / 1e9
                price, _ = sol_price(b["blockTime"])
                usd = sol * price
                if usd >= TH:
                    ev.append({"slot": slot, "time": iso(b["blockTime"]), "sig": sig, "asset": "SOL", "amount": sol, "usd": usd, "from": info["source"], "to": info["destination"], "price": price})
            elif prog in ("spl-token", "spl-token-2022") and typ in ("transfer", "transferChecked"):
                src, dst = info["source"], info["destination"]
                mint = info.get("mint") or a2m.get(src) or a2m.get(dst)
                if mint not in STABLE:
                    continue
                amt = int(info["tokenAmount"]["amount"] if typ == "transferChecked" else info["amount"]) / 1e6
                if amt >= TH:
                    ev.append({"slot": slot, "time": iso(b["blockTime"]), "sig": sig, "asset": SYM[mint], "amount": amt, "usd": amt, "from": a2o.get(src) or src, "to": a2o.get(dst) or dst, "price": 1.0})
    return ev


def iter_blocks():
    import glob, gzip
    for fn in sorted(glob.glob(os.path.join(RAW, "blocks", "*.ndjson.gz"))):
        with gzip.open(fn, "rt") as f:
            for line in f:
                yield json.loads(line)


def section_c():
    import glob
    if not glob.glob(os.path.join(RAW, "blocks", "*.ndjson.gz")):
        prev = os.path.join(BASE, "results.json")
        print("WARNING: raw/blocks not present (raw blocks are not published); keeping section C from the published results.json. Run pull_blocks.py to re-fetch them.")
        return json.load(open(prev))["C"]
    slots = load("block_sample_slots.json")
    events, n_blocks, n_tx, skipped, requested, summary = [], 0, 0, 0, 0, []
    for b in iter_blocks():
        requested += 1
        if b.get("skipped"):
            skipped += 1; summary.append({"slot": b["slot"], "skipped": True}); continue
        n_blocks += 1; n_tx += b["n_tx"]
        summary.append({"slot": b["slot"], "blockTime": b["blockTime"], "blockhash": b["blockhash"], "n_tx": b["n_tx"]})
        assert WSTART <= b["blockTime"] < WEND, "sampled block outside window"
        events += parse_block(b["slot"], b)
    # every instruction is listed; identical repeats are NOT de-duplicated
    events.sort(key=lambda e: (-e["usd"], e["sig"], e["from"], e["to"]))
    json.dump(summary, open(os.path.join(RAW, "blocks_summary.json"), "w"), sort_keys=True)
    return {"events": events, "n_events": len(events), "blocks_requested": requested, "blocks_with_data": n_blocks, "skipped_slots": skipped,
            "txs_scanned": n_tx, "hours": slots["starts"], "usd_total": sum(e["usd"] for e in events),
            "n_sol": sum(1 for e in events if e["asset"] == "SOL"), "n_usdc": sum(1 for e in events if e["asset"] == "USDC"), "n_usdt": sum(1 for e in events if e["asset"] == "USDT"),
            "n_distinct_tx": len({e["sig"] for e in events})}


if __name__ == "__main__":
    res = {"window_start": CFG["window_start"], "window_end": CFG["window_end"], "threshold_usd": TH, "A": section_a(), "B": section_b(), "C": section_c()}
    json.dump(res, open(os.path.join(BASE, "results.json"), "w"), indent=1, sort_keys=True)
    print("A events", res["A"]["n_events"], "B complete", res["B"]["n_complete"], "C events", res["C"]["n_events"])
