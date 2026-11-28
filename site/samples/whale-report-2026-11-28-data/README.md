# Whale sample report, 27 Nov 2026 21:00 to 28 Nov 2026 20:00 UTC: data and scripts

Published by SolWhale Labs. The report is `../whale-report-2026-11-28.html`. Sample report, not financial advice.

- `PROTOCOL.md`, `PROTOCOL.written_at`, `config.json`: the rules, fixed before any event data was pulled (hashes in `raw/manifest.json`).
- `pull_*.py`: how the raw data was fetched from free public sources (GeckoTerminal, CoinGecko free API, public Solana RPC nodes, Solscan public pages). They read no API keys.
- `raw/`: raw responses for sections A and B and for prices, the sampled slot numbers (`block_sample_slots.json`) and a per-block summary (`blocks_summary.json`).
- `analyze.py` regenerates every figure into `results.json`; `qa.py` recomputes the headline figures independently and compares them; `render.py` writes the page.
- The raw section C blocks (about 700 MB compressed) are not included. `python3 pull_blocks.py` re-fetches the listed slots from a public RPC node with full history; until then `analyze.py` keeps section C from the published `results.json` and `qa.py` skips section C.

Run: `python3 analyze.py && python3 qa.py` (no network needed).
