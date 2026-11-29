/*! SolWhale online checkout v1.0.0 (MIT, SolWhale Labs). No CDN. The only third-party code is Cloudflare's
 * Turnstile bot check, loaded by turnstile.js once a site key is set in config.json, and the Solana Pay
 * library (@solana/pay encodeURL + createQR), vendored as assets/solana-pay.js and served from this site.
 *
 * Order online: the page sends the product, the target address and a delivery email to the order
 * service (api.solwhalelabs.com). The service, not this page, sets the order ID, the amount, the
 * Sales recipient and the Solana Pay reference. The delivery email never goes on-chain: the memo
 * carries only the order ID.
 * Payment: the connected-wallet flow in wallet-pay.js (same checks as a pasted link), or the
 * Solana Pay QR / link as the fallback. The page stores nothing (no cookies or storage).
 *
 * Mount: <div id="swl-checkout" data-mode="watch" data-api="https://api.solwhalelabs.com"></div>
 *   data-mode="watch"           Watch products from config.json (this file renders the form)
 *   window.SWLOrder.checkout()  used by contract-check-form.js for its own form
 */
(function () {
  "use strict";
  var mount = document.getElementById("swl-checkout");
  if (!mount) return;
  // Vendored Solana Pay library (assets/solana-pay.js), loaded from the same folder as this script so the
  // Watch page and the Contract Check page both find it. If it does not load, qrcode.js draws the QR.
  var ME = document.currentScript && document.currentScript.src;
  var spLoad = new Promise(function (res) {
    if (window.SWLSolanaPay) return res(window.SWLSolanaPay);
    if (!ME) return res(null);
    var s = document.createElement("script");
    s.src = ME.replace(/[^\/]*$/, "") + "solana-pay.js";
    s.onload = function () { res(window.SWLSolanaPay || null); };
    s.onerror = function () { res(null); };
    document.head.appendChild(s);
  });
  var C = window.SWLPayCore;
  var SALES = "EswD7FenHrwKLHpfNkEXZctd1Luz5yLKEsUjFv1TCA4H";
  var USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";
  var ORDER_ID_RE = /^SWP-[A-Z0-9]{8}$/;
  // Base (EVM) USDC, optional and off until config.json says evm.enabled. Compared lowercase; the page refuses any other values.
  var SALES_EVM = "0x672791c02ff009e8ba37a4c59ed9e2e0f67d201d";
  var BASE_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
  var BASE_CHAIN_ID = 8453, EVM_MAX_UNIQUE = 9999;
  var EVM_ADDR_RE = /^0x[0-9a-fA-F]{40}$/;
  var EMAIL_RE = /^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$/;

  // API base: an https origin from the mount (default api.solwhalelabs.com).
  function apiBase() {
    var def = mount.getAttribute("data-api") || "";
    return /^https:\/\/[a-z0-9.-]+$/.test(def) ? def : "https://api.solwhalelabs.com";
  }

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function txt(node, t) { node.textContent = t == null ? "" : String(t); return node; }
  function msg(node, t, kind) { node.textContent = t || ""; node.className = "msg" + (kind === "err" ? " err" : kind === "ok" ? " ok" : ""); }
  function isPubkey(s) {
    if (typeof s !== "string" || !/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(s)) return false;
    try { return C && C.isPubkey ? C.isPubkey(s) : true; } catch (e) { return false; }
  }
  function post(path, body) {
    return fetch(apiBase() + path, { method: "POST", credentials: "omit", mode: "cors",
      headers: { "content-type": "application/json" }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, status: r.status, body: j || {} }; }); })
      .then(function (res) { resetCheck(); return res; }, function (err) { resetCheck(); throw err; });
  }
  function resetCheck() { if (window.SWLTurnstile) window.SWLTurnstile.resetAll(); }   // a Turnstile token works once
  function fail(r) {
    if (r && r.badAnswer) return "The order service sent an unexpected answer. Nothing was charged. Please try again.";
    if (r && r.body && typeof r.body.message === "string" && r.body.message.length < 300) return r.body.message;
    return "Could not reach the order service. Nothing was charged. Please try again.";
  }
  // One random ID per page load, sent with every order request from this page. A retry or a second
  // click sends the same ID, so the order service can recognise the repeat (it ignores unknown fields today).
  var CLIENT_NONCE = (function () {
    var b = new Uint8Array(16);
    try { (window.crypto || window.msCrypto).getRandomValues(b); } catch (e) { for (var i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256); }
    var h = ""; for (var j = 0; j < 16; j++) h += (b[j] < 16 ? "0" : "") + b[j].toString(16);
    return h;
  })();
  function turnstileToken(form) {
    var i = form.querySelector('input[name="cf-turnstile-response"]');
    return i ? i.value : undefined;
  }

  // Checks the service's payment request before showing it (defence in depth; wallet-pay.js
  // re-checks the link against this page's prices and caps before any payment).
  function bad(t) { var e = new Error(t); e.badAnswer = true; return e; }
  function checkResponse(o) {
    if (!o || !ORDER_ID_RE.test(o.order_id || "") || o.memo !== o.order_id) throw bad("bad order");
    if (o.recipient !== SALES) throw bad("bad recipient");
    if (o.currency === "USDC" && o.spl_token !== USDC_MINT) throw bad("bad token");
    if (o.currency !== "USDC" && o.currency !== "SOL") throw bad("bad currency");
    var u = String(o.solana_pay_url || "");
    if (u.indexOf("solana:" + SALES + "?") !== 0 || u.indexOf("memo=" + o.order_id) < 0) throw bad("bad link");
    if (u.indexOf("@") >= 0) throw bad("bad link");
    // The link itself must carry this order's amount, token and reference (the QR and buttons use it unchanged).
    // Wallets read the FIRST copy of a key: refuse repeated or unknown keys, and require a plain decimal amount.
    var qs = {}, ALLOWED = { amount: 1, "spl-token": 1, reference: 1, label: 1, message: 1, memo: 1 };
    u.slice(u.indexOf("?") + 1).split("&").forEach(function (kv) { var j = kv.indexOf("="), k = j > 0 ? kv.slice(0, j) : kv; if (!ALLOWED[k] || Object.prototype.hasOwnProperty.call(qs, k)) throw bad("bad link"); qs[k] = decodeURIComponent(kv.slice(j + 1).replace(/\+/g, "%20")); });
    if (!/^\d+(\.\d+)?$/.test(qs.amount || "")) throw bad("bad link");
    if (qs.memo !== o.order_id || (qs.reference || null) !== (o.reference || null) || Number(qs.amount) !== Number(o.amount)) throw bad("bad link");
    if (o.currency === "USDC" ? qs["spl-token"] !== USDC_MINT : qs["spl-token"] !== undefined) throw bad("bad link");
    return o;
  }

  // Base order reply: recipient, token contract, chain and amount must match the constants above before anything is shown.
  // priceAtomic: this product's list price in micro-USDC (BigInt-free: numbers stay far below 2^53).
  function checkEvmResponse(o, priceAtomic, payer) {
    if (!o || !ORDER_ID_RE.test(o.order_id || "") || o.chain !== "base" || o.chain_id !== BASE_CHAIN_ID) throw bad("bad order");
    if (String(o.recipient).toLowerCase() !== SALES_EVM) throw bad("bad recipient");
    if (String(o.token).toLowerCase() !== BASE_USDC || o.currency !== "USDC") throw bad("bad token");
    if (!/^\d{1,12}$/.test(String(o.amount_atomic))) throw bad("bad amount");
    var extra = Number(o.amount_atomic) - priceAtomic;
    if (!(extra >= 1 && extra <= EVM_MAX_UNIQUE)) throw bad("bad amount");
    if (o.amount !== (Number(o.amount_atomic) / 1e6).toFixed(6).replace(/0+$/, "").replace(/\.$/, "")) throw bad("bad amount");
    if (payer ? String(o.payer).toLowerCase() !== payer.toLowerCase() : o.payer != null) throw bad("bad payer");
    return o;
  }
  function priceAtomic(usdc) { return Math.round(Number(usdc) * 1e6); }

  // ---------------- payment + confirmation panel (shared) ----------------
  var panel = null, current = null, timer = null;
  function buildPanel() {
    if (panel) return panel;
    panel = el("div", "card oc-panel"); panel.id = "oc-panel"; panel.hidden = true;
    var b = el("div", "card-body");
    b.innerHTML =
      '<span class="kicker">Step 2 of 2</span><h3 class="oc-title">Pay for your order</h3>' +
      '<dl class="oc-summary">' +
      '<dt>Order ID</dt><dd><code id="oc-id"></code></dd>' +
      '<dt>Product</dt><dd id="oc-product"></dd>' +
      '<dt>Amount</dt><dd><strong id="oc-amount" class="oc-amount"></strong> <span id="oc-quote" class="muted small"></span></dd>' +
      '<dt>To (Sales address)</dt><dd><code id="oc-to" class="oc-break"></code></dd>' +
      '</dl>' +
      '<p id="oc-expiry" class="notice small" hidden></p>' +
      '<p id="oc-sp-note" class="muted small"></p>' +
      '<div id="oc-mobile-pay" class="oc-mobile-pay" hidden><p><a id="oc-mlink" class="btn btn-primary btn-big" rel="noopener">Pay with wallet</a></p>' +
      '<p class="muted small">Opens your Solana wallet app with this payment filled in. Check the amount and the Sales address there, then approve.</p></div>' +
      '<div id="oc-wallet-slot"></div>' +
      '<details id="oc-fallback" class="oc-fallback"><summary>Pay from a phone or another wallet (QR code)</summary>' +
      '<div class="oc-fallback-body"><div id="oc-qr" class="qr oc-qr" role="img" aria-label="Solana Pay QR code for this order"></div>' +
      '<p><a id="oc-link" class="btn btn-secondary" rel="noopener">Open in wallet app</a></p>' +
      '<p class="muted small">Scan with a Solana wallet app. It pays the exact amount to the Sales address with your order ID as the memo. Do not change the amount.</p>' +
      '<p class="muted small">Reference: <code id="oc-ref" class="oc-break"></code></p>' +
      '<form id="oc-txform" class="oc-txform" novalidate><label for="oc-tx">Paid with the QR code? Paste the transaction ID so we can find it faster (optional)</label>' +
      '<div class="oc-row"><input id="oc-tx" type="text" spellcheck="false" autocomplete="off" maxlength="100" placeholder="Transaction ID">' +
      '<button type="submit" class="btn btn-secondary">Send</button></div><p id="oc-txmsg" class="msg" role="status" aria-live="polite"></p></form>' +
      '</div></details>' +
      '<div id="oc-terms" class="oc-terms"></div>' +
      '<!-- Reserved slot for a future hosted card / Apple Pay checkout link. NOT LIVE. Keep hidden until it is built and approved. -->' +
      '<div id="oc-card-slot" class="oc-card-slot" data-slot="hosted-card-checkout" hidden></div>' +
      '<p class="muted small">Questions? <a href="mailto:support@solwhalelabs.com">support@solwhalelabs.com</a></p>';
    panel.appendChild(b);
    var done = el("div", "card oc-done"); done.id = "oc-done"; done.hidden = true;
    done.innerHTML = '<div class="card-body"><span class="oc-badge">Payment sent</span><h3>Thank you. Your order is in.</h3>' +
      '<dl class="oc-summary"><dt>Order ID</dt><dd><code id="oc-d-id"></code></dd>' +
      '<dt>Transaction</dt><dd><code id="oc-d-sig" class="oc-break"></code></dd></dl>' +
      '<p><a id="oc-d-link" rel="noopener" target="_blank">View on Solscan</a></p>' +
      '<p id="oc-d-next"></p>' +
      '<p class="muted small">Keep your order ID and transaction ID. Questions? <a href="mailto:support@solwhalelabs.com">support@solwhalelabs.com</a></p></div>';
    panel.parentNodeHolder = done;
    return panel;
  }
  function $(id) { return document.getElementById(id); }

  function renderTerms(terms) {
    var box = $("oc-terms"); box.textContent = "";
    if (!terms || !terms.length) return;
    var d = el("details", "oc-terms-d"); d.appendChild(el("summary", null, "Refunds and terms for this product"));
    var ul = el("ul"); terms.forEach(function (t) { ul.appendChild(el("li", null, t)); });
    d.appendChild(ul); box.appendChild(d);
  }

  // Solana Pay link + QR for this order. The page builds the link itself with @solana/pay encodeURL from
  // the checked order fields, then compares it with the service's solana_pay_url. The service's link is
  // what the QR and buttons always carry (the service and the order email use it); data-sp records
  // the comparison: "exact", "same-fields" (same values, different escaping) or "differs".
  function spFields(o) {
    var f = { recipient: o.recipient, amount: Number(o.amount), reference: o.reference,
              label: "SolWhale Labs", message: o.product && o.product.name, memo: o.order_id };
    if (o.currency === "USDC") f.splToken = o.spl_token;
    return f;
  }
  function spParams(u) {
    var i = u.indexOf("?"), out = [u.slice(0, i < 0 ? u.length : i)];
    if (i >= 0) u.slice(i + 1).split("&").forEach(function (kv) {
      var j = kv.indexOf("="); out.push(kv.slice(0, j) + "=" + decodeURIComponent(kv.slice(j + 1).replace(/\+/g, "%20")));
    });
    return out.join("\n");
  }
  function spCompare(o, SP) {
    try {
      var mine = String(SP.encodeURL(spFields(o)));
      if (mine === o.solana_pay_url) return "exact";
      return spParams(mine) === spParams(o.solana_pay_url) ? "same-fields" : "differs";
    } catch (e) { return "differs"; }
  }
  function showQR(o) {
    var url = o.solana_pay_url, q = $("oc-qr"), seq = (showQR.seq = (showQR.seq || 0) + 1);
    q.textContent = ""; q.removeAttribute("data-sp");
    // The wallet links get their href only after the page check passes (never before the async compare).
    $("oc-link").removeAttribute("href"); $("oc-mlink").removeAttribute("href");
    function setLinks() { $("oc-link").href = url; $("oc-mlink").href = url; }
    function fallback() {
      try {
        var qr = qrcode(0, "M"); qr.addData(url); qr.make();
        q.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2, scalable: true }); // generated locally from the checked link
      } catch (e) { q.textContent = "QR unavailable; use the button below."; }
    }
    return spLoad.then(function (SP) {
      if (seq !== showQR.seq) return;
      if (!SP) { q.setAttribute("data-sp", "no-lib"); setLinks(); return fallback(); }   // checkResponse already passed
      var cmp = spCompare(o, SP); q.setAttribute("data-sp", cmp);
      if (cmp === "differs") { q.textContent = "This payment link did not pass the page check. Do not pay; reload the page or contact support."; return; }
      setLinks();
      try {
        q.textContent = ""; SP.createQR(url, 256).append(q);
        // The library's SVG has a fixed 256px size and no viewBox; add one so it scales to the QR box instead of being cut off.
        var svg = q.querySelector("svg"); if (svg && !svg.getAttribute("viewBox")) svg.setAttribute("viewBox", "0 0 256 256");
      } catch (e) { fallback(); }
    });
  }

  function expiry(o, opts) {
    var p = $("oc-expiry"); clearInterval(timer);
    if (o.currency === "USDC") {
      // The order service keeps a USDC order payable for 24 hours (ORDER_TTL_SECONDS in the Worker).
      var hrs = typeof o.expires_at === "number" && typeof o.created_at === "number" ? Math.round((o.expires_at - o.created_at) / 3600) : 24;
      p.textContent = "Pay within " + (hrs > 0 ? hrs : 24) + " hours. The amount stays the same until then.";
      p.hidden = false; return;
    }
    if (o.currency !== "SOL" || !o.quote) { p.hidden = true; return; }
    p.hidden = false;
    function tick() {
      var left = o.quote.expires_at - Math.floor(Date.now() / 1000);
      p.textContent = "";
      if (left > 0) {
        var m = Math.floor(left / 60), s = left % 60;
        p.appendChild(document.createTextNode("This SOL amount is valid for " + m + ":" + (s < 10 ? "0" : "") + s + " more. After that, get a new SOL amount here before you pay."));
        return;
      }
      clearInterval(timer);
      p.appendChild(document.createTextNode("This SOL amount has expired. Do not pay it. "));
      var b = el("button", "btn btn-secondary", "Get a new SOL amount"); b.type = "button";
      b.addEventListener("click", function () {
        b.disabled = true;
        post("/order/requote", { order_id: o.order_id, product: o.product.id, usdc: o.product.usdc, requote_token: o.requote_token })
          .then(function (r) { if (!r.ok) throw r; checkout(r.body, opts); })
          .catch(function (r) { b.disabled = false; p.appendChild(el("span", "msg err", " " + fail(r))); });
      });
      p.appendChild(b);
    }
    tick(); timer = setInterval(tick, 1000);
  }

  // o: the service's response. opts: { where: Element, terms: [..], email: "...", next: "..." }
  function checkout(o, opts) {
    checkResponse(o);
    current = { o: o, opts: opts || {} };
    var p = buildPanel();
    var where = (opts && opts.where) || mount;
    if (p.parentNode !== where) where.appendChild(p);
    if (p.parentNodeHolder.parentNode !== where) where.appendChild(p.parentNodeHolder);
    txt($("oc-id"), o.order_id);
    txt($("oc-product"), o.product && o.product.name);
    txt($("oc-amount"), o.amount + " " + o.currency);
    txt($("oc-quote"), o.currency === "SOL" && o.quote ? "(" + o.product.usdc + " USDC at about $" + Number(o.quote.sol_usd).toFixed(2) + "/SOL)" : "");
    txt($("oc-to"), o.recipient);
    txt($("oc-ref"), o.reference);
    showQR(o);
    txt($("oc-sp-note"), "Pays with Solana Pay: a plain " + o.currency + " transfer to our Sales address. No approvals.");
    // Phones: one tap opens the wallet app with the Solana Pay link (primary), then the connected-wallet button.
    // Desktop: the QR code is primary (scan with a phone wallet), the connected-wallet button comes second.
    var mobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent || "");
    $("oc-mobile-pay").hidden = !mobile;
    var fb = $("oc-fallback"), slot = $("oc-wallet-slot");
    if (mobile) { if (fb.previousElementSibling !== slot) slot.parentNode.insertBefore(fb, slot.nextSibling); }
    else if (fb.nextElementSibling !== slot) slot.parentNode.insertBefore(fb, slot);
    renderTerms(o.refund_terms || (opts && opts.terms));
    expiry(o, opts);
    // Move the connected-wallet card into this panel and load this order into it.
    var wp = $("wallet-pay");
    if (wp && window.SWLWalletPay) {
      $("oc-wallet-slot").appendChild(wp);
      wp.classList.add("wp-server");
      window.SWLWalletPay.loadOrder(o.solana_pay_url, opts && opts.quoted ? o.product : null);
      fb.open = !mobile;
    } else {
      $("oc-fallback").open = true;    // no wallet flow on this page: the QR is the way to pay
    }
    $("oc-done").hidden = true;
    p.hidden = false;
    p.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function sendHint(sig, msgNode) {
    if (!current) return Promise.resolve();
    return post("/order/tx", { order_id: current.o.order_id, chain: "solana", tx: sig, tx_token: current.o.tx_token })
      .then(function (r) { if (msgNode) msg(msgNode, r.ok ? "Thanks. We check it on-chain and email you." : fail(r), r.ok ? "ok" : "err"); })
      .catch(function () { if (msgNode) msg(msgNode, "Could not send it. Your payment is still found by its order ID.", "err"); });
  }

  function confirmed(sig, link) {
    if (!current) return;
    clearInterval(timer);
    var o = current.o, opts = current.opts;
    txt($("oc-d-id"), o.order_id);
    txt($("oc-d-sig"), sig);
    var a = $("oc-d-link"); if (link) { a.href = link; a.hidden = false; } else a.hidden = true;
    txt($("oc-d-next"), opts.next || "We confirm the payment once it is finalized on-chain, then email your report or access to the address you gave. This page does not need to stay open.");
    $("oc-done").hidden = false;
    $("oc-expiry").hidden = true;
    $("oc-done").scrollIntoView({ behavior: "smooth", block: "start" });
    sendHint(sig, null);
  }
  document.addEventListener("swl:paid", function (e) {
    var d = e.detail || {};
    if (current && d.orderId === current.o.order_id && typeof d.signature === "string") confirmed(d.signature, d.explorer);
  });
  document.addEventListener("submit", function (e) {
    if (!e.target || e.target.id !== "oc-txform") return;
    e.preventDefault();
    var v = $("oc-tx").value.trim();
    if (!/^[1-9A-HJ-NP-Za-km-z]{64,90}$/.test(v)) { msg($("oc-txmsg"), "That does not look like a Solana transaction ID.", "err"); return; }
    sendHint(v, $("oc-txmsg"));
  });

  window.SWLOrder = Object.freeze({ checkout: checkout, post: post, fail: fail, el: el, isPubkey: isPubkey,
    EMAIL_RE: EMAIL_RE, turnstileToken: turnstileToken, clientNonce: CLIENT_NONCE, checkEvmResponse: checkEvmResponse, checkResponse: checkResponse, priceAtomic: priceAtomic });

  // ---------------- Watch order form ----------------
  if (mount.getAttribute("data-mode") !== "watch") return;

  function field(labelText, input, help) {
    var w = el("div", "oc-field"), l = el("label", null, labelText); l.htmlFor = input.id;
    w.appendChild(l); w.appendChild(input);
    if (help) { var h = el("p", "oc-help muted small", help); h.id = input.id + "-help"; input.setAttribute("aria-describedby", h.id); w.appendChild(h); }
    var e = el("p", "oc-err"); e.id = input.id + "-err"; e.setAttribute("aria-live", "polite"); w.appendChild(e);
    return w;
  }
  function chainOf(form) { var r = form.querySelector('input[name="network"]:checked'); return r ? r.value : "solana"; }

  // The Base payment card: exact amount, address, copy buttons, wallet link, QR and an optional transaction-hash box.
  function renderEvm(o, opts) {
    var card = el("div", "card oc-panel"), b = el("div", "card-body"); card.appendChild(b);
    b.appendChild(el("span", "kicker", "Step 2 of 2"));
    b.appendChild(el("h3", null, "Pay on Base"));
    b.appendChild(el("p", null, "Send exactly " + o.amount + " USDC on the Base network to the address below. The last digits of the amount identify your order, so do not round it."));
    var dl = el("dl", "oc-summary");
    function row(k, v, code) { dl.appendChild(el("dt", null, k)); var dd = el("dd"); dd.appendChild(code ? txt(el("code", "oc-break"), v) : txt(el("strong", "oc-amount"), v)); dl.appendChild(dd); return dd; }
    row("Order ID", o.order_id, true); row("Product", o.product && o.product.name);
    row("Amount", o.amount + " USDC"); row("Network", "Base (chain ID " + BASE_CHAIN_ID + ")");
    var to = row("To (Sales address)", o.recipient, true), tok = row("USDC contract", o.token, true);
    b.appendChild(dl);
    var btns = el("p");
    function copyBtn(label, value) {
      var c = el("button", "btn btn-secondary", label); c.type = "button";
      c.addEventListener("click", function () {
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(value).then(function () { c.textContent = "Copied"; }, function () {});
      });
      btns.appendChild(c); btns.appendChild(document.createTextNode(" "));
    }
    copyBtn("Copy amount", o.amount); copyBtn("Copy address", o.recipient);
    // Wallet link built here from the checked constants, never taken from the reply.
    var link = "ethereum:" + o.token + "@" + BASE_CHAIN_ID + "/transfer?address=" + o.recipient + "&uint256=" + o.amount_atomic;
    var a = el("a", "btn btn-secondary", "Open in wallet app"); a.href = link; a.rel = "noopener"; btns.appendChild(a);
    b.appendChild(btns);
    var q = el("div", "qr oc-qr"); q.setAttribute("role", "img"); q.setAttribute("aria-label", "QR code for this Base payment");
    try { var qr = qrcode(0, "M"); qr.addData(link); qr.make(); q.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2, scalable: true }); } catch (e) { q.hidden = true; }
    b.appendChild(q);
    b.appendChild(el("p", "muted small", "We confirm the payment about 4 minutes after you send it, then email your report or access to the address you gave. This page does not need to stay open. " +
      "An amount that is not exactly " + o.amount + " USDC, or a different token or network, cannot be matched to your order automatically."));
    var f = el("form", "oc-txform"); f.noValidate = true;
    var lab = el("label", null, "Paid? Paste the transaction hash so we can find it faster (optional)"); lab.htmlFor = "oc-evm-tx"; f.appendChild(lab);
    var row2 = el("div", "oc-row"), inp = el("input"); inp.id = "oc-evm-tx"; inp.type = "text"; inp.maxLength = 70; inp.autocomplete = "off"; inp.spellcheck = false; inp.placeholder = "0x…";
    var go = el("button", "btn btn-secondary", "Send"); go.type = "submit"; row2.appendChild(inp); row2.appendChild(go); f.appendChild(row2);
    var mm = el("p", "msg"); mm.setAttribute("role", "status"); mm.setAttribute("aria-live", "polite"); f.appendChild(mm);
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var v = inp.value.trim();
      if (!/^0x[0-9a-fA-F]{64}$/.test(v)) { msg(mm, "That does not look like a transaction hash (0x followed by 64 letters and numbers).", "err"); return; }
      go.disabled = true;
      post("/order/tx", { order_id: o.order_id, chain: "base", tx: v, tx_token: o.tx_token })
        .then(function (r) { msg(mm, r.ok ? "Thanks. We check it on-chain and email you." : fail(r), r.ok ? "ok" : "err"); })
        .catch(function () { msg(mm, "Could not send it. Your payment is still found by its exact amount.", "err"); })
        .then(function () { go.disabled = false; });
    });
    b.appendChild(f);
    if (opts && opts.terms && opts.terms.length) {
      var d = el("details", "oc-terms-d"); d.appendChild(el("summary", null, "Refunds and terms for this product"));
      var ul = el("ul"); opts.terms.forEach(function (x) { ul.appendChild(el("li", null, x)); }); d.appendChild(ul); b.appendChild(d);
    }
    b.appendChild(el("p", "muted small", "Questions? support@solwhalelabs.com"));
    (opts && opts.where || mount).appendChild(card);
    card.scrollIntoView({ behavior: "smooth", block: "start" });
    return card;
  }

  function render(cfg) {
    var tiers = (cfg.tiers || []).filter(function (t) { return t && t.prices && t.prices.USDC && t.online !== false && t.fulfil !== "credits"; });
    var form = el("form", "card oc-form"); form.id = "oc-form"; form.noValidate = true;
    var body = el("div", "card-body"); form.appendChild(body);
    body.appendChild(el("span", "kicker", "Step 1 of 2"));
    body.appendChild(el("h3", null, "Order online"));
    body.appendChild(el("p", "muted", "Choose a product, enter the address and your email, then pay from your wallet. No account needed."));

    var fs = el("fieldset", "oc-products"); fs.appendChild(el("legend", null, "Product"));
    tiers.forEach(function (t, i) {
      var lab = el("label", "oc-product"), r = el("input"); r.type = "radio"; r.name = "product"; r.value = t.id; r.required = true;
      if (i === 0) r.checked = true;
      lab.appendChild(r);
      var s = el("span", "oc-product-body");
      s.appendChild(el("strong", null, t.name));
      s.appendChild(el("span", "oc-price", t.prices.USDC.replace(/\.00$/, "") + " USDC"));
      lab.appendChild(s); fs.appendChild(lab);
    });
    body.appendChild(fs);

    var target = el("input"); target.id = "oc-target"; target.name = "target"; target.type = "text";
    target.maxLength = 44; target.autocomplete = "off"; target.spellcheck = false; target.setAttribute("autocapitalize", "off");
    var tf = field("Wallet address", target, "The Solana address the report is about.");
    body.appendChild(tf);

    var email = el("input"); email.id = "oc-email"; email.name = "email"; email.type = "email"; email.maxLength = 64; email.autocomplete = "email"; email.required = true;
    body.appendChild(field("Delivery email", email, "We send the report here. It never goes on-chain."));

    // Optional: pay on Base instead of Solana (only when config.json turns it on and names the approved values).
    var ev = cfg.evm, evmOn = !!(ev && ev.enabled === true && ev.chain === "base" && ev.chain_id === BASE_CHAIN_ID &&
      String(ev.recipient).toLowerCase() === SALES_EVM && String(ev.usdc).toLowerCase() === BASE_USDC);
    var payer = null, payerBox = null;
    if (evmOn) {
      var net = el("fieldset", "oc-net"); net.appendChild(el("legend", null, "Pay on"));
      [["solana", "Solana (USDC)"], ["base", "Base (USDC)"]].forEach(function (n, i) {
        var l = el("label", "oc-net-opt"), r = el("input"); r.type = "radio"; r.name = "network"; r.value = n[0]; if (i === 0) r.checked = true;
        l.appendChild(r); l.appendChild(el("span", null, " " + n[1])); net.appendChild(l);
      });
      body.appendChild(net);
      payer = el("input"); payer.id = "oc-payer"; payer.name = "payer"; payer.type = "text"; payer.maxLength = 42; payer.autocomplete = "off"; payer.spellcheck = false;
      payerBox = field("Your wallet on Base (optional)", payer, "If you fill this in, only a payment from this address counts for the order. Leave it empty when you pay from an exchange.");
      payerBox.hidden = true; body.appendChild(payerBox);
      net.addEventListener("change", function () { payerBox.hidden = chainOf(form) !== "base"; });
    }
    var cur = el("fieldset", "oc-cur"); cur.appendChild(el("legend", null, "Pay with"));
    var lab = el("p", "oc-pay-note", "Pay in USDC");
    cur.appendChild(lab);
    var hid = el("input"); hid.type = "hidden"; hid.name = "currency"; hid.value = "USDC";
    cur.appendChild(hid);
    body.appendChild(cur);
    body.appendChild(el("p", "muted small", "Pay in USDC on Solana. SOL checkout is not available right now."));

    var hp = el("input"); hp.type = "text"; hp.name = "website"; hp.tabIndex = -1; hp.autocomplete = "off";
    var hpw = el("div", "oc-hp"); hpw.setAttribute("aria-hidden", "true"); hpw.appendChild(hp); body.appendChild(hpw);
    var tbox = el("div", "swl-turnstile"); tbox.hidden = true; body.appendChild(tbox);   // shown by turnstile.js when a site key is set

    var termsBox = el("div", "oc-terms"); body.appendChild(termsBox);
    var btn = el("button", "btn btn-primary btn-big", "Continue to payment"); btn.type = "submit"; body.appendChild(btn);
    var m = el("p", "msg"); m.setAttribute("role", "status"); m.setAttribute("aria-live", "polite"); body.appendChild(m);
    mount.appendChild(form);
    if (window.SWLTurnstile) window.SWLTurnstile.mount(tbox);

    function tier() { var r = form.querySelector('input[name="product"]:checked'); return tiers.filter(function (t) { return r && t.id === r.value; })[0]; }
    function sync() {
      var t = tier(), need = t && t.needs_subject;
      tf.hidden = !need; target.required = !!need;
      tf.querySelector("label").textContent = need === "token" ? "Token mint address" : "Wallet address";
      tf.querySelector(".oc-help").textContent = need === "token" ? "The mint address of the token the report is about." : "The Solana wallet address the report is about.";
      termsBox.textContent = "";
      if (t && t.refund_terms && t.refund_terms.length) {
        var d = el("details", "oc-terms-d"); d.appendChild(el("summary", null, "Refunds and terms"));
        var ul = el("ul"); t.refund_terms.forEach(function (x) { ul.appendChild(el("li", null, x)); }); d.appendChild(ul); termsBox.appendChild(d);
      }
    }
    form.addEventListener("change", sync); sync();

    function setErr(input, t) { var e = $(input.id + "-err"); e.textContent = t || ""; input.setAttribute("aria-invalid", t ? "true" : "false"); }
    var locked = false;   // set once Step 2 (the payment details) is showing: one order per page load
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (locked || btn.disabled) return;
      var t = tier(), ok = true;
      setErr(target, ""); setErr(email, ""); msg(m, "");
      if (!t) { msg(m, "Choose a product.", "err"); return; }
      var tv = target.value.trim(), ev2 = email.value.trim();
      if (t.needs_subject && !isPubkey(tv)) { setErr(target, "Enter a valid Solana address (32 to 44 letters and numbers)."); ok = false; }
      if (!EMAIL_RE.test(ev2) || ev2.length > 64) { setErr(email, "Enter a valid email address."); ok = false; }
      if (!ok) return;
      if (window.SWLTurnstile && window.SWLTurnstile.pending(form)) { msg(m, "Please complete the check above the button, then continue.", "err"); return; }
      var c = "USDC", chain = evmOn ? chainOf(form) : "solana", pv = payer ? payer.value.trim() : "";
      if (chain === "base" && pv && !EVM_ADDR_RE.test(pv)) { setErr(payer, "Enter your Base wallet address (0x followed by 40 letters and numbers), or leave it empty."); return; }
      if (payer) setErr(payer, "");
      btn.disabled = true; msg(m, "Creating your order…");
      var req = { product: t.id, currency: c, target: t.needs_subject ? tv : null, email: ev2,
        website: hp.value, turnstile_token: turnstileToken(form), client_nonce: CLIENT_NONCE };
      if (chain === "base") { req.chain = "base"; if (pv) req.payer = pv; }
      post("/order", req)
        .then(function (r) {
          if (!r.ok) throw r;
          msg(m, "");
          if (chain === "base") { checkEvmResponse(r.body, priceAtomic(t.prices.USDC), pv); renderEvm(r.body, { terms: t.refund_terms, where: mount }); }
          else checkout(r.body, { terms: t.refund_terms, where: mount });
          form.classList.add("oc-form-done");
          locked = true;    // keep the button disabled: a second click must not create a second order
          Array.prototype.forEach.call(form.elements, function (x) { x.disabled = true; });
        })
        .catch(function (r) { btn.disabled = false; msg(m, fail(r), "err"); });   // re-enable only after an error
    });
  }
  fetch("config.json", { credentials: "omit" }).then(function (r) { return r.json(); }).then(function (cfg) {
    if (!cfg || cfg.recipient !== SALES) return;   // paused or wrong config: no online order form
    render(cfg);
  }).catch(function () {});
})();
