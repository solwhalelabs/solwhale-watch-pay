"""Shared helpers for the SolWhale Labs whale sample. Standard library only."""
import json, os, time, urllib.request, urllib.error

BASE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(BASE, "raw")
os.makedirs(RAW, exist_ok=True)
CFG = json.load(open(os.path.join(BASE, "config.json")))
UA = "solwhale-labs-whale-sample/0.1 (+https://solwhalelabs.github.io/solwhale-watch-pay/samples/)"
PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
PUBNODE_RPC = "https://solana-rpc.publicnode.com"


def iso_to_ts(s):
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))


WSTART = iso_to_ts(CFG["window_start"])
WEND = iso_to_ts(CFG["window_end"])


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def http_json(url, data=None, headers=None, retries=6, timeout=90):
    import gzip
    h = {"user-agent": UA, "accept": "application/json", "accept-encoding": "gzip"}
    if headers:
        h.update(headers)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            resp = urllib.request.urlopen(req, timeout=timeout)
            raw = resp.read()
            if resp.headers.get("content-encoding") == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw)
        except urllib.error.HTTPError as e:
            last = e
            time.sleep(min(60, 4 * (i + 1) * (2 if e.code == 429 else 1)))
        except Exception as e:
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError("request failed: %s" % type(last).__name__)


RPC_URLS = [PUBNODE_RPC, PUBLIC_RPC]
SKIP_CODES = (-32007, -32009, -32004, -32001)


def rpc(method, params, urls=None, retries=4):
    """JSON-RPC over free Solana RPC endpoints only (publicnode first, then api.mainnet-beta). Returns the response dict;
    block-skipped style errors are returned as-is."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last = None
    for i in range(retries):
        for u in (urls or RPC_URLS):
            try:
                r = http_json(u, data=body, headers={"content-type": "application/json"}, retries=2)
            except RuntimeError as ex:
                last = {"error": {"code": -1, "message": str(ex)}}
                continue
            if "error" in r:
                if r["error"].get("code") in SKIP_CODES and u == (urls or RPC_URLS)[-1]:
                    return r
                last = r
                continue
            return r
        time.sleep(3 * (i + 1))
    return last


def save(name, obj):
    with open(os.path.join(RAW, name), "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)


def load(name):
    return json.load(open(os.path.join(RAW, name)))
