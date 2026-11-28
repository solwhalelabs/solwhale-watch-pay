# Paying in USDC on Base (optional, off by default)

Besides Solana, the checkout can take **native USDC on Base** (chain ID 8453, Circle's contract
`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`). Everything is read-only: nothing here signs or sends funds.

## Switching it on

It needs three deliberate steps, in this order:

1. The poller: `SWP_EVM_ENABLED=1` in its environment (the config file alone never turns it on). It then also reads the
   `payment.evm` block of `config/product.json`. The poller refuses to start if that block names any address other than the
   Sales EVM address `0x672791c02ff009e8ba37a4c59ed9e2e0f67d201d`, any token other than Circle's USDC on Base, or another chain.
2. The order service: `EVM_ENABLED=1` (see the Worker's SETUP.md).
3. The checkout page's `config.json`: `evm.enabled: true`.

RPC: free endpoints in order, PublicNode then `mainnet.base.org` (override with `SWP_EVM_RPC_URLS`, comma separated, HTTPS only).
Each endpoint's chain ID is checked first, and when two endpoints answer for a receipt they must agree.

## How a payment is matched to an order

EVM has no memo, so the order service adds 1 to 9,999 micro-USDC (under one cent) to the list price and the buyer pays exactly
that amount. A payment settles an order only if a USDC `Transfer` log on that contract goes to the Sales address with exactly
that amount, from the declared payer if one was declared, at least `confirmations` blocks deep (default 120, about 4 minutes),
after the order was created and before it expired (a late one goes to `needs_review`), and the transaction hash never settled
anything before. Different amounts, other tokens or other recipients are never auto-matched; stray transfers to the Sales
address are logged. A buyer may also send the transaction hash from the checkout page. That is only a pointer: it is checked the
same way, and a hash that does not match records nothing.

Orders reuse the existing columns: `source = web-evm:base`, `reference = evm:<order id>`, `unique_atomic` = the exact amount
(the existing unique index keeps two open orders from sharing an amount), `payer` = the declared payer if any. There is no
schema change. The scan position is kept in the `kv` table (`evm:base:cursor`). An order that was never checked is scanned from
its creation, so a payment made before the order was imported is still found.
