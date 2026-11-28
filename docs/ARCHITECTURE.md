# Architecture

```
 Buyer's browser                      Verifier service (Python, stdlib)                 Solana (free RPC)
 ┌────────────────────┐  POST /api/orders   ┌──────────────────────────────┐
 │ static sales page  │ ─────────────────▶ │ create order: id, random      │
 │ (GitHub Pages)     │ ◀───────────────── │ reference pubkey, memo        │
 │ shows link + QR    │  Solana Pay request │ SQLite (data/, gitignored)    │
 └─────────┬──────────┘                     │                               │  getSignaturesForAddress
           │ plain transfer from            │ poll loop / on-demand check ──┼──▶ getTransaction (finalized)
           ▼ buyer's own wallet app         │                               │  getTokenAccountsByOwner
   [ Solana: transfer + reference + memo ]  │ verified ─▶ mark paid ─▶      │
           │                                │ delivery hook (access record, │
           └─ GET /api/orders/<id> ────────▶│ command, python callable)     │
                                            └──────────────────────────────┘
```

## Honest constraint: a static site cannot gate content
GitHub Pages serves files; it has no server-side logic. So:
* The **page** is static and only *displays* things. It holds no secrets and enforces nothing.
* The **verifier** is a small separate process that reads the chain, owns the order database and decides
  who is paid. It must run somewhere that stays up (the box, or a free host). Gating (a report link, a
  time-boxed alerts plan) must be enforced by the *delivery* side using the access record the
  verifier produces, never by the page.
* Delivery is "push": on payment the hook hands the delivery module a JSON record (order id,
  product, subject address/mint, contact, access code, expiry). The buyer also sees the access code on the
  status page (the order ID acts as a bearer token for that view).

## Order and matching
Every order gets: an unguessable ID (`SWP-` + 8 chars, compatible with solwhale_pro) and a random
**reference** public key (random bytes that decompress to an ed25519 point, so it looks like any pubkey;
nobody holds a secret for it). The Solana Pay URL carries amount, `spl-token`, `reference`, `label`,
`message` and `memo` (= order ID). There is no unique-amount fallback and no config switch for it.

A payment is matched only by:
1. **reference**: `getSignaturesForAddress(reference)` finds the buyer's transaction.
2. **memo**: an SPL Memo containing the order ID in a transfer into our receiving account.

After a reference or memo match, the amount is validated: an underpayment goes to `needs_review` and is
not auto-unlocked; an overpayment is accepted and credited. A transfer with neither reference nor memo
is never auto-matched, even if the amount is exact. An operator can attach a pasted signature
(`attach-sig`); without a reference or memo that record is `needs_review` and never auto-unlocked.

Checks on every path: transaction succeeded; signature `finalized`; amount credited to the recipient
**owner** in the right asset (SOL: lamport balance delta of the recipient; USDC: token-balance delta for
`owner == recipient` and `mint == EPjFWdd5…`, so a look-alike mint is rejected); block time not earlier
than the order (minus clock skew) and not after its expiry (late payments go to `needs_review`, they are
not auto-unlocked); and the signature is recorded in a table with `signature` as PRIMARY KEY, so one
transaction can settle at most one order, even across restarts or races.

Known limits (by design, documented rather than hidden):
* Overpayment is accepted and credited, never sent back as cash.
* There is no amount-only matching path. A payment of the list price alone cannot unlock an order.
* The free RPC is rate-limited; the verifier retries with backoff, throttles on-demand checks and keeps
  a scan cursor. A busy shop should use a free keyed RPC tier supplied via `SOLANA_RPC_URL`.
* USDC to a recipient whose token account does not exist yet cannot be scanned for the memo path until the
  first USDC arrives (the reference path works regardless).

## Security posture
* No private keys, seed phrases or signing anywhere. The code has no function that builds or sends a
  transaction (the optional `scripts/devnet_e2e.py` test is the only code that signs, with a throwaway
  in-memory key, and is not imported by the service).
* The report pages never connect to a wallet. The checkout's optional Wallet Standard pay is the only wallet connection. Payments can also be plain transfers via a `solana:` link/QR.
* Order API: per-IP rate limit, pending-order cap, 4 KB body limit, strict input validation, no PII
  except an optional contact string; access code is withheld until paid; `Cache-Control: no-store`.
* Page: strict CSP, all remote text rendered with `textContent`.
* Runtime data (orders, access records, logs) lives under `SWP_DATA_DIR` (default `data/`, gitignored,
  files mode 0600).

## Where to run the verifier (decision needed)
Options, all free: (a) on the existing box with `python3 -m solwhale_pay serve` (simplest; needs a public
URL, e.g. a free Cloudflare/ngrok-style tunnel, which is a third-party dependency), (b) a free-tier host
that runs Python and keeps SQLite on disk, (c) no public API at all: run only `poll` on the box, publish
no ordering API, and take orders manually (create an order with `new-order`, send the buyer the link).
The page's `api_base` in `config/product.json` points at whichever is chosen.

## Receiving address and checkout
The receiving address is loaded from the JSON file in `payment.pay_to_file` (default: `config/pay_to.example.json`) or `$SWP_PAY_TO_FILE`. Load refuses to start unless the address is the approved Sales account. The verifier uses it for matching; the static page displays it from generated `site/config.json`. Online checkout is open (`placeholder: false`). `site.public_api` stays false: this sales-page tree does not create orders. Buyers order on the checkout page; the order Worker emails a signed intake message to the team inbox.


## Launch mode
The sales page does not call an API (`site.public_api` is false). Operators create orders with
`python3 -m solwhale_pay new-order`, email the Solana Pay link, and run `poll --once` on the box.
Delivery is by email via `solwhale_pro.fulfil.fulfil_order` / `activate`. See docs/OPERATOR.md.

Live operators may point `$SWP_PAY_TO_FILE` at another `pay_to` file; `$SWP_PRO_ROOT` at the fulfilment tree. Neither path is stored as a machine-specific default in this repo.

Matching is by reference or memo only. There is no amount-based matching path.

SOL amounts are quoted for 15 minutes from Raydium SOL/USDC pool reserves (no Jupiter). A SOL
payment after the quote expiry is `needs_review`.

Refunds: No cash refunds. Overpayments are credited as extra reports or alert time. A verified order not delivered within 24h is delivered or credited. Late payments are reviewed by hand. Refund requests are reviewed, with no promise of a refund. This tool never sends funds. Paid orders with no delivery after 24 hours are
flagged OVERDUE so the operator can deliver or credit.
Alerts have no web page route: one email digest per day, sent by the team.
At launch, `create_order`, the CLI and the order API refuse any webhook; no sold path stores or calls one.

Do not deploy commits that still enable amount-only matching: `23d7a37` (superseded history),
`08f7e4d`, `0e89fc2`, and `667357e`. `00989cf` still contains an opt-in unique-amount path and
should not be deployed. `369501f` removed that path.
