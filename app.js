// SolWhale Watch sales page. No wallet libraries: the page only calls our order API and renders a
// Solana Pay link/QR. All dynamic text is set with textContent (no innerHTML with remote data).
// The receiving address is read from config.json (generated from config/product.json); it is not hardcoded here.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var cfg = null, apiBase = "", current = null, pollTimer = null, pollCount = 0;

  function api(path, opts) {
    return fetch(apiBase + path, opts).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, status: r.status, body: j }; });
    });
  }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function fmtDate(ts) { return ts ? new Date(ts * 1000).toLocaleString() : ""; }
  function setMsg(node, text, isErr) { node.textContent = text; node.className = "msg" + (isErr ? " err" : ""); }
  function fillAll(selector, text) {
    document.querySelectorAll(selector).forEach(function (n) { if (text) n.textContent = text; });
  }
  function checkoutOpen() {
    return cfg && cfg.placeholder === false && cfg.public_api === true;
  }
  function browserApi() {
    return cfg && cfg.public_api === true;
  }

  function renderTiers() {
    // Product descriptions live in the static HTML. Only fill the hidden form's <select>.
    var box = $("tiers"), sel = $("f-tier");
    if (sel) sel.textContent = "";
    cfg.tiers.forEach(function (t) {
      if (sel) {
        var label = t.name;
        if (t.prices && t.prices.USDC) label += " (" + t.prices.USDC + " USDC)";
        var o = el("option", null, label);
        o.value = t.id; sel.appendChild(o);
      }
    });
    onTierChange();
  }
  function tierById(id) { return cfg.tiers.filter(function (t) { return t.id === id; })[0]; }
  function onTierChange() {
    var sel = $("f-tier");
    if (!sel) return;
    var t = tierById(sel.value), row = $("subject-row"), lab = $("subject-label"), sub = $("f-subject");
    var need = t && t.needs_subject;
    if (row) row.hidden = !need;
    if (sub) sub.required = !!need;
    if (lab) lab.textContent = need === "wallet" ? "Wallet address to analyse" : need === "token" ? "Token mint address to analyse" : "";
  }

  function renderPaid(node, s) {
    node.hidden = false; node.textContent = "";
    node.appendChild(el("p", null, "Payment confirmed."));
    if (s.signature) node.appendChild(el("p", null, "Transaction: " + s.signature));
    // Access codes are not shown in the page or status API; delivery is by email.
    if (s.delivery_instructions) node.appendChild(el("p", null, s.delivery_instructions));
  }
  function describe(s) {
    if (s.status === "pending") return "Waiting for a finalized payment. Expires " + fmtDate(s.expires_at) + ".";
    if (s.status === "paid") return "Payment confirmed.";
    if (s.status === "expired") return "This order expired. Create a new one; if you paid, write to support@solwhalelabs.com.";
    return s.message || ("Status: " + s.status);
  }

  function checkOrder(id, msgNode, paidNode, quiet) {
    if (!apiBase) { setMsg(msgNode, "The order service is not available yet.", true); return Promise.resolve(null); }
    return api("/api/orders/" + encodeURIComponent(id)).then(function (r) {
      if (!r.ok) { setMsg(msgNode, r.body.error || "Not found", true); return null; }
      var s = r.body;
      setMsg(msgNode, s.message && s.status !== "pending" ? s.message : describe(s), false);
      if (s.status === "paid") renderPaid(paidNode, s); else paidNode.hidden = true;
      return s;
    }).catch(function () { if (!quiet) setMsg(msgNode, "Could not reach the order service. Try again later.", true); return null; });
  }

  function startPolling(id) {
    clearInterval(pollTimer); pollCount = 0;
    pollTimer = setInterval(function () {
      pollCount++;
      checkOrder(id, $("o-status"), $("o-paid"), true).then(function (s) {
        if ((s && s.status !== "pending") || pollCount > 90) clearInterval(pollTimer);
      });
    }, 10000);
  }

  function showOrder(o) {
    current = o;
    $("order-box").hidden = false;
    $("o-id").textContent = o.order_id;
    $("o-amount").textContent = o.amount;
    $("o-cur").textContent = o.currency; $("o-cur2").textContent = o.currency;
    if (!o.recipient || o.recipient === "PAUSED" || (cfg && cfg.recipient === "PAUSED")) {
      $("o-link").removeAttribute("href"); $("o-link").hidden = true;
      $("o-recipient").textContent = "(being updated, do not send)";
    } else {
      $("o-link").href = o.solana_pay_url;
      $("o-recipient").textContent = o.recipient;
    }
    $("o-memo").textContent = o.order_id;
    $("o-manual").textContent = o.manual_exact_amount || o.amount;
    var usdc = o.currency === "USDC";
    $("o-mint-dt").hidden = !usdc; $("o-mint-dd").hidden = !usdc;
    if (usdc) $("o-mint").textContent = o.mint;
    var q = $("o-qr"); q.textContent = "";
    if (!o.recipient || o.recipient === "PAUSED" || (cfg && cfg.recipient === "PAUSED") || !o.solana_pay_url) {
      q.hidden = true;
    } else {
      try {
        var qr = qrcode(0, "M"); qr.addData(o.solana_pay_url); qr.make();
        q.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 0, scalable: true }); // locally generated SVG, no remote data
      } catch (e) { q.textContent = "QR unavailable; use the link."; }
    }
    $("o-paid").hidden = true; setMsg($("o-status"), "Waiting for payment.", false);
    $("order-box").scrollIntoView({ behavior: "smooth" });
    startPolling(o.order_id);
  }

  function init() {
    $("f-tier").addEventListener("change", onTierChange);
    $("order-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (!checkoutOpen()) { setMsg($("order-msg"), "Order online with the form on this page.", true); return; }
      var btn = $("f-submit"); btn.disabled = true; setMsg($("order-msg"), "Creating order…", false);
      var body = { tier: $("f-tier").value, currency: $("f-currency").value,
                   contact: $("f-contact").value.trim() || null, subject: $("f-subject").value.trim() || null };
      api("/api/orders", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) })
        .then(function (r) {
          if (!r.ok) { setMsg($("order-msg"), r.body.error || "Could not create order", true); return; }
          setMsg($("order-msg"), "", false); showOrder(r.body);
        })
        .catch(function () { setMsg($("order-msg"), "Could not reach the order service. Try again later.", true); })
        .then(function () { btn.disabled = !checkoutOpen(); });
    });
    $("o-check").addEventListener("click", function () { if (current) checkOrder(current.order_id, $("o-status"), $("o-paid")); });
    $("status-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var id = $("s-id").value.trim().toUpperCase();
      if (!/^SWP-[A-Z0-9]{6,16}$/.test(id)) { setMsg($("s-msg"), "Enter an order ID like SWP-XXXXXXXX.", true); return; }
      if (!apiBase) { setMsg($("s-msg"), "The order service is not available yet.", true); return; }
      checkOrder(id, $("s-msg"), $("s-paid"));
    });
  }

  function applyConfig(c) {
    cfg = c; apiBase = (c.api_base || "").replace(/\/$/, "");
    // Banner holds how-to-order-by-email copy; leave it visible.
    var prod = c.product || {};
    if (prod.headline) $("product-headline").textContent = prod.headline;
    if (prod.summary) $("product-summary").textContent = prod.summary;
    // Paused checkout: never treat "PAUSED" as a pay-to address, and do not expose a pay link or QR.
    if (!c.recipient || c.recipient === "PAUSED") {
      fillAll(".pay-recipient", "(being updated, do not send)");
      var payLink = $("pay-link"); if (payLink) { payLink.removeAttribute("href"); payLink.hidden = true; }
      var oLink = $("o-link"); if (oLink) { oLink.removeAttribute("href"); oLink.hidden = true; }
      var oqr = $("o-qr"); if (oqr) { oqr.hidden = true; oqr.textContent = ""; }
    } else {
      fillAll(".pay-recipient", c.recipient);
    }
    fillAll(".contact, #contact", prod.contact);
    if (prod.contact) {
      document.querySelectorAll(".contact-link").forEach(function (a) { a.href = "mailto:" + prod.contact; });
    }
    // Do not overwrite the refund wording on the page from config.json.
    renderTiers();
    // In-page create-order / status API is off by default (launch mode: email + CLI).
    if (!browserApi()) {
      if ($("order-form")) $("order-form").hidden = true;
      if ($("status-form")) $("status-form").hidden = true;
      if ($("f-submit")) $("f-submit").disabled = true;
      if ($("order-msg")) setMsg($("order-msg"), "Order online with the form on this page.", false);
      return;
    }
    init();
    $("f-submit").disabled = true;
    $("order-form").hidden = false;
    $("status-form").hidden = false;
    if (!checkoutOpen() || !apiBase) {
      setMsg($("order-msg"), "Order online with the form on this page.", false);
      return;
    }
    api("/api/config").then(function (r) {
      if (r.ok && r.body.orders_open && r.body.placeholder === false && r.body.public_api) {
        $("f-submit").disabled = false;
        setMsg($("order-msg"), "", false);
      } else {
        setMsg($("order-msg"), "Order online with the form on this page.", false);
      }
    }).catch(function () { setMsg($("order-msg"), "Order online with the form on this page.", false); });
  }

  fetch("config.json").then(function (r) { return r.json(); }).then(applyConfig)
    .catch(function () { /* product copy is already in the HTML */ });
})();
