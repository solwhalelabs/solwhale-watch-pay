"""Tiny read-only Solana JSON-RPC client (stdlib). Only read methods are implemented."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

# Loopback HTTP is allowed so local test validators can be used. Everything else must be HTTPS.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class RpcError(Exception):
    pass


def validate_rpc_url(url):
    """Return a stripped RPC URL, or raise ValueError.

    A missing or empty URL is an error (no silent mainnet default). HTTPS is
    required, except loopback HTTP for tests.
    """
    text = "" if url is None else str(url).strip()
    if not text:
        raise ValueError("RPC URL is missing or empty; set network.rpc_url or SOLANA_RPC_URL")
    parsed = urllib.parse.urlparse(text)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("RPC URL must include a host and use HTTPS (loopback HTTP is allowed for tests)")
    if scheme == "https":
        return text
    if scheme == "http" and host in _LOOPBACK_HOSTS:
        return text
    raise ValueError("RPC URL must be HTTPS (loopback HTTP is allowed for tests)")


class RpcClient:
    def __init__(self, url, timeout=20, retries=4, backoff=1.5):
        try:
            url = validate_rpc_url(url)
        except ValueError as e:
            raise RpcError(str(e)) from e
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
