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
    assert.ok(!/>Guides</.test(html), f + " has no Guides link");
  }
  const idx = read("index.html");
  assert.ok(idx.includes('<span class="kicker">SolWhale reports</span>'));
  assert.ok(idx.includes(">Get a SolWhale report</h1>"));
  assert.ok(idx.includes("<h2>Three ways to order</h2>"));
  assert.strictEqual(JSON.parse(read("config.json")).product.headline, "Get a SolWhale report");
});

test("What a report contains ends with Order a report / See sample reports", () => {
  const idx = read("index.html");
  const s = idx.indexOf('<section id="sample"'), e = idx.indexOf("</section>", s);
  const sec = idx.slice(s, e);
  assert.ok(sec.includes('<a class="btn btn-primary" href="#how-to-pay">Order a report</a> <a class="btn btn-secondary" href="/solwhale-watch-pay/samples/">See sample reports</a>'));
});
