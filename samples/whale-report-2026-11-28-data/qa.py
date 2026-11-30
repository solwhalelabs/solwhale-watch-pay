"""Independent recomputation of the headline figures straight from raw/*.json (written separately from analyze.py).
Compares with results.json and exits non-zero on any mismatch. No network."""
import calendar, glob, gzip, json, os, sys, time
BASE = os.path.dirname(os.path.abspath(__file__)); RAW = os.path.join(BASE, "raw")
cfg = json.load(open(os.path.join(BASE, "config.json"))); res = json.load(open(os.path.join(BASE, "results.json")))
ts = lambda s: calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
W0, W1, TH = ts(cfg["window_start"]), ts(cfg["window_end"]), cfg["threshold_usd"]
fails = []
def check(name, mine, theirs, tol=1e-6):
    ok = (abs(mine - theirs) <= tol * max(1, abs(theirs))) if isinstance(mine, (int, float)) else mine == theirs
    print(("OK   " if ok else "FAIL ") + name, mine, theirs)
    if not ok: fails.append(name)

# A
sel = json.load(open(os.path.join(RAW, "pools_selected.json")))["pools"]
swaps = json.load(open(os.path.join(RAW, "swaps_raw.json")))["pools"]
n = tot = 0; txs = set(); s2s = st2s = 0.0; ns2s = nst2s = 0; best = (0, None)
STABLE = {cfg["usdc"], cfg["usdt"]}; SOL = cfg["majors"]["SOL"]
for p, d in swaps.items():
    assert p in sel
    for r in d["rows"]:
        a = r["attributes"]; t = ts(a["block_timestamp"]); v = float(a["volume_in_usd"])
        if W0 <= t < W1 and v >= TH:
            n += 1; tot += v; txs.add(a["tx_hash"])
            if a["from_token_address"] == SOL and a["to_token_address"] in STABLE: s2s += v; ns2s += 1
            if a["to_token_address"] == SOL and a["from_token_address"] in STABLE: st2s += v; nst2s += 1
            if v > best[0]: best = (v, a["tx_hash"])
check("A n_events", n, res["A"]["n_events"]); check("A usd_total", tot, res["A"]["usd_total"]); check("A distinct tx", len(txs), res["A"]["n_distinct_tx"])
check("A sol->stable usd", s2s, res["A"]["sol_to_stable_usd"]); check("A stable->sol usd", st2s, res["A"]["stable_to_sol_usd"])
check("A n sol->stable", ns2s, res["A"]["n_sol_to_stable"]); check("A n stable->sol", nst2s, res["A"]["n_stable_to_sol"])
if res["A"]["events"]: check("A largest tx", best[1], res["A"]["events"][0]["tx"]); check("A largest usd", best[0], res["A"]["events"][0]["usd"])

# B
ex = json.load(open(os.path.join(RAW, "exchange_netflow.json")))
sol = usdc = 0.0; ncomplete = 0
for w in ex["wallets"]:
    s = w["sol"]
    if s["truncated"] or ("net_raw" not in s and s["tx_count"]): continue
    if any(("net_raw" not in u and u["tx_count"]) or u["truncated"] for u in w["usdc"]): continue
    ncomplete += 1
    if "net_raw" in s: sol += (s["end_raw"] - s["start_raw"]) / 1e9
    usdc += sum((u["end_raw"] - u["start_raw"]) / 1e6 for u in w["usdc"] if "end_raw" in u)
check("B complete wallets", ncomplete, res["B"]["n_complete"]); check("B total SOL net", sol, res["B"]["total_sol_net"]); check("B total USDC net", usdc, res["B"]["total_usdc_net"])

# C: independent scan of every instruction (top-level + inner) in every sampled block
def walk(tx):
    m = tx["transaction"]["message"]
    for ins in m["instructions"]: yield ins
    for inner in tx["meta"].get("innerInstructions") or []:
        for ins in inner["instructions"]: yield ins
if not glob.glob(os.path.join(RAW, "blocks", "*.ndjson.gz")):
    print("SKIP C: raw/blocks not present (run pull_blocks.py first)"); print("RESULT:", "A and B MATCH (C skipped)" if not fails else "MISMATCH %s" % fails); sys.exit(1 if fails else 0)
prices = json.load(open(os.path.join(RAW, "sol_usd_coingecko.json")))["prices"]
def px(t):
    best = prices[0][1]
    for p in prices:
        if p[0] / 1000 <= t: best = p[1]
        else: break
    return best
nev = nsol = nstable = 0; ntx = nblocks = 0; sigs = set(); total = 0.0
for fn in sorted(glob.glob(os.path.join(RAW, "blocks", "*.ndjson.gz"))):
    for line in gzip.open(fn, "rt"):
        b = json.loads(line)
        if b.get("skipped"): continue
        nblocks += 1; ntx += len(b["transactions"])
        for tx in b["transactions"]:
            if tx["meta"]["err"] is not None: continue
            mints = {}
            acct = [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]
            la = tx["meta"].get("loadedAddresses") or {}; acct += la.get("writable", []) + la.get("readonly", [])
            for lst in (tx["meta"].get("preTokenBalances") or [], tx["meta"].get("postTokenBalances") or []):
                for tb in lst: mints[acct[tb["accountIndex"]]] = tb["mint"]
            for ins in walk(tx):
                pr = ins.get("parsed")
                if not isinstance(pr, dict): continue
                info = pr.get("info", {}); typ = pr.get("type")
                if ins.get("program") == "system" and typ == "transfer":
                    usd = int(info["lamports"]) / 1e9 * px(b["blockTime"])
                    if usd >= TH: nev += 1; nsol += 1; total += usd; sigs.add(tx["transaction"]["signatures"][0])
                elif ins.get("program") in ("spl-token", "spl-token-2022") and typ in ("transfer", "transferChecked"):
                    mint = info.get("mint") or mints.get(info["source"]) or mints.get(info["destination"])
                    if mint in STABLE:
                        amt = int(info["tokenAmount"]["amount"] if typ == "transferChecked" else info["amount"]) / 1e6
                        if amt >= TH: nev += 1; nstable += 1; total += amt; sigs.add(tx["transaction"]["signatures"][0])
check("C blocks with data", nblocks, res["C"]["blocks_with_data"]); check("C txs scanned", ntx, res["C"]["txs_scanned"])
check("C events", nev, res["C"]["n_events"]); check("C sol events", nsol, res["C"]["n_sol"]); check("C stable events", nstable, res["C"]["n_usdc"] + res["C"]["n_usdt"])
check("C usd total", total, res["C"]["usd_total"]); check("C distinct tx", len(sigs), res["C"]["n_distinct_tx"])
print("RESULT:", "ALL MATCH" if not fails else "MISMATCH %s" % fails)
sys.exit(1 if fails else 0)
