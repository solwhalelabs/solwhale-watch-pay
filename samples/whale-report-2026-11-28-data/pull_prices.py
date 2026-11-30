"""CoinGecko free API: SOL/USD market_chart/range over the window (+1h margin each side)."""
import time
from common import *
assert time.time() > WEND + 60, "window not finished"
t0, t1 = WSTART - 3600, WEND + 3600
d = http_json("https://api.coingecko.com/api/v3/coins/solana/market_chart/range?vs_currency=usd&from=%d&to=%d" % (t0, t1))
save("sol_usd_coingecko.json", {"pulled_at": now_iso(), "source": "api.coingecko.com /coins/solana/market_chart/range", "from": t0, "to": t1, "prices": d["prices"]})
print(len(d["prices"]), d["prices"][0], d["prices"][-1])
m = load("manifest.json")
m.setdefault("pulls", {})["prices"] = now_iso()
save("manifest.json", m)
