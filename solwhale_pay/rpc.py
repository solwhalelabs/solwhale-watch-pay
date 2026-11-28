"""Tiny read-only Solana JSON-RPC client (stdlib). Only read methods are implemented."""
import json
import time
import urllib.error
import urllib.request

DEFAULT_RPC = "https://api.mainnet-beta.solana.com"


class RpcError(Exception):
    pass


class RpcClient:
    def __init__(self, url=DEFAULT_RPC, timeout=20, retries=4, backoff=1.5):
        self.url, self.timeout, self.retries, self.backoff = url, timeout, retries, backoff
        self._id = 0

    def call(self, method, params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}).encode()
        req = urllib.request.Request(self.url, data=body, headers={
            "content-type": "application/json", "user-agent": "solwhale-watch-pay/0.1"})
        last = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.loads(r.read())
                if "error" in data:
                    code = data["error"].get("code")
                    if code in (429, -32005):  # rate limited / node unhealthy: retry
                        last = RpcError(str(data["error"].get("message")))
                    else:
                        raise RpcError(f"{method}: {data['error'].get('message')}")
                else:
                    return data.get("result")
            except urllib.error.HTTPError as e:
                last = RpcError(f"{method}: HTTP {e.code}")
                if e.code not in (429, 500, 502, 503, 504):
                    raise last
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = RpcError(f"{method}: network error {type(e).__name__}")
            time.sleep(self.backoff * (2 ** attempt))
        raise last or RpcError(method + ": failed")

    # --- read methods used by the verifier ---
    def get_signatures_for_address(self, address, limit=20, before=None, until=None):
        cfg = {"limit": limit, "commitment": "finalized"}
        if before:
            cfg["before"] = before
        if until:
            cfg["until"] = until
        return self.call("getSignaturesForAddress", [address, cfg]) or []

    def get_transaction(self, signature):
        return self.call("getTransaction", [signature, {
            "encoding": "jsonParsed", "commitment": "finalized", "maxSupportedTransactionVersion": 0}])

    def get_token_accounts_by_owner(self, owner, mint):
        res = self.call("getTokenAccountsByOwner", [owner, {"mint": mint}, {"encoding": "jsonParsed", "commitment": "finalized"}])
        return [v["pubkey"] for v in (res or {}).get("value", [])]
