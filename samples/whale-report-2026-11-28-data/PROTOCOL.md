# Whale sample: pre-registered protocol (written BEFORE any event data was pulled)

Written: see `PROTOCOL.written_at` (UTC) and the sha256 recorded in `raw/manifest.json`.
Author: SolWhale Labs.

## Window
2026-11-27 21:00:00 UTC (inclusive) to 2026-11-28 20:00:00 UTC (exclusive): 23 hours. All event data is pulled AFTER the window ends (at or after 20:02 UTC on 28 Nov), so every block is finalized.
(23h rather than 24h because the GeckoTerminal trades endpoint only looks back 24h from the call, so a 24h window ending shortly before the pull cannot be fully covered. The section A pull is run first, within the hour after the window ends, so the lookback still covers the whole window; the report states the actual pull time.)

### Superseded window (note kept on purpose)
The first draft of this protocol (written 2026-11-28T18:43:23Z) used 2026-11-27 20:00Z to 2026-11-28 19:00Z. The first attempt stopped before any event data was pulled, and the hand-over concluded that window could no longer be covered by the 24h GeckoTerminal lookback, so a NEW window was fixed rather than risk a partially covered one. No event data from either window had been pulled or looked at when this window was fixed (only the CoinGecko price series, which is not an event). The old files are kept in `superseded-window-1/`. The rules below are unchanged from the first draft: same threshold, same sections, same sampling.

## Whale threshold
USD 50,000 per single swap or transfer (about 710 SOL at the ~$70 SOL price). Chosen after seeing that $100k would leave the deepest SOL/USDC pool with only a handful of events; it is not tuned on any other result.

## Sections and rules
A. Large DEX swaps (>= $50,000 `volume_in_usd`), GeckoTerminal trades endpoint (`trade_volume_in_usd_greater_than=50000`, last 24h, max 300 rows).
   Pool set rule (fixed in `config.json`): for each major token SOL, JUP, WIF, JitoSOL, RAY (and JTO, BONK, PYTH, which are expected to yield none), take the pools GeckoTerminal returns for that mint (first 4), keep those with reserve_in_usd between $1M and $100M (a cap that excludes bogus reserve values), then keep the 2 deepest per token; de-duplicate.
   Every returned row inside the window is reported. If a pool returns 300 rows the pool is flagged truncated.
B. Exchange wallet net flows for a fixed list of 10 wallets labelled by Solscan account pages (label text recorded verbatim at pull time). For each: transaction count in the window, SOL balance change and USDC balance change (token account balances read from the first and last transaction in the window). Net change only: gross inflow and outflow are NOT computed.
C. Block sample: 60 consecutive finalized slots at the start of each of the 23 hours in the window (1,380 slots; the share of all slots in the window is computed and printed in the report). Every native SOL transfer or USDC/USDT token transfer instruction (including inner instructions) of at least $50,000 in those blocks is listed. This is a sample and says nothing about totals.
Prices: SOL USD from CoinGecko market_chart/range (hourly points, as the free API returns for a >24h range; nearest earlier point); USDC and USDT counted at $1.00 (convention, stated in the report).

## Not allowed
No event is dropped, added or re-labelled after the pull. Sections with zero events are published as 'quiet'.
