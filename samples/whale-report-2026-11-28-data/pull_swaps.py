"""Section A raw pull: pool set + large swaps from GeckoTerminal (keyless). Run after the window ended."""
import time
from common import *
assert time.time() > WEND + 60, "window not finished"
H = {"accept": "application/json;version=20230302"}
API = "https://api.geckoterminal.com/api/v2/networks/solana"
R = CFG["pool_rule"]

def g(path):
    time.sleep(2.6)  # free tier: 30 calls/min
    return http_json(API + path, headers=H)

cands, per_token, chosen = {}, {}, {}
for sym, mint in CFG["majors"].items():
    d = g("/tokens/%s/pools?page=1" % mint)
    cands[sym] = d
    rows = []
    for p in d["data"][: R["first_n_returned"]]:
        a = p["attributes"]
        liq = float(a["reserve_in_usd"] or 0)
        if R["reserve_min_usd"] <= liq <= R["reserve_max_usd"]:
            rows.append((liq, p))
    rows.sort(key=lambda x: -x[0])
    per_token[sym] = [p["attributes"]["address"] for _, p in rows[: R["per_token"]]]
    for _, p in rows[: R["per_token"]]:
        chosen[p["attributes"]["address"]] = {"name": p["attributes"]["name"], "dex": p["relationships"]["dex"]["data"]["id"],
            "reserve_in_usd": p["attributes"]["reserve_in_usd"], "volume_h24_usd": p["attributes"]["volume_usd"]["h24"], "selected_for": []}
for sym, lst in per_token.items():
    for a in lst:
        chosen[a]["selected_for"].append(sym)
save("pools_candidates.json", {"pulled_at": now_iso(), "source": "GeckoTerminal /networks/solana/tokens/{mint}/pools", "responses": cands})
save("pools_selected.json", {"pulled_at": now_iso(), "rule": R, "pools": chosen})
print(len(chosen), "pools:", {a[:6]: c["name"] for a, c in chosen.items()}, flush=True)

trades = {}
for addr in chosen:
    d = g("/pools/%s/trades?trade_volume_in_usd_greater_than=%d" % (addr, CFG["threshold_usd"]))
    trades[addr] = {"pulled_at": now_iso(), "n_rows": len(d["data"]), "rows": d["data"]}
    print(chosen[addr]["name"], addr[:6], len(d["data"]), flush=True)
save("swaps_raw.json", {"source": "GeckoTerminal /networks/solana/pools/{pool}/trades?trade_volume_in_usd_greater_than=%d" % CFG["threshold_usd"], "pools": trades})
m = load("manifest.json")
m.setdefault("pulls", {})["swaps"] = now_iso()
save("manifest.json", m)
