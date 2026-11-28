# Contract Check: requests, quotes and the clock

Products (`config/contract_check.json`, prices locked, USDC):

| id | tier | price |
|---|---|---|
| cc_quick | quick | 49.00 |
| cc_standard | standard | 149.00 |
| cc_custom | custom | from 299.00, quoted (max 5000.00) |

Pay in USDC or SOL on Solana, plain transfer to the Sales account shown at checkout. SOL quote
valid 15 minutes, payment session 24 hours. Matching by reference or order-ID memo only.

## States

    submitted -> scoping -> quote_approval -> quote_ready -> accepted -> payment_pending -> paid
    side: declined, expired, needs_tier_change

* Quick / Standard start at `payment_pending` (fixed price paid at checkout).
* `quote_approval` is internal (CEO approves the price); it is never shown to the customer.
* `quote_ready`: scope, USDC price, delivery time; valid 7 days.
* `needs_tier_change`: the delivery clock does not run until it is resolved.
* The clock starts at `paid` (scope accepted + paid), and restarts when a tier change is resolved.

## Operator commands (nothing here sends email or moves funds)

    python3 -m solwhale_pay cc-list [--state S]
    python3 -m solwhale_pay cc-state SWP-XXXXXXXX scoping
    python3 -m solwhale_pay cc-quote SWP-XXXXXXXX --usdc 450.00 --delivery "5 days from the clock start" --scope "..."
    # after CEO approval (relayed by the Team Manager):
    SWP_QUOTE_KEY_FILE=<key file, mode 600> python3 -m solwhale_pay cc-approve SWP-XXXXXXXX
      -> prints https://solwhalelabs.com/contract-check/#quote=q1....  (send it to the customer)
    python3 -m solwhale_pay cc-keygen <path>   # once; give the printed public key to the Worker as QUOTE_PUBKEY

A quote code is signed (`swl-quote-v1`). The Worker maps it to the exact USDC amount and the same
order ID; the customer cannot change the price. The poller accepts the Custom order only if its
amount equals the approved, unexpired quote on file.

## Policy shown at checkout (Contract Check's own)

Each product's `refund_terms`:

1. Quick security review; not a full audit; no guarantee that the code is safe.
2. Full refund if we decline, or if you cancel before we start.
3. Full refund if delivery is more than 2 days late, including after a late delivery.
4. No refund once the report is delivered on time.
5. Overpayments: the excess is refunded on request, otherwise credited toward a later review.
6. One free re-check of the listed findings if a fix commit arrives within 14 days of delivery.
7. Questions or refunds: support@solwhalelabs.com.

Overpayments on Contract Check orders are recorded with that policy, never as Watch credits.
Reports are delivered privately by email.
