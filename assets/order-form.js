/*! SolWhale online checkout v1.0.0 (MIT, SolWhale Labs). No CDN. The only third-party code is Cloudflare's
 * Turnstile bot check, loaded by turnstile.js once a site key is set in config.json.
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
  var C = window.SWLPayCore;
  var SALES = "EswD7FenHrwKLHpfNkEXZctd1Luz5yLKEsUjFv1TCA4H";
  var USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";
  var ORDER_ID_RE = /^SWP-[A-Z0-9]{8}$/;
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
    return o;
  }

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

  function showQR(url) {
    var q = $("oc-qr"); q.textContent = "";
    try {
      var qr = qrcode(0, "M"); qr.addData(url); qr.make();
      q.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2, scalable: true }); // generated locally from the checked link
    } catch (e) { q.textContent = "QR unavailable; use the button below."; }
    $("oc-link").href = url;
  }

  function expiry(o, opts) {
    var p = $("oc-expiry"); clearInterval(timer);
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
    showQR(o.solana_pay_url);
    renderTerms(o.refund_terms || (opts && opts.terms));
    expiry(o, opts);
    // Move the connected-wallet card into this panel and load this order into it.
    var wp = $("wallet-pay");
    if (wp && window.SWLWalletPay) {
      $("oc-wallet-slot").appendChild(wp);
      wp.classList.add("wp-server");
      window.SWLWalletPay.loadOrder(o.solana_pay_url, opts && opts.quoted ? o.product : null);
      $("oc-fallback").open = false;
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
    EMAIL_RE: EMAIL_RE, turnstileToken: turnstileToken });

  // ---------------- Watch order form ----------------
  if (mount.getAttribute("data-mode") !== "watch") return;

  function field(labelText, input, help) {
    var w = el("div", "oc-field"), l = el("label", null, labelText); l.htmlFor = input.id;
    w.appendChild(l); w.appendChild(input);
    if (help) { var h = el("p", "oc-help muted small", help); h.id = input.id + "-help"; input.setAttribute("aria-describedby", h.id); w.appendChild(h); }
    var e = el("p", "oc-err"); e.id = input.id + "-err"; e.setAttribute("aria-live", "polite"); w.appendChild(e);
    return w;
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
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var t = tier(), ok = true;
      setErr(target, ""); setErr(email, ""); msg(m, "");
      if (!t) { msg(m, "Choose a product.", "err"); return; }
      var tv = target.value.trim(), ev2 = email.value.trim();
      if (t.needs_subject && !isPubkey(tv)) { setErr(target, "Enter a valid Solana address (32 to 44 letters and numbers)."); ok = false; }
      if (!EMAIL_RE.test(ev2) || ev2.length > 64) { setErr(email, "Enter a valid email address."); ok = false; }
      if (!ok) return;
      if (window.SWLTurnstile && window.SWLTurnstile.pending(form)) { msg(m, "Please complete the check above the button, then continue.", "err"); return; }
      var c = "USDC";
      btn.disabled = true; msg(m, "Creating your order…");
      post("/order", { product: t.id, currency: c, target: t.needs_subject ? tv : null, email: ev2,
        website: hp.value, turnstile_token: turnstileToken(form) })
        .then(function (r) {
          if (!r.ok) throw r;
          msg(m, "");
          checkout(r.body, { terms: t.refund_terms, where: mount });
          form.classList.add("oc-form-done");
        })
        .catch(function (r) { msg(m, fail(r), "err"); })
        .then(function () { btn.disabled = false; });
    });
  }
  fetch("config.json", { credentials: "omit" }).then(function (r) { return r.json(); }).then(function (cfg) {
    if (!cfg || cfg.recipient !== SALES) return;   // paused or wrong config: no online order form
    render(cfg);
  }).catch(function () {});
})();
