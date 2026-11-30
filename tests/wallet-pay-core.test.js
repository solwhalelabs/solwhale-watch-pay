// Unit tests for assets/wallet-pay-core.js. Run: node tests/wallet-pay-core.test.js (Node 20+). No dependencies.
"use strict";
const assert = require("assert");
const crypto = require("crypto");
const C = require("../assets/wallet-pay-core.js");

const rnd = () => C.b58encode(crypto.randomBytes(32));
const OTHER = rnd(), PAYER = rnd(), REF = rnd(), BH = rnd();
const SHIPPED = require("../config.json");   // tiers/prices come from the shipped product config
const MAIN = { cluster: "mainnet-beta", recipient: C.SALES_SOL, usdc_mint: C.MAINNET_USDC_MINT, tiers: SHIPPED.tiers };
const SOL_USD = 87;                          // test price: 0.034512 SOL ~= 3.00 USDC (token report)
const SOL_LINK = `solana:${C.SALES_SOL}?amount=0.034512&reference=${REF}&label=SolWhale%20Watch&message=Wallet%20report&memo=SWP-ABCD1234`;
const USDC_LINK = `solana:${C.SALES_SOL}?amount=5&spl-token=${C.MAINNET_USDC_MINT}&reference=${REF}&label=SolWhale%20Watch&memo=SWP-ABCD1234`;
let n = 0;
async function t(name, fn) { try { await fn(); n++; console.log("ok   " + name); } catch (e) { console.log("FAIL " + name + ": " + e.message); process.exitCode = 1; } }
const rejects = (p, re) => assert.rejects(p, re);

(async () => {
  // ---- recipient assert ----
  await t("assert accepts the Sales address", () => assert.strictEqual(C.assertSalesRecipient(C.SALES_SOL), C.SALES_SOL));
  await t("assert rejects a different address", () => assert.throws(() => C.assertSalesRecipient(OTHER), /not the approved Sales address/));
  await t("assert rejects PAUSED / empty", () => { assert.throws(() => C.assertSalesRecipient("PAUSED")); assert.throws(() => C.assertSalesRecipient("")); });
  await t("assert rejects a one-character change", () => assert.throws(() => C.assertSalesRecipient(C.SALES_SOL.slice(0, -1) + "J")));
  await t("EVM assert accepts Sales (any case), rejects others", () => {
    assert.strictEqual(C.assertSalesRecipientEvm(C.SALES_EVM.toLowerCase()), C.SALES_EVM);
    assert.throws(() => C.assertSalesRecipientEvm("0x" + crypto.randomBytes(20).toString("hex")), /not the approved Sales/);
  });

  // ---- link parsing ----
  await t("parses a SOL link", () => { const r = C.parseSolanaPayLink(SOL_LINK, MAIN); assert.strictEqual(r.currency, "SOL"); assert.strictEqual(r.amountAtomic, 34512000n); assert.strictEqual(r.reference, REF); assert.strictEqual(r.orderId, "SWP-ABCD1234"); });
  await t("parses a USDC link", () => { const r = C.parseSolanaPayLink(USDC_LINK, MAIN); assert.strictEqual(r.currency, "USDC"); assert.strictEqual(r.amountAtomic, 5000000n); });
  await t("rejects a link to another recipient", () => assert.throws(() => C.parseSolanaPayLink(SOL_LINK.replace(C.SALES_SOL, OTHER), MAIN), /Sales/));
  await t("rejects when config.json recipient is not Sales", () => assert.throws(() => C.parseSolanaPayLink(SOL_LINK, { ...MAIN, recipient: OTHER }), /Sales/));
  await t("rejects a non-USDC spl-token", () => assert.throws(() => C.parseSolanaPayLink(USDC_LINK.replace(C.MAINNET_USDC_MINT, OTHER), MAIN), /USDC/));
  await t("rejects a mainnet config with a non-USDC mint", () => assert.throws(() => C.parseSolanaPayLink(USDC_LINK, { ...MAIN, usdc_mint: OTHER }), /mainnet USDC/));
  await t("rejects a link without an order-ID memo", () => assert.throws(() => C.parseSolanaPayLink(SOL_LINK.replace("&memo=SWP-ABCD1234", ""), MAIN), /order ID/));
  await t("rejects a malformed memo", () => assert.throws(() => C.parseSolanaPayLink(SOL_LINK.replace("SWP-ABCD1234", "hello"), MAIN), /order ID/));
  await t("rejects a missing amount", () => assert.throws(() => C.parseSolanaPayLink(SOL_LINK.replace("amount=0.034512&", ""), MAIN), /amount/));
  await t("rejects too many decimals / negative / zero", () => {
    assert.throws(() => C.parseSolanaPayLink(USDC_LINK.replace("amount=5", "amount=5.0000001"), MAIN));
    assert.throws(() => C.parseSolanaPayLink(USDC_LINK.replace("amount=5", "amount=-5"), MAIN));
    assert.throws(() => C.parseSolanaPayLink(USDC_LINK.replace("amount=5", "amount=0"), MAIN));
  });
  await t("rejects two references, unknown fields, non-solana links", () => {
    assert.throws(() => C.parseSolanaPayLink(SOL_LINK + "&reference=" + rnd(), MAIN), /more than one reference/);
    assert.throws(() => C.parseSolanaPayLink(SOL_LINK + "&redirect=x", MAIN), /unexpected/);
    assert.throws(() => C.parseSolanaPayLink("https://example.com/?" + SOL_LINK, MAIN), /Solana Pay/);
  });

  // ---- amount caps (FIX round) ----
  const withAmt = (link, a) => link.replace(/amount=[^&]+/, "amount=" + a);
  await t("caps are named constants: 12 USDC and 0.5 SOL", () => { assert.strictEqual(C.MAX_USDC_ATOMIC, 12000000n); assert.strictEqual(C.MAX_SOL_LAMPORTS, 500000000n); });
  await t("USDC at the cap (12, = 5-credit bundle) is accepted", () => assert.strictEqual(C.parseSolanaPayLink(withAmt(USDC_LINK, "12"), MAIN).amountAtomic, 12000000n));
  await t("USDC over the cap (12.000001, 13) is refused", () => {
    assert.throws(() => C.parseSolanaPayLink(withAmt(USDC_LINK, "12.000001"), MAIN), /above the largest order/);
    assert.throws(() => C.parseSolanaPayLink(withAmt(USDC_LINK, "13"), MAIN), /above the largest order/);
  });
  await t("SOL at the cap (0.5) is accepted", () => assert.strictEqual(C.parseSolanaPayLink(withAmt(SOL_LINK, "0.5"), MAIN).amountAtomic, 500000000n));
  await t("SOL over the cap (0.500000001, 1) is refused", () => {
    assert.throws(() => C.parseSolanaPayLink(withAmt(SOL_LINK, "0.500000001"), MAIN), /above the largest order/);
    assert.throws(() => C.parseSolanaPayLink(withAmt(SOL_LINK, "1"), MAIN), /above the largest order/);
  });
  await t("crafted #pay= link with amount=500 is refused (SOL and USDC)", () => {
    for (const base of [SOL_LINK, USDC_LINK]) {
      const hash = "#pay=" + encodeURIComponent(withAmt(base, "500"));
      const link = decodeURIComponent(hash.slice(5));   // exactly what wallet-pay.js does with location.hash
      assert.throws(() => C.parseSolanaPayLink(link, MAIN), /above the largest order/);
    }
  });
  await t("build and verify also refuse an over-cap req (defence in depth)", async () => {
    const r = { ...C.parseSolanaPayLink(SOL_LINK, MAIN), amountAtomic: 500000001n };
    await rejects(Promise.resolve().then(() => C.buildPaymentMessage({ payer: PAYER, req: r, cfg: MAIN, recentBlockhash: BH, solCheck: { priceChecked: false } })), /above the largest order/);
    await rejects(C.verifyPaymentMessage(new Uint8Array(0), { payer: PAYER, req: r, cfg: MAIN, solCheck: { priceChecked: false } }), /above the largest order/);
    const u = { ...C.parseSolanaPayLink(USDC_LINK, MAIN), amountAtomic: 4000000n };
    await rejects(Promise.resolve().then(() => C.buildPaymentMessage({ payer: PAYER, req: u, cfg: MAIN, recentBlockhash: BH })), /not the price/);
  });

  // ---- amount must come from the product config (FIX round, TM addition) ----
  await t("shipped config.json tiers are 5 / 3 / 12 / 9 USDC", () => assert.deepStrictEqual(SHIPPED.tiers.map(x => x.prices.USDC), ["5.00", "3.00", "12.00", "9.00"]));
  await t("USDC: each exact tier price is accepted and names its tier", () => {
    for (const [a, id] of [["5", "wallet_report"], ["5.00", "wallet_report"], ["3", "token_report"], ["12", "bundle_5"], ["9", "alerts_30d"]])
      assert.strictEqual(C.parseSolanaPayLink(withAmt(USDC_LINK, a), MAIN).tier.id, id);
  });
  await t("USDC: an amount that is not a tier price is refused (1, 4, 5.01, 8.99, 0.000001)", () => {
    for (const a of ["1", "4", "5.01", "8.99", "0.000001"]) assert.throws(() => C.parseSolanaPayLink(withAmt(USDC_LINK, a), MAIN), /not the price of any product/);
  });
  await t("USDC: a config with no tiers refuses everything", () => assert.throws(() => C.parseSolanaPayLink(USDC_LINK, { ...MAIN, tiers: [] }), /not the price/));
  await t("SOL: a quote near a tier at the live price matches that tier", () => {
    const r = C.matchSolTier(MAIN, 34512000n, SOL_USD);
    assert.strictEqual(r.priceChecked, true); assert.strictEqual(r.tier.id, "token_report");
  });
  await t("SOL: band edges 0.5x and 2x of the smallest tier are accepted; just outside is refused", () => {
    const lam3 = 3 / SOL_USD * 1e9;           // lamports for the 3 USDC tier
    assert.ok(C.matchSolTier(MAIN, BigInt(Math.ceil(lam3 * 0.5)), SOL_USD).priceChecked);
    assert.throws(() => C.matchSolTier(MAIN, BigInt(Math.floor(lam3 * 0.49)), SOL_USD), /does not match any product/);
    const lam12 = 12 / SOL_USD * 1e9;          // largest tier
    assert.ok(C.matchSolTier(MAIN, BigInt(Math.floor(lam12 * 2)), SOL_USD).priceChecked);
    assert.throws(() => C.matchSolTier(MAIN, BigInt(Math.ceil(lam12 * 2.02)), SOL_USD), /does not match any product/);
  });
  await t("SOL: a tiny or oversized SOL amount is refused at the live price", () => {
    assert.throws(() => C.matchSolTier(MAIN, 1000000n, SOL_USD), /does not match/);      // 0.001 SOL ~ $0.09
    assert.throws(() => C.matchSolTier(MAIN, 400000000n, SOL_USD), /does not match/);    // 0.4 SOL ~ $35
  });
  await t("SOL: no live price -> cap only (priceChecked false), cap still enforced", () => {
    for (const p of [null, undefined, NaN, 0, -1]) assert.strictEqual(C.matchSolTier(MAIN, 1000000n, p).priceChecked, false);
    assert.throws(() => C.matchSolTier(MAIN, 500000001n, null), /above the largest order/);
  });
  await t("SOL: build refuses without a price/band check result", () =>
    rejects(Promise.resolve().then(() => C.buildPaymentMessage({ payer: PAYER, req: C.parseSolanaPayLink(SOL_LINK, MAIN), cfg: MAIN, recentBlockhash: BH })), /not been checked/));
  await t("SOL: build re-checks the band (a solCheck at another price can't smuggle an amount)", () => {
    const r = C.parseSolanaPayLink(withAmt(SOL_LINK, "0.4"), MAIN);
    return rejects(Promise.resolve().then(() => C.buildPaymentMessage({ payer: PAYER, req: r, cfg: MAIN, recentBlockhash: BH, solCheck: { priceChecked: true, solUsd: SOL_USD } })), /does not match/);
  });
  await t("solUsdFromVaults reads Raydium vault balances and rejects junk", () => {
    const v = (x) => ({ value: { uiAmountString: String(x) } });
    assert.strictEqual(C.solUsdFromVaults(v(1000), v(87000)), 87);
    assert.strictEqual(C.solUsdFromVaults(v(0), v(87000)), null);
    assert.strictEqual(C.solUsdFromVaults(null, v(1)), null);
    const acct = (x) => ({ data: { parsed: { info: { tokenAmount: { amount: "0", uiAmountString: String(x) } } } } });
    assert.strictEqual(C.solUsdFromVaults(acct(2000), acct(174000)), 87);   // getMultipleAccounts jsonParsed shape
  });

  // ---- building + allowlist ----
  const solReq = C.parseSolanaPayLink(SOL_LINK, MAIN), usdcReq = C.parseSolanaPayLink(USDC_LINK, MAIN);
  const solCtx = { payer: PAYER, req: solReq, cfg: MAIN, recentBlockhash: BH, recipientAtaExists: true, solCheck: C.matchSolTier(MAIN, solReq.amountAtomic, SOL_USD) };
  const usdcCtx = { ...solCtx, req: usdcReq };
  await t("builds a SOL transfer: memo + SystemProgram.transfer, reference read-only", async () => {
    const m = await C.buildPaymentMessage(solCtx), d = C.decodeMessage(m);
    assert.strictEqual(d.header.numRequiredSignatures, 1); assert.strictEqual(d.keys[0], PAYER);
    assert.deepStrictEqual(d.instructions.map(i => i.programId), [C.PROGRAMS.MEMO, C.PROGRAMS.SYSTEM]);
    const tr = d.instructions[1];
    assert.strictEqual(tr.accounts[1].pubkey, C.SALES_SOL); assert.strictEqual(tr.accounts[2].pubkey, REF);
    assert.strictEqual(tr.accounts[2].isSigner, false); assert.strictEqual(tr.accounts[2].isWritable, false);
  });
  await t("builds a USDC transferChecked to the Sales ATA (no create when it exists)", async () => {
    const m = await C.buildPaymentMessage(usdcCtx), d = C.decodeMessage(m);
    assert.deepStrictEqual(d.instructions.map(i => i.programId), [C.PROGRAMS.MEMO, C.PROGRAMS.TOKEN]);
    assert.strictEqual(d.instructions[1].accounts[2].pubkey, await C.associatedTokenAddress(C.SALES_SOL, C.MAINNET_USDC_MINT));
  });
  await t("Sales mainnet USDC ATA matches spl-token CLI (3JQ8mF…MAEZ)", async () =>
    assert.strictEqual(await C.associatedTokenAddress(C.SALES_SOL, C.MAINNET_USDC_MINT), "3JQ8mFBLGhrhdP7xxHfXerxV3ERsDKJpjf8vkxw9MAEZ"));
  await t("adds an idempotent ATA create only when the Sales ATA is missing", async () => {
    const d = C.decodeMessage(await C.buildPaymentMessage({ ...usdcCtx, recipientAtaExists: false }));
    assert.deepStrictEqual(d.instructions.map(i => i.programId), [C.PROGRAMS.ATA, C.PROGRAMS.MEMO, C.PROGRAMS.TOKEN]);
    assert.deepStrictEqual([...d.instructions[0].data], [1]);
  });
  await t("build refuses a req whose recipient is not Sales", () => rejects(Promise.resolve().then(() => C.buildPaymentMessage({ ...solCtx, req: { ...solReq, recipient: OTHER } })), /Sales/));
  await t("build refuses a config whose recipient is not Sales", () => rejects(Promise.resolve().then(() => C.buildPaymentMessage({ ...solCtx, cfg: { ...MAIN, recipient: OTHER } })), /Sales/));

  // Tamper tests: compile hostile messages directly and check the allowlist rejects them.
  const sys = (to, lamports) => ({ programId: C.PROGRAMS.SYSTEM, data: Uint8Array.from([2, 0, 0, 0, ...le(lamports)]),
    keys: [{ pubkey: PAYER, isSigner: true, isWritable: true }, { pubkey: to, isSigner: false, isWritable: true }, { pubkey: REF, isSigner: false, isWritable: false }] });
  const memo = (s) => ({ programId: C.PROGRAMS.MEMO, keys: [], data: new TextEncoder().encode(s) });
  function le(v) { v = BigInt(v); const o = []; for (let i = 0; i < 8; i++) { o.push(Number(v & 255n)); v >>= 8n; } return o; }
  const V = (ixs, ctx = solCtx, payer = PAYER) => C.verifyPaymentMessage(C.compileMessage(payer, ixs, BH), ctx);
  await t("allowlist accepts the honest SOL message", () => V([memo("SWP-ABCD1234"), sys(C.SALES_SOL, 34512000n)]));
  await t("allowlist rejects a transfer to another address", () => rejects(V([memo("SWP-ABCD1234"), sys(OTHER, 34512000n)]), /payer -> Sales/));
  await t("allowlist rejects a different amount", () => rejects(V([memo("SWP-ABCD1234"), sys(C.SALES_SOL, 34512001n)]), /amount/));
  await t("allowlist rejects a wrong memo", () => rejects(V([memo("SWP-OTHER999"), sys(C.SALES_SOL, 34512000n)]), /memo/));
  await t("allowlist rejects a second transfer", () => rejects(V([memo("SWP-ABCD1234"), sys(C.SALES_SOL, 34512000n), sys(C.SALES_SOL, 34512000n)]), /exactly one/));
  await t("allowlist rejects an SPL approve (Token ix 4)", () => rejects(V([memo("SWP-ABCD1234"), sys(C.SALES_SOL, 34512000n),
    { programId: C.PROGRAMS.TOKEN, data: Uint8Array.from([4, ...le(1n)]), keys: [{ pubkey: rnd(), isSigner: false, isWritable: true }, { pubkey: OTHER, isSigner: false, isWritable: false }, { pubkey: PAYER, isSigner: true, isWritable: false }] }]), /unexpected Token/));
  await t("allowlist rejects a USDC approve in a USDC order", () => rejects(V([memo("SWP-ABCD1234"),
    { programId: C.PROGRAMS.TOKEN, data: Uint8Array.from([4, ...le(5000000n)]), keys: [{ pubkey: rnd(), isSigner: false, isWritable: true }, { pubkey: OTHER, isSigner: false, isWritable: false }, { pubkey: PAYER, isSigner: true, isWritable: false }] }], usdcCtx), /transferChecked/));
  await t("allowlist rejects System assign/other ops", () => rejects(V([memo("SWP-ABCD1234"), { ...sys(C.SALES_SOL, 34512000n), data: Uint8Array.from([1, 0, 0, 0, ...le(0n)]) }]), /not a transfer/));
  await t("allowlist rejects an unknown program", () => rejects(V([memo("SWP-ABCD1234"), sys(C.SALES_SOL, 34512000n), { programId: rnd(), keys: [], data: Uint8Array.of(0) }]), /not allowed/));
  await t("allowlist rejects a reference that is writable or missing", async () => {
    const bad = sys(C.SALES_SOL, 34512000n); bad.keys[2] = { pubkey: REF, isSigner: false, isWritable: true };
    await rejects(V([memo("SWP-ABCD1234"), bad]), /reference/);
    const none = sys(C.SALES_SOL, 34512000n); none.keys.pop();
    await rejects(V([memo("SWP-ABCD1234"), none]), /reference/);
  });
  await t("allowlist rejects a second signer", () => { const ix = sys(C.SALES_SOL, 34512000n); ix.keys.push({ pubkey: OTHER, isSigner: true, isWritable: false }); return rejects(V([memo("SWP-ABCD1234"), ix]), /only the buyer/); });
  await t("allowlist rejects a different fee payer", () => rejects(V([memo("SWP-ABCD1234"), sys(C.SALES_SOL, 34512000n)], solCtx, OTHER), /fee payer|payer -> Sales|only the buyer/));
  await t("allowlist rejects an ATA create for another owner", async () => {
    const dst = await C.associatedTokenAddress(OTHER, C.MAINNET_USDC_MINT);
    const ix = { programId: C.PROGRAMS.ATA, data: Uint8Array.of(1), keys: [PAYER, dst, OTHER, C.MAINNET_USDC_MINT, C.PROGRAMS.SYSTEM, C.PROGRAMS.TOKEN].map((p, i) => ({ pubkey: p, isSigner: i === 0, isWritable: i < 2 })) };
    const m = await C.buildPaymentMessage(usdcCtx); const d = C.decodeMessage(m);
    await rejects(C.verifyPaymentMessage(C.compileMessage(PAYER, [ix, memo("SWP-ABCD1234")], BH), usdcCtx), /ATA create|exactly one/);
    assert.ok(d);
  });
  await t("ComputeBudget only allowed on the wallet-returned (post-sign) check", async () => {
    const cb = { programId: "ComputeBudget111111111111111111111111111111", keys: [], data: Uint8Array.from([2, 0, 0, 1, 0]) };
    const m = C.compileMessage(PAYER, [cb, memo("SWP-ABCD1234"), sys(C.SALES_SOL, 34512000n)], BH);
    await rejects(C.verifyPaymentMessage(m, solCtx), /not allowed/);
    await C.verifyPaymentMessage(m, solCtx, { allowComputeBudget: true });
  });

  // ---- EVM (disabled in UI) ----
  const FROM = "0x" + crypto.randomBytes(20).toString("hex");
  await t("EVM native tx goes to Sales only", () => { assert.strictEqual(C.evmNativeTx(FROM, C.SALES_EVM, 1n).to, C.SALES_EVM); assert.throws(() => C.evmNativeTx(FROM, FROM, 1n)); });
  await t("EVM token tx encodes transfer(Sales, amount)", () => { const tx = C.evmTokenTransferTx(FROM, "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", C.SALES_EVM, 5000000n); assert.ok(tx.data.startsWith("0xa9059cbb")); assert.ok(C.verifyEvmTx(tx)); });
  await t("EVM verify rejects approve() and transfers to others", () => {
    assert.throws(() => C.verifyEvmTx({ to: FROM, data: "0x095ea7b3" + "0".repeat(128) }), /not ERC-20 transfer/);
    assert.throws(() => C.verifyEvmTx({ to: FROM, data: "0xa9059cbb" + FROM.slice(2).padStart(64, "0") + "1".padStart(64, "0") }), /Sales/);
    assert.throws(() => C.verifyEvmTx({ to: FROM, data: "0x" }), /Sales/);
  });
  // ---- curve check sanity ----
  await t("isOnCurve: a real ed25519 public key is on the curve; ATAs are not", async () => {
    const { publicKey } = crypto.generateKeyPairSync("ed25519");
    const raw = publicKey.export({ format: "der", type: "spki" }).subarray(-32);
    assert.strictEqual(C.isOnCurve(raw), true);
    assert.strictEqual(C.isOnCurve(C.b58decode("3JQ8mFBLGhrhdP7xxHfXerxV3ERsDKJpjf8vkxw9MAEZ")), false);
  });
  console.log(`\n${n} passed` + (process.exitCode ? ", SOME FAILED" : ", all passed"));
})();
