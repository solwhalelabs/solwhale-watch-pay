# Operator runbook (launch mode)

Launch mode is **online checkout + a poller on this box**. Customers order on the checkout page.
The order Worker sends a signed intake message to the bot inbox (never a personal email address). Contact
addresses in this repo are `hello@solwhalelabs.com` and `support@solwhalelabs.com` (questions and refunds).
You import the signed intake (or, for operator-created orders, use the CLI), poll the chain, then fulfil
(via `solwhale_pro.fulfil` / `activate`). This sales-page tree does not call any API.

The code **never signs or sends funds**. There is no refund or send command. Refunds: No cash refunds. Overpayments are credited as extra reports or alert time. A verified order not delivered within 24h is delivered or credited. Late payments are reviewed by hand. Refund requests are reviewed, with no promise of a refund.

Receiving address: read from `payment.pay_to_file` (default: `config/pay_to.example.json`)
or `$SWP_PAY_TO_FILE` / `$SOLWHALE_PRODUCT_JSON`. The file's `pay_to` must be the approved
Sales address; there is no allowlist bypass.

Set `SWP_DATA_DIR` to a directory outside the repo (order database and access records).
Set `SWP_PRO_ROOT` to the solwhale-pro tree used for live fulfilment if you want the
in-process fulfil hook. Leave it unset to skip that hook. Do not commit a machine-specific
path in this repo.
Optional: `SOLANA_RPC_URL` (a free RPC by default; a keyed URL stays in the environment only).

Online checkout is open (`placeholder` is false). `site.public_api` stays false: this sales-page tree does not create orders. Most orders arrive as signed intake email from the Worker (`import-order`). The CLI is for operator-created orders only. The 5-credit pack (`bundle_5`) is not offered online in this version.

## 1. Create an order (operator CLI)


```bash
# Report (needs a wallet or mint and the buyer's email)
python3 -m solwhale_pay new-order --tier wallet_report --currency USDC \
  --email <delivery-email> --target <WALLET>

python3 -m solwhale_pay new-order --tier token_report --currency USDC \
  --email <delivery-email> --target <MINT>

# 30-day alerts (delivery email required). Webhooks are not accepted at launch.
# bundle_5 (5 report credits) is not offered online in this version; leave it unused.
python3 -m solwhale_pay new-order --tier alerts_30d --currency USDC --email <delivery-email>

# SOL: quoted for 15 minutes from the on-chain Raydium SOL/USDC pool (no Jupiter).
python3 -m solwhale_pay new-order --tier wallet_report --currency SOL \
  --email <delivery-email> --target <WALLET>
```

The command prints JSON: `order_id` (format `SWP-XXXXXXXX`), `amount`, `solana_pay_url`,
`reference`, `recipient`, and for SOL the quote USD rate and `sol_quote_expires_at`.
Show the same later with `python3 -m solwhale_pay show ORDER_ID`.

## 2. Email the buyer

Send them, from the contact address:

* the order ID
* the exact amount and asset (USDC or SOL)
* the Solana Pay link (they can open it in a wallet). Do not attach or describe a QR code.
* a reminder to use Solana mainnet-beta only, and not to send until they have this email
* for SOL: the quote is valid 15 minutes; after that the payment is held for review
* that confirmation and delivery will come by email

Never ask a buyer to connect a wallet anywhere except the checkout's own Pay button, and never ask for any signature other than that payment.

## 3. Poll the chain

Cron-friendly single pass (every minute is enough):

```bash
python3 -m solwhale_pay poll --once
```

Or a long-running loop: `python3 -m solwhale_pay poll --interval 20`.

Matching is by Solana Pay **reference** or the order-ID **memo** only. There is no amount-based matching.
After a match, the amount is validated: an underpayment is `needs_review` (not auto-unlocked); an
overpayment is accepted and credited. A payment is otherwise accepted only if it is finalized, goes to
the `pay_to` owner, is the right mint or SOL, and the signature has not settled another order.

If the buyer paid from an exchange and can only paste a signature:
`python3 -m solwhale_pay attach-sig ORDER_ID SIGNATURE`.
If the transaction includes this order's reference or memo, the usual amount rules apply. If it has
neither, it is recorded as `needs_review` with an operator note and is never auto-unlocked.

## 4. See paid, review, overdue and overpay

```bash
python3 -m solwhale_pay list
python3 -m solwhale_pay list --status needs_review
python3 -m solwhale_pay list --overdue
python3 -m solwhale_pay show ORDER_ID
```

Flags:

* `NEEDS_REVIEW` — late payment, or a SOL payment after the 15-minute quote expired. Do not auto-fulfil. Decide by hand.
* `OVERPAY` — paid more than the list price. Credits are recorded on the order (see below).
* `CREDIT` — credit units and/or extra alert days are on the order.
* `OVERDUE` — paid more than 24 hours ago and not marked delivered. Deliver or add a credit the same day you see it.

## 5. Fulfil / deliver

On `PAID`, the verifier writes an access record under `$SWP_DATA_DIR/access/` and, if `SWP_PRO_ROOT`
is set, writes `state/paid_orders.json` and calls `solwhale_pro.fulfil.fulfil_order` (reports) or the
same path that `python -m solwhale_pro activate` uses (credits and alerts). A fulfilment error does
not un-pay the order; fix and retry:

```bash
# Reports
python -m solwhale_pro fulfil --order-id SWP-AB12CD34 --product token_report --target <MINT> --out orders
# Alerts / credits
python -m solwhale_pro activate --order-id SWP-AB12CD34 --email <delivery-email>
```

Reports are emailed by the team from the email templates, with a reply within 24 hours. Do not promise instant or timed delivery. Alerts are one email digest per day, sent by the team. Do not collect, store or pass a webhook URL: `new-order` and the order API refuse them, and `--webhook` is not a CLI option.
Payment emails give only an order ID, a Solana Pay link and the exact amount; do not include a QR code.
When the email is sent:

```bash
python3 -m solwhale_pay mark-delivered ORDER_ID --note "emailed report"
```

## 6. Credits (no cash refunds)

No cash refunds. Overpayments are credited as extra reports or alert time. A verified order not delivered within 24h is delivered or credited. Late payments are reviewed by hand. Refund requests are reviewed, with no promise of a refund.
The code will never send SOL or USDC.

* **Overpayment:** accepted. Whole extra list prices become extra units of the same product
  (extra report credits, or another 30-day alert period). Residual USDC is converted into
  credit units at the 5-credit pack rate (12 USDC / 5). The order log stores the amounts so
  you can see them (`OVERPAY` / `CREDIT`). Add those credits when activating or fulfil extra reports.
* **Over 1 USDC (or the configured SOL notice threshold):** flagged `NOTICE` on the credit record
  so you can see a large overpay. Still a credit, not a refund.
* **24-hour SLA:** if a verified payment has no report or access within 24 hours, **deliver it or
  credit the order**. The list flags these `OVERDUE`. After a late delivery or a credit:

  ```bash
  python3 -m solwhale_pay add-credit ORDER_ID --credits 1 --note "24h SLA credit"
  python3 -m solwhale_pay mark-delivered ORDER_ID
  ```

* **Refund requests:** reviewed, with no promise of a refund. Forward the request to the team.
  Do not send funds from this tool or from a bot.
* **Missed digest day:** credit the alerts plan with an extra day:
  `python3 -m solwhale_pay add-credit ORDER_ID --days 1 --note "missed digest day"`.

## 7. Late payments

Payments whose block time is after the order expiry, or after the SOL quote expiry, go to
`needs_review`. They do not unlock access automatically. You can still fulfil by hand after review
(for example if the quote moved little and the payment is otherwise good).
