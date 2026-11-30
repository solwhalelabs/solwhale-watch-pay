// R1 (relaunch): SolWhale reports naming, shared header, next step after "What a report contains".
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const read = (p) => fs.readFileSync(path.join(__dirname, "..", p), "utf8");

test("pages say SolWhale reports, never SolWhale Watch report(s)", () => {
  for (const f of ["index.html", "samples/index.html", "samples/token-4k3Dyjzv.html", "samples/wallet-DWo8SNtd.html", "samples/whale-report-2026-11-28.html"]) {
    const html = read(f);
    assert.ok(!/SolWhale Watch report/.test(html), f);
    assert.ok(!/Three ways to use SolWhale Watch/.test(html), f);
    assert.ok(html.includes("<!-- swl:header:start -->") && html.includes("nav-group"), f + " has the grouped header");
    assert.ok(html.includes('href="/guides/">Guides<'), f + " links Guides (r4 CONTENT-AUDIT P1-10: under Resources)");
  }
  const idx = read("index.html");
  assert.ok(idx.includes('<span class="kicker">SolWhale reports</span>'));
  assert.ok(idx.includes(">Get a SolWhale report</h1>"));
  assert.ok(idx.includes("<h2>Choose a report</h2>"));   // CONTENT-AUDIT P1-4
  assert.strictEqual(JSON.parse(read("config.json")).product.headline, "Get a SolWhale report");
});

test("audit-10 P1-8: order page is cards, form, then collapsed FAQ; report contents live on samples/", () => {
  const idx = read("index.html");
  const at = (k) => { const i = idx.indexOf(k); assert.ok(i > 0, k); return i; };
  assert.ok(at('id="products"') < at('id="swl-checkout"') && at('id="swl-checkout"') < at('id="faq"'), "cards, form, FAQ");
  assert.ok(!idx.includes('id="sample"') && !idx.includes("What a report contains</h2>"));
  const main = idx.slice(idx.indexOf('<main id="main">'), idx.indexOf("</main>"));
  assert.ok(!main.includes("EswD7Fen"), "receiving address only appears in the checkout at the payment step");
  for (const jargon of ["Markdown", "PnL", "stable peg", "heuristic", "finalized blocks", "SOL checkout is not available"])
    assert.ok(!main.includes(jargon), jargon);
  assert.ok(main.includes("Your report arrives by email, ready to read on your phone."));
  // Safety audit-10 nit: the heading matches the form's own "Step 1 of 2 / Step 2 of 2"; delivery is a plain line after the list.
  assert.ok(main.includes("<h2>Order in two steps</h2>") && !main.includes("three steps"));
  const ol = main.slice(main.indexOf('<ol class="compact pay-steps-compact">'), main.indexOf("</ol>", main.indexOf('<ol class="compact pay-steps-compact">')));
  assert.strictEqual((ol.match(/<li>/g) || []).length, 2);
  assert.ok(read("assets/order-form.js").includes("Step 2 of 2") && !read("assets/order-form.js").includes("of 3"));
  assert.ok(main.includes('</ol>\n      <p class="muted small">Then your report comes by email. Keep the order ID this page shows.</p>'));
  const faq = main.slice(main.indexOf('id="faq"'));
  assert.strictEqual((faq.match(/<details>/g) || []).length, (faq.match(/<summary>/g) || []).length);
  assert.ok(!/<details open/.test(main), "FAQ collapsed");
  const sam = read("samples/index.html");
  assert.ok(sam.includes('<h2 id="contents-title">What a report contains</h2>'));
  assert.ok(idx.includes('href="/solwhale-watch-pay/samples/#contents"'));
  for (const f of ["samples/index.html", "samples/token-4k3Dyjzv.html", "samples/wallet-DWo8SNtd.html", "samples/whale-report-2026-11-28.html"])
    assert.ok(!/demonstration/i.test(read(f)), f + " has no demonstration line");
  for (const f of ["samples/token-4k3Dyjzv.html", "samples/wallet-DWo8SNtd.html", "samples/whale-report-2026-11-28.html"])
    assert.ok(/<p class="report-banner">Sample report\. Data as of /.test(read(f)), f + " Sample report tag");
});

test("audit-10 meta: social tags and per-page share image on every page", () => {
  for (const f of ["index.html", "samples/index.html", "samples/token-4k3Dyjzv.html", "samples/wallet-DWo8SNtd.html", "samples/whale-report-2026-11-28.html"]) {
    const html = read(f);
    assert.ok(html.includes('<meta name="twitter:site" content="@solwhalelabs">'), f);
    assert.ok(html.includes('<meta name="twitter:creator" content="@solwhalelabs">'), f);
    assert.ok(/<meta property="og:image" content="https:\/\/solwhalelabs\.com\/assets\/og\/(order|reports)\.png">/.test(html), f);
    assert.ok(/<meta name="twitter:image:alt" content="[^"]{20,}">/.test(html), f);
    assert.ok(html.includes("https://www.reddit.com/user/SolWhaleLabs/"), f);
    const title = /<title>([^<]+)<\/title>/.exec(html)[1];
    assert.ok(title.length <= 62, f + " title " + title.length);
  }
});

test("r5 (REPORT-r4 P2-9, CEO 6): wallet sample in plain words, whale data note, YouTube in the footer", () => {
  const w = read("samples/wallet-DWo8SNtd.html");
  assert.ok(w.includes("<title>Wallet report: DWo8SN..QvYS1S | SolWhale Labs</title>"));
  assert.ok(w.includes("gain or loss on simple stablecoin swaps"));
  assert.ok(!/PnL|Wallet intelligence/.test(w));
  const s = read("samples/index.html");
  assert.ok(s.includes("This one-off sample also used open market data (GeckoTerminal, CoinGecko); paid whale alerts read Solana only."));
  for (const f of ["index.html", "samples/index.html", "samples/token-4k3Dyjzv.html", "samples/wallet-DWo8SNtd.html", "samples/whale-report-2026-11-28.html"])
    assert.ok(read(f).includes('<a href="https://www.youtube.com/@solwhalelabs" rel="noopener noreferrer">YouTube</a>'), f);
});

test("r6 (REPORT-r5 P2-5): Token report card says 'Usually the same day.', like home and /reports/", () => {
  const h = read("index.html");
  assert.ok(h.includes("its age and their recent big moves. Usually the same day.</p>"));
  assert.ok(!h.includes("Usually within 12 hours"));
});

test("r9 (CEO 09:24): X handle is @solwhalelabs everywhere; the old handle is gone", () => {
  const old = "sks" + "1578";
  for (const f of ["index.html", "samples/index.html", "samples/token-4k3Dyjzv.html", "samples/wallet-DWo8SNtd.html", "samples/whale-report-2026-11-28.html"]) {
    const html = read(f);
    assert.ok(!html.includes(old), f);
    assert.ok(html.includes('<a href="https://x.com/solwhalelabs" rel="noopener noreferrer">SolWhale Labs on X</a>'), f);
  }
});
