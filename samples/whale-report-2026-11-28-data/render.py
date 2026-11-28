"""Renders the static report page from results.json (and raw/ manifest). No network. Output: out/whale-report-2026-11-28.html"""
import html, json, os, time
from common import *

R = json.load(open(os.path.join(BASE, "results.json")))
A, B, C = R["A"], R["B"], R["C"]
M = load("manifest.json")
OUT = os.path.join(BASE, "out", "whale-report-2026-11-28.html")
os.makedirs(os.path.dirname(OUT), exist_ok=True)
e = html.escape


def acct(a, n=4):
    return '<a href="https://solscan.io/account/%s" rel="noopener" title="%s">%s..%s</a>' % (a, a, a[:n], a[-n:])


def tx(s):
    return '<a href="https://solscan.io/tx/%s" rel="noopener" title="%s">%s..%s</a>' % (s, s, s[:6], s[-4:])


def usd(x, d=0):
    return "${:,.{d}f}".format(x, d=d)


def num(x, d=2):
    return "{:,.{d}f}".format(x, d=d)


def sgn(x, d=0, unit=""):
    return ("+" if x >= 0 else "-") + "{:,.{d}f}".format(abs(x), d=d) + unit


def t(s):
    return s.replace("T", " ").replace("Z", " UTC")


def _fmt(ts):
    return time.strftime("%d %b %Y %H:%M", time.gmtime(ts)).lstrip("0")
WIN = "%s to %s UTC" % (_fmt(WSTART), _fmt(WEND))
CSS = ("body{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:2em auto;padding:0 1em;color:#1b1b1f}h1{font-size:1.6em}"
       "h2{margin-top:1.6em;border-bottom:1px solid #ddd;padding-bottom:.2em}table{border-collapse:collapse;width:100%;font-size:13px}"
       "td,th{border-bottom:1px solid #e3e3e8;padding:4px 8px;text-align:left}th{background:#f4f4f8}td.n,th.n{text-align:right}"
       "blockquote{margin:1em 0;padding:.6em 1em;background:#fff8e1;border-left:4px solid #f0b400}code{background:#eee;padding:0 3px}"
       ".src{color:#555;font-size:12.5px;margin:.3em 0 .8em}.big{font-size:1.05em}a{color:#0b3d4a}.quiet{padding:.6em 1em;background:#f1f6f8;border-left:4px solid #0b3d4a}"
       ".scroll{overflow-x:auto}")
P = []
P.append("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
         "<title>Solana whale sample report, %s</title><style>%s</style><body>" % (e(WIN), CSS))
P.append('<div role="banner" style="background:#0b3d4a;color:#fff;padding:12px 16px;margin:0 0 1.2em 0;font-weight:700;letter-spacing:.02em;border-radius:6px">'
         "SAMPLE REPORT, NOT FINANCIAL ADVICE. Data as of %s. Demonstration report from SolWhale Labs, generated from public data. Not a paid customer report.</div>" % e(t(M["report_generated_at"])))
P.append("<h1>Solana whale sample report: %s</h1>" % e(WIN))
P.append("<p>Window: <b>%s</b> (23 hours) | Whale threshold: <b>%s</b> per single swap or transfer | Generated: %s | "
         "Data: GeckoTerminal (swaps), free public Solana RPC (exchange wallets, block sample, slot times), CoinGecko (SOL/USD), Solscan (wallet labels) | Credit: SolWhale Labs</p>"
         % (e(WIN), usd(R["threshold_usd"]), e(t(M["report_generated_at"]))))
P.append("<blockquote>Informational analysis of public blockchain data. Not financial, investment, legal or tax advice. No profit is promised or implied, and nothing here says any token or wallet is safe. "
         "Data may be incomplete or wrong; verify independently before acting. The window was fixed before the data was pulled. The $50,000 threshold was chosen after a first look (see Method). Within the pools and wallets covered, every event that met the rule is listed.</blockquote>")

# headline
P.append("<h2>Headline numbers</h2><div class=scroll><table><tr><th>Figure</th><th class=n>Value</th><th>Source and window</th></tr>")
top = A["events"][0] if A["events"] else None
rows = [
    ("Swaps of %s or more in %d deepest pools" % (usd(R["threshold_usd"]), len(A["pools"])), "%d swaps, %s" % (A["n_events"], usd(A["usd_total"])), "GeckoTerminal trades API, pools in section A, %s" % WIN),
]
if top:
    rows.append(("Largest single swap", "%s (%s %s to %s %s)" % (usd(top["usd"]), num(top["from_amt"]), e(top["from_sym"]), num(top["to_amt"]), e(top["to_sym"])), "GeckoTerminal, tx %s, %s" % (tx(top["tx"]), e(t(top["time"])))))
rows += [
    ("SOL sold for USDC/USDT in those swaps", "%d swaps, %s" % (A["n_sol_to_stable"], usd(A["sol_to_stable_usd"])), "GeckoTerminal, section A, %s" % WIN),
    ("USDC/USDT used to buy SOL in those swaps", "%d swaps, %s" % (A["n_stable_to_sol"], usd(A["stable_to_sol_usd"])), "GeckoTerminal, section A, %s" % WIN),
    ("Net SOL balance change, %d labelled exchange wallets with complete data" % B["n_complete"], "%s SOL" % sgn(B["total_sol_net"], 0), "Solana public RPC, section B, %s" % WIN),
    ("Net USDC balance change, same wallets", "%s USDC" % sgn(B["total_usdc_net"], 0), "Solana public RPC, section B, %s" % WIN),
    ("Transfers of %s or more in the block sample" % usd(R["threshold_usd"]), "%d events (%d SOL, %d USDC, %d USDT)" % (C["n_events"], C["n_sol"], C["n_usdc"], C["n_usdt"]), "Solana public RPC getBlock, %d blocks, section C" % C["blocks_with_data"]),
]
for a, b, c in rows:
    P.append("<tr><td>%s</td><td class=n>%s</td><td>%s</td></tr>" % (a, b, c))
P.append("</table></div>")

# section 1
P.append("<h2>A. Large swaps (%s or more)</h2>" % usd(R["threshold_usd"]))
P.append('<p class=src>Source: GeckoTerminal public API, <code>/networks/solana/pools/{pool}/trades?trade_volume_in_usd_greater_than=%d</code>, pulled %s. Window: %s. '
         "USD values are GeckoTerminal's <code>volume_in_usd</code>. Pool set chosen by a fixed rule (see Method).</p>" % (R["threshold_usd"], e(t(M["pulls"]["swaps"])), e(WIN)))
P.append("<p>Pools covered (events in window, whether the 300-row API limit was hit):</p><div class=scroll><table><tr><th>Pool</th><th>DEX</th><th class=n>Liquidity (USD)</th><th class=n>Swaps found</th><th class=n>USD total</th><th>API limit hit?</th></tr>")
for p in sorted(A["pools"], key=lambda x: -x["usd_total"]):
    P.append("<tr><td>%s (%s)</td><td>%s</td><td class=n>%s</td><td class=n>%d</td><td class=n>%s</td><td>%s</td></tr>" % (e(p["name"]), acct(p["pool"]), e(p["dex"]), usd(p["reserve_usd"]), p["events"], usd(p["usd_total"]), "yes, truncated" if p["truncated"] else "no"))
P.append("</table></div>")
if A["events"]:
    P.append("<p>Every qualifying swap, largest first:</p><div class=scroll><table><tr><th>Time (UTC)</th><th>Pool</th><th class=n>USD</th><th>Swap</th><th>Signer</th><th>Tx</th></tr>")
    for ev in A["events"]:
        P.append("<tr><td>%s</td><td>%s</td><td class=n>%s</td><td>%s %s to %s %s%s</td><td>%s</td><td>%s</td></tr>" % (
            e(t(ev["time"])[:-4]), e(ev["pool_name"]), usd(ev["usd"]), num(ev["from_amt"]), e(ev["from_sym"]), num(ev["to_amt"]), e(ev["to_sym"]),
            " (flagged anomalous by source)" if ev["anomalous"] else "", acct(ev["signer"]), tx(ev["tx"])))
    P.append("</table></div>")
else:
    P.append("<p class=quiet>Quiet: no swap of this size in the pools covered.</p>")

# section 2
P.append("<h2>B. Exchange wallets: net balance change</h2>")
P.append('<p class=src>Source: Solana public RPC (<code>getSignaturesForAddress</code>, <code>getTransaction</code>), pulled %s. Window: %s. Labels: the title of each wallet\'s public Solscan account page, copied as shown at pull time; '
         "Solscan labels are third-party and not independently verified by us. SOL value at the CoinGecko hourly price at the window end (%s, %s per SOL). "
         "Net change only: each figure is the wallet's balance after its last transaction in the window minus its balance before its first transaction in the window; gross inflows and outflows are not computed, and moves between a wallet and an exchange's own other wallets are included.</p>" % (e(t(M["pulls"]["exchange"])), e(WIN), e(t(B["price_end_ts"])), usd(B["price_end"], 2)))
P.append("<div class=scroll><table><tr><th>Wallet (Solscan label)</th><th class=n>Txs in window</th><th class=n>SOL net</th><th class=n>USDC net</th><th class=n>Net, USD</th><th>Data complete</th></tr>")
for w in sorted(B["wallets"], key=lambda w: -abs(w["net_usd"] or 0)):
    P.append("<tr><td>%s (%s)</td><td class=n>%d</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td>%s</td></tr>" % (
        e(w["label"] or "no label found"), acct(w["address"]), w["sol_tx"],
        sgn(w["sol_net"], 0 if abs(w["sol_net"]) >= 10 else 4) if w["sol_net"] is not None else "n/a", sgn(w["usdc_net"], 0) if w["usdc_net"] is not None else "n/a",
        sgn(w["net_usd"], 0) if w["net_usd"] is not None else "n/a", "yes" if w["complete"] else "no (see notes)"))
P.append("<tr><th>Total, complete wallets (%d)</th><th></th><th class=n>%s</th><th class=n>%s</th><th class=n>%s</th><th></th></tr></table></div>" % (B["n_complete"], sgn(B["total_sol_net"], 0), sgn(B["total_usdc_net"], 0), sgn(B["total_net_usd"], 0)))
P.append("<p>A negative number means the wallet's balance fell over the window (net outflow); a positive number means it rose. This is not a signal about price.</p>")

# section 3
P.append("<h2>C. Block sample: transfers of %s or more</h2>" % usd(R["threshold_usd"]))
share = C["blocks_requested"] / M["slots_in_window"] * 100
N_PER_HOUR = CFG["block_sample"]["slots_per_hour"]
_starts = [h["first_slot"] for h in C["hours"]]
_gaps = [_starts[i+1] - _starts[i] for i in range(len(_starts)-1)]
_slot_sec = (sum(_gaps) / len(_gaps)) and (3600 / (sum(_gaps) / len(_gaps)))
_sample_sec = int(round(N_PER_HOUR * _slot_sec)) if _gaps else 13
P.append('<p class=src>Source: free public Solana RPC <code>getBlock</code> (finalized, jsonParsed), pulled %s. Sample: %d consecutive slots at the start of each of the 23 hours in the window, %d slots in total (%.2f%% of the roughly %s slots in the window), %d with block data, %d skipped slots, %s transactions scanned. '
         "Every native SOL <code>transfer</code> instruction and every USDC/USDT SPL-token <code>transfer</code>/<code>transferChecked</code> instruction (top-level and inner) of at least %s in successful transactions is listed. "
         "SOL at CoinGecko hourly price, stablecoins at $1.00. This is a sample: it says nothing about totals for the day, and a swap or an internal move can appear as a transfer.</p>" % (
             e(t(M["pulls"]["blocks"])), N_PER_HOUR, C["blocks_requested"], share, num(M["slots_in_window"], 0), C["blocks_with_data"], C["skipped_slots"], num(C["txs_scanned"], 0), usd(R["threshold_usd"])))
if C["events"]:
    P.append("<div class=scroll><table><tr><th>Time (UTC)</th><th>Asset</th><th class=n>Amount</th><th class=n>USD</th><th>From</th><th>To</th><th>Tx</th></tr>")
    for ev in C["events"]:
        P.append("<tr><td>%s</td><td>%s</td><td class=n>%s</td><td class=n>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            e(t(ev["time"])[:-4]), e(ev["asset"]), num(ev["amount"], 2), usd(ev["usd"]), acct(ev["from"]), acct(ev["to"]), tx(ev["sig"])))
    P.append("</table></div>")
else:
    P.append("<p class=quiet>Quiet: no transfer of this size in the sampled blocks.</p>")

# method / limits
P.append("<h2>Method and limits</h2><ul>")
P.append("<li><b>Window and threshold were fixed first.</b> The protocol (<code>PROTOCOL.md</code>, sha256 %s, written %s UTC) was written before any swap, wallet or block data was pulled; every event that met the rules is listed and none was added or dropped afterwards. The window is 23 hours because the GeckoTerminal trades endpoint only looks back 24 hours from the call, so the swap data was pulled first, within the hour after the window ended. A first window (27 Nov 20:00 to 28 Nov 19:00 UTC) was registered earlier but replaced before any event data was pulled; the rules are unchanged.</li>" % (e(M["protocol_sha256"][:16]), e(M["protocol_written_at"].replace("T", " ").replace("Z", ""))))
P.append("<li><b>Pool set (rule, not a hand pick):</b> for SOL, JUP, JTO, BONK, WIF, JitoSOL, PYTH and RAY, the first 4 pools GeckoTerminal lists for the mint, kept if liquidity is between $1M and $100M, then the 2 deepest per token. Memecoin pools are not covered. Other pools, other DEX routes and swaps below the threshold are not in section A, so section A is not a total of Solana whale swaps.</li>")
P.append("<li><b>The threshold</b> (%s) was set after seeing that $100k left the deepest SOL/USDC pool with only a handful of events.</li>" % usd(R["threshold_usd"]))
P.append("<li><b>Exchange wallets:</b> a fixed list of 10 addresses with exchange-style Solscan labels. Exchanges use many other wallets, so these are examples, not the exchange's full flows. We do not speculate about who controls any address.</li>")
P.append("<li><b>One transaction can appear more than once in section A</b> if its route crosses several of the covered pools (%d rows, %d distinct transactions), and the USD value is the source's own figure for that pool leg, not a sum for the whole transaction.</li>" % (A["n_events"], A["n_distinct_tx"]))
P.append("<li><b>Section C counts only plain SOL transfers and USDC/USDT token transfers.</b> Wrapped SOL, other tokens, swaps (which move tokens through program accounts) and transfers below the threshold are not counted; a listed transfer can be an exchange sweep, an internal move, or part of a swap route. Each qualifying instruction is its own row, so a transfer and its exact reverse inside one transaction appear as two rows, and one transaction can have several rows (%d rows, %d distinct transactions).</li>" % (C["n_events"], C["n_distinct_tx"]))
P.append("<li><b>The block sample is biased toward the top of the hour.</b> It reads only the first %d slots (about %d seconds) of each hour, when scheduled jobs and bots that move funds on the hour are most likely to run. Many rows are therefore hourly repeats between the same address pairs, and the sample cannot be used to estimate hourly or daily totals.</li>" % (N_PER_HOUR, _sample_sec))
_nz = sum(1 for w in B["wallets"] if w["sol_tx"] == 0 and w["usdc_tx"] == 0)
_nc = sum(1 for w in B["wallets"] if w["sol_tx"] > 0 and w["continuity_ok"] is None)
_bad = sum(1 for w in B["wallets"] if w["continuity_ok"] is False)
P.append("<li><b>Section B:</b> a wallet is marked incomplete if its history in the window was too long to page through on the free public RPC (cap of 120 pages of 1,000 signatures) or if balances could not be read; incomplete wallets would be shown but left out of the totals (all %d complete here). %d listed wallet(s) had no transaction at all in the window and are shown as zero: exchanges rotate hot wallets, so a zero row says nothing about the exchange. A continuity check compares each wallet's balance just before the window with its balance at its first transaction in the window: it matched for every wallet where it could be run, failed for %d, and could not be run for %d wallet(s) with activity because the node returned no earlier transaction. Net balance change includes transaction fees.</li>" % (B["n_complete"], _nz, _bad, _nc))
P.append("<li><b>Free public sources only:</b> GeckoTerminal, CoinGecko free API, public Solana RPC nodes and Solscan public pages. They can lag, round, or rate-limit, and Solscan labels are third-party.</li>")
P.append("<li><b>Prices:</b> CoinGecko free API hourly SOL/USD points; stablecoins counted at $1.00 by convention, not quoted. </li>")
P.append("<li><b>Signers and transfer endpoints</b> are plain on-chain addresses. A signer or a transfer party can be a bot, a program-controlled account or an exchange; the report does not say which.</li>")
P.append("</ul>")
import glob
_bsz = sum(os.path.getsize(f) for f in glob.glob(os.path.join(RAW, "blocks", "*.gz"))) / 1e6
P.append("<h2>Check it yourself</h2><p>Every transaction in the tables links to Solscan. The protocol, the scripts (<code>pull_*.py</code>, <code>analyze.py</code>, <code>render.py</code>, <code>qa.py</code>), the raw API responses for sections A and B and for prices, the sampled slot numbers and a per-block summary are published in the folder "
         "<a href=\"https://github.com/solwhalelabs/solwhale-watch-pay/tree/main/site/samples/whale-report-2026-11-28-data\" rel=\"noopener\"><code>whale-report-2026-11-28-data/</code></a> of the <a href=\"https://github.com/solwhalelabs/solwhale-watch-pay\" rel=\"noopener\">solwhalelabs/solwhale-watch-pay</a> repository. "
         "The raw section C blocks (about %.0f MB compressed) are not included; <code>pull_blocks.py</code> re-fetches the listed slots from a public Solana RPC node with full history.</p>" % _bsz)
P.append("<p>To order a SolWhale Watch report, use the checkout page: <a href=\"https://solwhalelabs.github.io/solwhale-watch-pay/\">https://solwhalelabs.github.io/solwhale-watch-pay/</a>. Other sample reports: <a href=\"./\">sample reports</a>.</p>")
P.append("<footer><p>SolWhale Labs</p></footer></body></html>")
open(OUT, "w").write("".join(P))
print("wrote", OUT, os.path.getsize(OUT))
