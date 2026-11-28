# Online checkout intake (order Worker -> poller)

Customers order on the checkout page. They never email an order. The page calls the order
Worker (`api.solwhalelabs.com`, repo `solwhale-order-worker`). The Worker:

1. checks the product against its locked price list (the same prices as `config/product.json`
   and `config/contract_check.json`),
2. makes the order ID (`SWP-XXXXXXXX`) and a fresh Solana Pay reference itself (the browser never
   sets an amount, a recipient or an ID),
3. emails one signed intake message to the bot inbox, and only then returns the payment request.
   If that email fails, no order is returned and nothing can be paid.

The delivery email travels only in that intake email. The memo and the reference carry only the order ID.

## Trust

Each intake email carries an Ed25519-signed block (`-----BEGIN SWL ORDER v1-----`, and for
Contract Check also `-----BEGIN SWL CCREQ v1-----`). The poller verifies it with the Worker's
**public key** in `SWP_ORDER_PUBKEY` (64 hex chars; not a secret). A forged or edited email is
refused. The poller then re-checks every field against its own config: recipient = Sales,
locked USDC price, SOL amount recomputed from the stated quote, 15-minute SOL quote, 24-hour
session, 0.5 SOL cap (100 SOL for Contract Check).

## Operator steps

    export SWP_ORDER_PUBKEY=<hex printed by the Worker's make-signing-key script>
    python3 -m solwhale_pay import-order saved-email.eml       # or: ... import-order < email.txt
    python3 -m solwhale_pay import-tx saved-tx-email.eml        # buyer's "I paid" pointer

`import-order` is idempotent. A later block for the same pending order (a fresh SOL quote, or a
Custom quote acceptance) replaces its payment details; an older block can never roll an order back.
`import-tx` is a pointer only: the tx must still be finalized, pay Sales, carry the order's
reference or memo and meet the amount rules. Amount alone never matches.

After import the usual poll loop pays the order by reference or memo, exactly as for
CLI-created orders.

## Refund terms per product

Each product in the config has its own `refund_terms` list, shown at checkout.
Watch products keep the current Watch policy for this launch; the later services push changes
only those config lines. Contract Check products carry Contract Check's own terms (see
`tests/test_contract_check.py`). The loader refuses a Contract Check product with the Watch
"no cash refunds" text.
