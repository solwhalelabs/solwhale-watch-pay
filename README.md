# solwhale-watch-pay

Read-only payment verification and a static sales page for **SolWhale Watch** (Solana wallet and token
reports, and a time-boxed alerts plan: one email digest per day, sent by the team). Buyers pay USDC or SOL with a plain transfer; a
small Python service reads the chain, matches the payment to the order (by reference or memo only) and
records it for the team to fulfil.

**Status: v0.1, online checkout.** Buyers order on the checkout page. `placeholder` is `false` in `config/product.json`, so live orders are accepted. `site.public_api` stays `false`: this sales-page tree does not call a payment API (the order Worker does). The receiving address is the approved Sales address. The 5-credit pack is not offered online in this version.

The receiving address is read from the JSON file in `payment.pay_to_file` (default: `config/pay_to.example.json`). Live operators may set `$SWP_PAY_TO_FILE`. The service refuses to start unless the address is the approved Sales account. `python3 -m solwhale_pay build-site` copies the loaded value into `site/config.json` for the page.

* No private keys. Pay by Solana Pay link or QR, or connect a wallet on the checkout only to approve your own payment.
* Python 3.9+ standard library only for the service. Free RPC by default (`SOLANA_RPC_URL` overrides).
* Architecture, matching rules and limits: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Layout
| Path | What |
|---|---|
| `config/product.json` | the one config file: tiers, prices, mint, timings, pay_to_file path |
| `solwhale_pay/` | verifier: `verify.py` (matching), `orders.py`, `store.py` (SQLite), `delivery.py`, `server.py`, `cli.py` |
| `site/` | static page (HTML/CSS/JS, no wallet libraries); `config.json` is generated from the config |
| `tests/` | unit tests with fixture transactions (incl. two real mainnet tx fixtures) |
| `scripts/devnet_e2e.py` | optional live test against a local validator or devnet (SOL) |

Launch mode is documented in [docs/OPERATOR.md](docs/OPERATOR.md): email orders, CLI, `poll --once` on the box, fulfilment through solwhale-pro. There is no public API.

The receiving address is read from solwhale-pro `product.json` (`pay_to`), not stored in this tree.

## Run
```bash
python3 -m unittest discover -s tests -t .          # unit tests (no network needed)
python3 -m solwhale_pay build-site                  # regenerate site/config.json after editing config
python3 -m solwhale_pay new-order --tier wallet_report --currency USDC --email <delivery-email> --target <ADDR>
python3 -m solwhale_pay poll --once                 # cron-friendly verification pass
python3 -m solwhale_pay list --overdue
python3 -m solwhale_pay mark-delivered ORDER_ID
python3 -m solwhale_pay check [ORDER_ID]            # one verification pass
python3 -m solwhale_pay status ORDER_ID
```
Data (orders DB, access records, `deliveries.jsonl`) is written to `data/` or `$SWP_DATA_DIR`
(gitignored, keep it outside the repo in production).

### Delivery hook
On a verified payment the service writes `access/<order>.json` and appends `deliveries.jsonl`, then runs
`$SWP_DELIVERY_HOOK_CMD` (argv, no shell, JSON record on stdin) and/or `$SWP_DELIVERY_PY=module:function`.
A failing hook never un-pays an order. Record fields: `order_id, tier, tier_name, currency, paid_atomic,
signature, paid_at, access_code, contact, subject, access_expires_at`.

### Hosting
The page can sit on GitHub Pages under SolWhale Labs; at launch it does not call a payment API. The verifier runs on the box (`poll --once`). See the operator runbook.

## Tests
`python3 -m unittest discover -s tests -t .` runs the unit tests: base58/curve helpers, Solana Pay URL building,
order creation and validation, parsing of SOL/USDC transfers (including real mainnet fixtures), the
reference and memo matching paths (no amount-only matching), rejection of wrong mint, wrong recipient, failed, unfinalized,
underpayments (needs_review), early and late payments, single use of a signature, expiry, delivery hooks, the HTTP API
(validation, rate limiting, access code withheld until paid), and checks that the receiving address is
not hardcoded and that the page tells buyers to order online at checkout (with the in-page payment API off; the order Worker handles checkout).

Optional live test: `E2E_RPC=http://127.0.0.1:8899 python3 scripts/devnet_e2e.py` (needs
`solana-test-validator` and `pip install cryptography`; `E2E_MODE=memo` tests the memo path). The public
devnet RPC currently refuses `requestAirdrop` (HTTP 410), so a local validator is the practical option.
No mainnet transactions are ever sent.

## Licence
MIT, Copyright (c) 2026 SolWhale Labs, see `LICENSE`. `site/qrcode.js` is [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator)
(MIT, © Kazuhiko Arase); "QR Code" is a registered trademark of DENSO WAVE INCORPORATED.

Not financial advice. SolWhale Watch data is informational and may be incomplete.
