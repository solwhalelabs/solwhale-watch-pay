"""Section B raw pull: labelled exchange wallets, net SOL / USDC change over the window.
Free public Solana RPC only (publicnode, api.mainnet-beta fallback). Run after the window has ended."""
import re, sys, time, urllib.request
from common import *

assert time.time() > WEND + 120, "window not finished"
USDC = CFG["usdc"]


def solscan_label(addr):
    req = urllib.request.Request("https://solscan.io/account/" + addr, headers={"user-agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=40).read().decode("utf8", "replace")
    m = re.search(r"<title>([^<]*)</title>", html)
    return m.group(1).strip() if m else None


def all_window_sigs(addr, cap_pages=120):
    out, before, pages, prev = [], None, 0, None
    while pages < cap_pages:
        p = {"limit": 1000, "commitment": "finalized"}
        if before:
            p["before"] = before
        r = rpc("getSignaturesForAddress", [addr, p])["result"]
        pages += 1
        if not r:
            break
        done = False
        for s in r:
            bt = s.get("blockTime") or 0
            if bt >= WEND:
                continue
            if bt >= WSTART:
                out.append({"signature": s["signature"], "slot": s["slot"], "blockTime": bt, "err": s["err"] is not None})
            else:
                prev = {"signature": s["signature"], "slot": s["slot"], "blockTime": bt}
                done = True
                break
        if done:
            break
        before = r[-1]["signature"]
    return out, prev, pages, (pages >= cap_pages)


def get_tx(sig):
    r = rpc("getTransaction", [sig, {"encoding": "json", "maxSupportedTransactionVersion": 1, "commitment": "finalized"}])
    if not r.get("result"):
        r = rpc("getTransaction", [sig, {"encoding": "json", "maxSupportedTransactionVersion": 1, "commitment": "finalized"}], urls=[PUBLIC_RPC])
    return r["result"]


def keys(tx):
    k = list(tx["transaction"]["message"]["accountKeys"])
    la = tx["meta"].get("loadedAddresses") or {}
    return k + la.get("writable", []) + la.get("readonly", [])


def sol_bal(tx, addr):
    i = keys(tx).index(addr)
    return tx["meta"]["preBalances"][i], tx["meta"]["postBalances"][i]


def tok_bal(tx, acct_addr):
    """(pre, post) token amount of a token account in this tx, or None if the tx carries no balance entry for it."""
    i = keys(tx).index(acct_addr)
    def f(lst):
        for b in lst or []:
            if b["accountIndex"] == i:
                return int(b["uiTokenAmount"]["amount"])
        return None
    pre, post = f(tx["meta"].get("preTokenBalances")), f(tx["meta"].get("postTokenBalances"))
    if pre is None and post is None:
        return None
    # an account created in this tx has no pre entry (0); a closed one has no post entry (0)
    return (pre or 0, post or 0)


def sol_pair(tx, addr):
    return sol_bal(tx, addr)


def net_change(addr, kind):
    sigs, prev, pages, truncated = all_window_sigs(addr)
    res = {"address": addr, "tx_count": len(sigs), "failed_tx": sum(1 for s in sigs if s["err"]), "pages": pages, "truncated": truncated,
           "oldest": sigs[-1] if sigs else None, "newest": sigs[0] if sigs else None, "prev": prev}
    if sigs and not truncated:
        fn = sol_pair if kind == "sol" else tok_bal
        start = end = None
        for s in reversed(sigs[-6:]):                       # oldest first
            pr = fn(get_tx(s["signature"]), addr)
            if pr is not None:
                start = pr[0]; res["start_sig"] = s["signature"]; break
        for s in sigs[:6]:                                  # newest first
            pr = fn(get_tx(s["signature"]), addr)
            if pr is not None:
                end = pr[1]; res["end_sig"] = s["signature"]; break
        if start is not None and end is not None:
            res.update({"start_raw": start, "end_raw": end, "net_raw": end - start})
            if prev:
                pr = fn(get_tx(prev["signature"]), addr)
                if pr is not None:
                    res["continuity_prev_post_raw"] = pr[1]
                    res["continuity_ok"] = (pr[1] == start)
    elif not sigs:
        res["note"] = "no transactions in window"
    return res, sigs


def main():
    out = {"pulled_at": now_iso(), "window_start": CFG["window_start"], "window_end": CFG["window_end"], "wallets": []}
    allsigs = {}
    for w in CFG["exchange_wallets"]:
        e = {"owner": w}
        try:
            e["solscan_title"] = solscan_label(w)
        except Exception as ex:
            e["solscan_title"] = None; e["label_error"] = type(ex).__name__
        ai = rpc("getAccountInfo", [w, {"encoding": "base64"}])["result"]["value"]
        e["owner_program"] = ai["owner"] if ai else None
        e["lamports_now"] = ai["lamports"] if ai else None
        e["sol"], s = net_change(w, "sol"); allsigs[w] = s
        ta = rpc("getTokenAccountsByOwner", [w, {"mint": USDC}, {"encoding": "jsonParsed"}])
        accts = [x["pubkey"] for x in (ta.get("result") or {}).get("value", [])]
        e["usdc_token_accounts"] = accts
        e["usdc"] = []
        for a in accts:
            r, s2 = net_change(a, "tok"); e["usdc"].append(r); allsigs[a] = s2
        out["wallets"].append(e)
        save("exchange_netflow.json", out); save("exchange_sigs.json", allsigs)
        print(e["solscan_title"], e["sol"]["tx_count"], e["sol"].get("net_raw"), [u["net_raw"] if "net_raw" in u else None for u in e["usdc"]], flush=True)
    save("exchange_netflow.json", out)
    save("exchange_sigs.json", allsigs)

main()
m = load("manifest.json")
m.setdefault("pulls", {})["exchange"] = now_iso()
save("manifest.json", m)
