// Tests for the online checkout pieces. Run: node tests/checkout.test.js (Node 20+). No dependencies.
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const C = require("../assets/wallet-pay-core.js");

const SHIPPED = require("../config.json");
const REF = C.b58encode(crypto.randomBytes(32));
const WATCH = { cluster: "mainnet-beta", recipient: C.SALES_SOL, usdc_mint: C.MAINNET_USDC_MINT, tiers: SHIPPED.tiers };
const CC = { ...WATCH, caps: { USDC: "5000.00", SOL: "100" },
  tiers: [{ id: "cc_quick", name: "Contract Check Quick", prices: { USDC: "49.00" } }, { id: "cc_standard", name: "Contract Check Standard", prices: { USDC: "149.00" } }] };
// Same shape as the order service's solana_pay_url (label, message, memo = order ID).
const link = (amount, spl) => `solana:${C.SALES_SOL}?amount=${amount}` + (spl ? `&spl-token=${C.MAINNET_USDC_MINT}` : "") +
  `&reference=${REF}&label=SolWhale%20Labs&message=Wallet%20intelligence%20report&memo=SWP-B4SM1JZ8`;
let n = 0;
function t(name, fn) { try { fn(); n++; console.log("ok   " + name); } catch (e) { console.log("FAIL " + name + ": " + e.message); process.exitCode = 1; } }

t("order-service link parses with this page's prices", () => {
  const r = C.parseSolanaPayLink(link("5", true), WATCH);
  assert.strictEqual(r.tier.id, "wallet_report"); assert.strictEqual(r.orderId, "SWP-B4SM1JZ8"); assert.strictEqual(r.reference, REF);
});
t("Watch page keeps its 12 USDC / 0.5 SOL caps", () => {
  assert.strictEqual(C.capFor("USDC", WATCH), 12000000n); assert.strictEqual(C.capFor("SOL", WATCH), 500000000n);
  assert.throws(() => C.parseSolanaPayLink(link("49", true), WATCH), /above the largest order/);
  assert.throws(() => C.parseSolanaPayLink(link("0.6", false), WATCH), /above the largest order/);
});
t("a page config can raise caps, never above the hard ceilings", () => {
  assert.strictEqual(C.capFor("USDC", CC), 5000000000n); assert.strictEqual(C.capFor("SOL", CC), 100000000000n);
  assert.strictEqual(C.capFor("USDC", { caps: { USDC: "999999" } }), C.HARD_MAX_USDC_ATOMIC);
  assert.strictEqual(C.capFor("SOL", { caps: { SOL: "1e9" } }), C.MAX_SOL_LAMPORTS);     // unparsable: default
});
t("Contract Check prices match only on the Contract Check config", () => {
  assert.strictEqual(C.parseSolanaPayLink(link("149", true), CC).tier.id, "cc_standard");
  assert.throws(() => C.parseSolanaPayLink(link("150", true), CC), /not the price of any product/);
  assert.throws(() => C.parseSolanaPayLink(link("5000.01", true), { ...CC, tiers: [{ id: "x", name: "x", prices: { USDC: "5000.01" } }] }), /above the largest order/);
});
t("every Watch product carries its own refund_terms", () => {
  for (const tier of SHIPPED.tiers) assert.ok(Array.isArray(tier.refund_terms) && tier.refund_terms.length > 0, tier.id);
});
t("checkout script: email never in the link; card slot hidden; no storage", () => {
  const js = fs.readFileSync(path.join(__dirname, "..", "assets", "order-form.js"), "utf8");
  assert.ok(/u\.indexOf\("@"\) >= 0\) throw/.test(js), "refuses a link carrying an email");
  assert.ok(js.includes('data-slot="hosted-card-checkout" hidden'), "card slot present and hidden");
  assert.ok(!/localStorage|sessionStorage|document\.cookie|indexedDB/.test(js), "no storage");
  assert.ok(js.includes('"https://api.solwhalelabs.com"'), "production API host");
  assert.ok(!/coming soon/i.test(js));
});
t("v4 page: no email-order steps; email only as 'Questions? support@'", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
  for (const bad of [/email your order/i, /order email/i, /email to order/i, /reply to the order/i, /hello@solwhalelabs\.com/, /<form id="order-form"/])
    assert.ok(!bad.test(html), String(bad));
  const mails = html.match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}/g) || [];
  assert.ok(mails.every((m) => m === "support@solwhalelabs.com"), mails.join(","));
  const lines = html.split("\n").filter((l) => l.includes("support@solwhalelabs.com"));
  assert.ok(lines.length >= 1 && lines.every((l) => l.includes("Questions?")), "support@ only in a 'Questions?' line");
  assert.ok(!/\bpublic\b/i.test(html.replace(/public_api/g, "")), "no 'public' wording");
  assert.ok(!/Token Safety/i.test(html));
  assert.ok(!/confirm the credits|email us|email your order|5 report credits/i.test(html), "no credit redemption or email-order steps");
  const nfa = [...html.matchAll(/not financial advice/ig)];
  assert.equal(nfa.length, 1, "NFA only once, got " + nfa.length);
  assert.ok(/<p class="nfa">Not financial advice\.<\/p>/.test(html), "NFA is the footer line");
});
t("checkout offers USDC only; no selectable SOL option", () => {
  const html = fs.readFileSync(path.join(__dirname, "../index.html"), "utf8");
  const form = fs.readFileSync(path.join(__dirname, "../assets/order-form.js"), "utf8");
  assert.ok(html.includes("Pay in USDC"));
  assert.ok(!html.includes("USDC or SOL"));
  assert.ok(!html.includes("Pay in USDC or SOL"));
  assert.ok(form.includes("Pay in USDC"));
  assert.ok(form.includes('hid.value = "USDC"') || form.includes('value = "USDC"'));
  assert.ok(!form.includes('["USDC", "SOL"]'));
  assert.ok(!/r\.value = c.*SOL|value: "SOL"|value="SOL"/.test(form));
  assert.ok(form.includes('var c = "USDC"'));
  assert.ok(form.includes("SOL checkout is not available right now"));
});

console.log(n + " checkout tests passed");
