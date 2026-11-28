"""Section C raw pull: 60 consecutive finalized slots at the start of each hour of the window, via free public Solana RPC
(publicnode first, api.mainnet-beta as fallback). Raw blocks are streamed to raw/blocks/*.ndjson.gz (one file per hour, resumable)."""
import gzip, json, os, time
from common import *

N = CFG["block_sample"]["slots_per_hour"]
BDIR = os.path.join(RAW, "blocks")
os.makedirs(BDIR, exist_ok=True)
_bt_cache = {}


def block_time(slot):
    if slot in _bt_cache:
        return _bt_cache[slot]
    r = rpc("getBlockTime", [slot])
    v = r.get("result") if r else None
    _bt_cache[slot] = v
    return v


def bt_forward(slot, maxk=40):
    """blockTime of the first non-skipped slot at or after `slot` -> (slot, time)."""
    for k in range(maxk):
        b = block_time(slot + k)
        if b is not None:
            return slot + k, b
    raise SystemExit("no block found near slot %d" % slot)


def first_slot_at(ts, ref_slot, ref_time):
    """First non-skipped slot whose blockTime >= ts. f(slot) = blockTime of first non-skipped slot >= slot is non-decreasing;
    bisect for the smallest slot with f >= ts."""
    hi = ref_slot
    lo = hi - int((ref_time - ts) / 0.3) - 2000
    while bt_forward(lo)[1] >= ts:
        lo -= 20000
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if bt_forward(mid)[1] >= ts:
            hi = mid
        else:
            lo = mid
    s, t = bt_forward(hi)
    p = s - 1
    while block_time(p) is None:
        p -= 1
    assert block_time(p) < ts <= t, (p, ts, t)
    return s


def main():
    assert time.time() > WEND + 120, "window not finished"
    fin = rpc("getSlot", [{"commitment": "finalized"}])["result"]
    ref, ref_t = bt_forward(fin - 200)
    assert ref_t > WEND
    hours = list(range(WSTART, WEND, 3600))
    sp = os.path.join(RAW, "block_sample_slots.json")
    if os.path.exists(sp):
        starts = json.load(open(sp))["starts"]
        sw = json.load(open(sp))
    else:
        starts = []
        for h in hours:
            sl = first_slot_at(h, ref, ref_t)
            starts.append({"hour_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(h)), "first_slot": sl, "block_time_first_slot": block_time(sl)})
            print("hour", starts[-1], flush=True)
        end_slot = first_slot_at(WEND, ref, ref_t)
        sw = {"pulled_at": now_iso(), "method": "first non-skipped slot with blockTime >= hour start (getBlockTime bisection), then 60 consecutive slots",
              "starts": starts, "slots_per_hour": N, "window_first_slot": starts[0]["first_slot"], "window_end_slot": end_slot,
              "slots_in_window": end_slot - starts[0]["first_slot"]}
        save("block_sample_slots.json", sw)
    calls = skipped = 0
    for st in starts:
        fn = os.path.join(BDIR, st["hour_utc"].replace(":", "") + ".ndjson.gz")
        if os.path.exists(fn):
            continue
        tmp = fn + ".part"
        with gzip.open(tmp, "wt") as f:
            for slot in range(st["first_slot"], st["first_slot"] + N):
                r = rpc("getBlock", [slot, {"encoding": "jsonParsed", "transactionDetails": "full", "maxSupportedTransactionVersion": 1, "rewards": False, "commitment": "finalized"}])
                calls += 1
                if r is None or "error" in r:
                    code = (r or {}).get("error", {}).get("code")
                    if code in SKIP_CODES:
                        f.write(json.dumps({"slot": slot, "skipped": True, "code": code}) + "\n"); skipped += 1
                        continue
                    raise SystemExit("getBlock failed slot %d code %s" % (slot, code))
                b = r["result"]
                f.write(json.dumps({"slot": slot, "blockTime": b["blockTime"], "blockhash": b["blockhash"], "n_tx": len(b["transactions"]), "transactions": b["transactions"]}) + "\n")
        os.rename(tmp, fn)
        print("hour done", st["hour_utc"], "calls", calls, "skipped", skipped, flush=True)
    m = load("manifest.json")
    m.setdefault("pulls", {})["blocks"] = now_iso()
    m["slots_in_window"] = sw["slots_in_window"]
    save("manifest.json", m)


if __name__ == "__main__":
    main()
