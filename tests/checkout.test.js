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
  let html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
  // audit-10 P1-2: the shared site footer carries hello@ in its Follow column; the page itself names support@ only.
  const foot0 = html.slice(html.indexOf('<footer class="site-footer"'));
  // r4 CONTENT-AUDIT: footer labels are "Support:" and "General:".
  assert.ok(foot0.includes('<p class="footer-note">General: <a href="mailto:hello@solwhalelabs.com">hello@solwhalelabs.com</a></p>'), "footer email line");
  html = html.replace('<p class="footer-note">General: <a href="mailto:hello@solwhalelabs.com">hello@solwhalelabs.com</a></p>', "");
  for (const bad of [/email your order/i, /order email/i, /email to order/i, /reply to the order/i, /hello@solwhalelabs\.com/, /<form id="order-form"/])
    assert.ok(!bad.test(html), String(bad));
  const mails = html.match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}/g) || [];
  assert.ok(mails.every((m) => m === "support@solwhalelabs.com"), mails.join(","));
  const lines = html.split("\n").filter((l) => l.includes("support@solwhalelabs.com"));
  assert.ok(lines.length >= 1, "support@ is present");
  for (const l of lines) {
    const inLd = l.includes("application/ld+json") || l.includes('"email":"support@solwhalelabs.com"');
    const inRefund = l.replace(/<[^>]+>/g, "").includes("Refund requests are reviewed case by case at support@solwhalelabs.com");   // the approved refund line (tags removed: the address is a mailto link)
    assert.ok(inLd || inRefund || l.includes("Questions?") || l.includes('<p class="footer-note">Support: '), "support@ only in a 'Questions?' line, the approved refund line or JSON-LD: " + l.slice(0, 120));
  }
  assert.ok(!/\bpublic\b/i.test(html.replace(/public_api/g, "")), "no 'public' wording");
  assert.ok(!/Token Safety/i.test(html));
  assert.ok(!/confirm the credits|email us|email your order|5 report credits/i.test(html), "no credit redemption or email-order steps");
  const nfa = [...html.matchAll(/not financial advice/ig)];
  assert.equal(nfa.length, 1, "NFA only once, got " + nfa.length);
  // Phase A shared footer: the one 'Not financial advice.' sits in the site footer.
  const foot = html.slice(html.indexOf('<footer class="site-footer"'));
  assert.ok(/Not financial advice\./.test(foot), "NFA is in the footer");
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
  // r4 CONTENT-AUDIT P1-17 (copy only): the USDC-only line no longer mentions SOL.
  assert.ok(!form.includes("SOL checkout is not available"));
  assert.ok(form.includes('"Pay in USDC on Solana."'));
});

t("static HTML keeps the form fields and IDs the order JS uses", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
  assert.ok(/id="swl-checkout"/.test(html) && /data-mode="watch"/.test(html), "swl-checkout mount");
  assert.ok(/data-api="https:\/\/api\.solwhalelabs\.com"/.test(html), "production API host on the mount");
  const ids = [
    "swl-checkout", "tiers", "product-headline", "product-summary",
    "status-form", "s-id", "s-msg", "s-out",
    "wallet-pay", "wp-link", "wp-order", "wp-o-id", "wp-o-amount",
    "wp-o-tier", "wp-o-to", "wp-o-ref", "wp-o-solnote", "wp-connect", "wp-connected",
    "wp-wname", "wp-addr", "wp-disconnect", "wp-pay", "wp-pay-amount", "wp-pay-tier",
    "wp-msg", "wp-sent", "wp-picker", "wp-picker-title", "wp-close", "wp-wallets", "wp-none"
  ];
  for (const id of ids) assert.ok(html.includes('id="' + id + '"'), "missing #" + id);
  // Scripts the page loads, in an order the live checkout needs.
  for (const src of ["assets/wallet-pay-core.js", "assets/wallet-pay.js", "assets/order-form.js", "app.js", "qrcode.js"])
    assert.ok(html.includes(src), src);
  assert.ok(!/<form id="order-form"/.test(html), "old email-order form must stay gone");
  assert.ok(!html.replace(/SolWhale Watch/g, "").includes("Whale Watch"), "no bare 'Whale Watch'");
  assert.ok(!/Five report credits|Report credits/.test(html), "credit pack is not offered on the page");
});



console.log(n + " checkout tests passed");

// ---- Turnstile (bot check) ----
const vm = require("vm");
const TS_SRC = fs.readFileSync(path.join(__dirname, "..", "assets", "turnstile.js"), "utf8");
function tsEnv(config, { blockScript = false } = {}) {
  const head = { children: [], appendChild(s) { this.children.push(s); setImmediate(() => { if (blockScript) s.onerror(); else { win.turnstile = fake; s.onload(); } }); } };
  const calls = { render: [], reset: [], fetch: [] };
  const fake = { render(box, o) { calls.render.push(o); return "w" + calls.render.length; }, reset(id) { calls.reset.push(id); } };
  const win = {};
  const ctx = { window: win, document: { head, createElement: () => ({}) }, Promise, setImmediate,
    fetch: async (u) => { calls.fetch.push(u); return { json: async () => config }; } };
  vm.runInNewContext(TS_SRC, ctx);
  const tokenInput = { value: "" };
  const f = { querySelector: (q) => (q.includes("cf-turnstile-response") ? tokenInput : null) };
  const box = { hidden: true, closest: (q) => (q === "form" ? f : null) };
  return { T: win.SWLTurnstile, head, calls, box, f, tokenInput };
}
(async () => {
  const run = async (name, fn) => { try { await fn(); n++; console.log("ok   " + name); } catch (e) { console.log("FAIL " + name + ": " + e.message); process.exitCode = 1; } };
  const KEY = "0x4AAAAAAATESTKEYONLY";
  await run("turnstile: the shipped config has the live public site key, and it mounts the widget", async () => {
    assert.strictEqual(SHIPPED.turnstile_sitekey, "0x4AAAAAAGXrz6JsAL2CJ2zI");
    const e = tsEnv(SHIPPED);
    assert.strictEqual(await e.T.mount(e.box), true);
    assert.strictEqual(e.calls.render[0].sitekey, "0x4AAAAAAGXrz6JsAL2CJ2zI");
    const p = tsEnv({ turnstile_sitekey: "REPLACE_WITH_TURNSTILE_SITEKEY" });
    assert.strictEqual(await p.T.mount(p.box), false, "the placeholder still loads nothing");
    assert.strictEqual(p.head.children.length, 0); assert.strictEqual(p.box.hidden, true);
  });
  await run("turnstile: a real key loads Cloudflare's script once, renders the widget and waits for a token", async () => {
    const e = tsEnv({ turnstile_sitekey: KEY });
    assert.strictEqual(await e.T.mount(e.box), true);
    assert.strictEqual(e.head.children.length, 1);
    assert.ok(e.head.children[0].src.startsWith("https://challenges.cloudflare.com/turnstile/v0/api.js"));
    assert.strictEqual(e.calls.render[0].sitekey, KEY); assert.strictEqual(e.box.hidden, false);
    assert.strictEqual(e.T.pending(e.f), true, "no token yet: the form must wait");
    e.tokenInput.value = "tok"; assert.strictEqual(e.T.pending(e.f), false);
    e.T.resetAll(); assert.deepStrictEqual(e.calls.reset, ["w1"]);
  });
  await run("turnstile: a second form reuses the loaded script", async () => {
    const e = tsEnv({ turnstile_sitekey: KEY });
    await e.T.mount(e.box); await e.T.mount({ hidden: true, closest: () => null });
    assert.strictEqual(e.head.children.length, 1); assert.strictEqual(e.calls.render.length, 2);
  });
  await run("turnstile: a blocked script or bad config never breaks the page", async () => {
    let e = tsEnv({ turnstile_sitekey: KEY }, { blockScript: true });
    assert.strictEqual(await e.T.mount(e.box), false); assert.strictEqual(e.T.pending(e.f), false);
    e = tsEnv({ turnstile_sitekey: "<script>" }); assert.strictEqual(await e.T.mount(e.box), false);
    e = tsEnv(null); assert.strictEqual(await e.T.mount(e.box), false);
    e.T.resetAll();
  });
  await run("turnstile: Cloudflare's 1x/2x/3x test keys work for local tests; look-alikes and the placeholder do not", async () => {
    const e = tsEnv({ turnstile_sitekey: "1x00000000000000000000AA" }); assert.strictEqual(await e.T.mount(e.box), true);
    for (const bad of ["REPLACE_WITH_TURNSTILE_SITEKEY", "0x", "4x00000000000000000000AA", "0xshort", ""]) {
      const x = tsEnv({ turnstile_sitekey: bad }); assert.strictEqual(await x.T.mount(x.box), false, bad);
    }
  });
  await run("turnstile: CSP allows Cloudflare for scripts and frames only, keeps the JSON-LD hash, and the script loads before order-form.js", () => {
    const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
    const csp = /Content-Security-Policy" content="([^"]+)"/.exec(html)[1];
    const ld = /<script type="application\/ld\+json">(.*?)<\/script>/s.exec(html);
    assert.ok(ld, "JSON-LD present");
    const hash = "sha256-" + require("crypto").createHash("sha256").update(ld[1]).digest("base64");
    assert.ok(csp.includes("'" + hash + "'"), "CSP script-src hashes the JSON-LD");
    assert.ok(/script-src 'self'/.test(csp) && /script-src[^;]*https:\/\/challenges\.cloudflare\.com;/.test(csp), csp);
    assert.ok(/frame-src https:\/\/challenges\.cloudflare\.com;/.test(csp), csp);
    assert.ok(!/unsafe-inline|unsafe-eval|script-src[^;]*\*/.test(csp), csp);
    assert.ok(html.indexOf('<script src="assets/turnstile.js">') > 0 && html.indexOf('<script src="assets/turnstile.js">') < html.indexOf('<script src="assets/order-form.js">'));
  });
  await run("turnstile: the order form sends the token, waits for it, and resets after every request", () => {
    const js = fs.readFileSync(path.join(__dirname, "..", "assets", "order-form.js"), "utf8");
    assert.ok(js.includes("turnstile_token: turnstileToken(form)"));
    assert.ok(js.includes("SWLTurnstile.mount(tbox)") && js.includes("SWLTurnstile.pending(form)"));
    assert.ok(/resetCheck\(\); return res/.test(js) && /resetCheck\(\); throw err/.test(js), "single-use token reset");
    assert.ok(!js.includes("data-turnstile-sitekey"), "site key comes from config.json only");
    assert.ok(!/secret\s*[:=]/i.test(fs.readFileSync(path.join(__dirname, "..", "assets", "turnstile.js"), "utf8")), "no secret handled in the browser");
  });

  // ---- Base (EVM) USDC option ----
  const OF_SRC = fs.readFileSync(path.join(__dirname, "..", "assets", "order-form.js"), "utf8");
  const SWL = (() => {
    const win = { SWLPayCore: undefined }, mountStub = { getAttribute: () => null };
    vm.runInNewContext(OF_SRC, { window: win, document: { getElementById: (id) => (id === "swl-checkout" ? mountStub : null), createElement: () => ({}), addEventListener() {} }, fetch: async () => ({}) });
    return win.SWLOrder;
  })();
  const SALES_EVM = "0x672791c02ff009e8ba37A4C59ed9E2e0F67D201d", USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
  const evmReply = (over = {}) => ({ order_id: "SWP-AB12CD34", chain: "base", chain_id: 8453, currency: "USDC", recipient: SALES_EVM, token: USDC_BASE,
    amount_atomic: "5003417", amount: "5.003417", payer: null, product: { id: "wallet_report", name: "Wallet intelligence report", usdc: "5.00" }, ...over });
  await run("base: the shipped config keeps the Base option off and names only the approved values", async () => {
    assert.strictEqual(SHIPPED.evm.enabled, false);
    assert.strictEqual(SHIPPED.evm.recipient, SALES_EVM); assert.strictEqual(SHIPPED.evm.usdc, USDC_BASE);
    assert.strictEqual(SHIPPED.evm.chain, "base"); assert.strictEqual(SHIPPED.evm.chain_id, 8453);
    assert.ok(OF_SRC.includes("ev.enabled === true"), "the form only offers Base when the config turns it on");
  });
  await run("base: the page refuses a reply with another recipient, token, chain, amount or payer", async () => {
    const price = SWL.priceAtomic("5.00"); assert.strictEqual(price, 5000000);
    assert.ok(SWL.checkEvmResponse(evmReply(), price, ""));
    assert.ok(SWL.checkEvmResponse(evmReply({ recipient: SALES_EVM.toLowerCase(), payer: "0xabc0000000000000000000000000000000000001" }), price, "0xABC0000000000000000000000000000000000001"));
    for (const bad of [{ recipient: "0x" + "3".repeat(40) }, { token: "0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA" }, { chain: "ethereum" }, { chain_id: 1 },
      { currency: "SOL" }, { amount_atomic: "5000000", amount: "5" }, { amount_atomic: "5010000", amount: "5.01" }, { amount: "5.003418" },
      { amount_atomic: "abc" }, { order_id: "bad" }, { payer: "0x" + "1".repeat(40) }])
      assert.throws(() => SWL.checkEvmResponse(evmReply(bad), price, ""), /bad/, JSON.stringify(bad));
    assert.throws(() => SWL.checkEvmResponse(evmReply({ payer: "0x" + "1".repeat(40) }), price, "0x" + "2".repeat(40)), /bad payer/);
    assert.throws(() => SWL.checkEvmResponse(null, price, ""), /bad/);
  });
  await run("solana link: repeated, unknown or non-decimal fields are refused; the wallet links are set only after the check", async () => {
    const MEMO = "SWP-B4SM1JZ8";
    const reply = (u, over = {}) => ({ order_id: MEMO, memo: MEMO, recipient: C.SALES_SOL, currency: "USDC", spl_token: C.MAINNET_USDC_MINT,
      amount: "5", reference: REF, solana_pay_url: u, ...over });
    const good = link("5", true);
    assert.ok(SWL.checkResponse(reply(good)), "a good USDC link passes");
    assert.ok(SWL.checkResponse(reply(link("0.05", false), { currency: "SOL", spl_token: undefined, amount: "0.05" })), "a good SOL link passes");
    const cases = {
      "repeated amount (wallets read the first)": good.replace("amount=5", "amount=500") + "&amount=5",
      "repeated spl-token": good + "&spl-token=" + C.MAINNET_USDC_MINT,
      "exponent amount 5e0": good.replace("amount=5", "amount=5e0"),
      "unknown extra field": good + "&redirect=https%3A%2F%2Fexample.com",
      "key without value": good + "&amount",
    };
    for (const [name, u] of Object.entries(cases)) assert.throws(() => SWL.checkResponse(reply(u)), /bad link/, name);
    const show = OF_SRC.slice(OF_SRC.indexOf("function showQR"), OF_SRC.indexOf("function expiry"));
    assert.ok(show.indexOf('removeAttribute("href")') < show.indexOf("spLoad.then"), "links cleared before the async check");
    assert.ok(show.lastIndexOf("setLinks();") > show.indexOf('cmp === "differs"'), "links set only after the compare passes");
    assert.ok(!/\$\("oc-mlink"\)\.href = o\.solana_pay_url/.test(OF_SRC), "no early one-tap href");
  });
  await run("base: the wallet link is built from the checked constants and the card uses text, not HTML from the reply", async () => {
    assert.ok(OF_SRC.includes('"ethereum:" + o.token + "@" + BASE_CHAIN_ID + "/transfer?address=" + o.recipient'));
    const fn = OF_SRC.slice(OF_SRC.indexOf("function renderEvm"), OF_SRC.indexOf("function render(cfg)"));
    assert.ok(!/innerHTML\s*=\s*[^q]/.test(fn.replace("q.innerHTML = qr.createSvgTag", "")), "no innerHTML with reply data");
    assert.ok(fn.includes("chain: \"base\", tx: v"));
    assert.ok(!/localStorage|sessionStorage|document\.cookie/.test(fn));
  });
  console.log(n + " checkout tests passed in total (incl. Turnstile)");
})();

