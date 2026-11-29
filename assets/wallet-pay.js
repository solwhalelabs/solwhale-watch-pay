/*! SolWhale Watch "Connect only to pay" UI v1.0.0 (MIT, SolWhale Labs). No third-party code, no CDN.
 *
 * What this file does with a wallet, and nothing else:
 *   Solana (Wallet Standard): standard:connect, then solana:signAndSendTransaction
 *     (or solana:signTransaction + our own sendTransaction RPC call if the wallet has no signAndSend),
 *     and standard:disconnect when you press Disconnect.
 *   Phantom legacy fallback (window.phantom.solana): connect(), request("signAndSendTransaction").
 *   The only transaction it builds is your own payment for an order (see wallet-pay-core.js), to the
 *   approved Sales address, which you approve in your wallet.
 * It never calls signMessage, signTypedData, approve, permit or setApprovalForAll, and it stores
 * nothing (no localStorage, sessionStorage, cookies or IndexedDB). The manual pay/QR steps in
 * app.js are untouched and stay the fallback.
 */
(function () {
  "use strict";
  var C = window.SWLPayCore;
  var $ = function (id) { return document.getElementById(id); };
  var root = $("wallet-pay");
  if (!C || !root) return;

  // EVM payments are built in wallet-pay-core.js but switched OFF here: the payment poller only
  // watches Solana, so an EVM payment would not be credited to an order. Do not enable until it does.
  var EVM_PAY_ENABLED = false;

  var RPCS = {
    // api.mainnet-beta.solana.com answers 403 "Access forbidden" to browser requests (any Origin header),
    // so it is not listed. Tested 29 Nov 2026 with an Origin header: no other keyless endpoint answered
    // getMultipleAccounts, getLatestBlockhash and getSignatureStatuses, so PublicNode is the only one.
    "mainnet-beta": ["https://solana-rpc.publicnode.com"],
    "devnet": ["https://api.devnet.solana.com"]
  };

  var cfg = null, reqCfg = null, req = null, wallets = [], sel = null, account = null, busy = false, paidOrders = {};
  var solCheck = null, priceSeq = 0;   // SOL amount check against config tiers at the live SOL price

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function msg(text, kind) { var m = $("wp-msg"); m.textContent = text || ""; m.className = "msg" + (kind === "err" ? " err" : kind === "ok" ? " ok" : ""); }
  function short(a) { return a ? a.slice(0, 4) + "…" + a.slice(-4) : ""; }

  // ---- RPC (public endpoints, read calls plus sendTransaction only on the signTransaction path) ----
  function rpcUrls() {
    if (cfg.cluster === "localnet") {
      // Local test validator only, reached through the test server on the same origin.
      if (typeof cfg.rpc_url === "string" && /^\/[A-Za-z0-9_\-\/]*$/.test(cfg.rpc_url)) return [cfg.rpc_url];
      throw new Error("localnet needs a same-origin rpc_url");
    }
    var u = RPCS[cfg.cluster]; if (!u) throw new Error("unsupported cluster"); return u;
  }
  function rpc(method, params) {
    var urls = rpcUrls(), i = 0;
    function attempt() {
      var url = urls[i];
      return fetch(url, { method: "POST", headers: { "content-type": "application/json" }, credentials: "omit",
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: method, params: params }) })
        .then(function (r) { if (!r.ok) throw new Error("rpc http " + r.status); return r.json(); })
        .then(function (j) { if (j.error) { var e = new Error(j.error.message || "rpc error"); e.rpc = true; throw e; } return j.result; })
        .catch(function (e) { if ((!e.rpc || method !== "sendTransaction") && ++i < urls.length) return attempt(); throw e; });
    }
    return attempt();
  }

  // ---- Wallet Standard discovery ----
  function isSolanaWallet(w) {
    if (!w || !w.features || !w.features["standard:connect"]) return false;
    var f = w.features["solana:signAndSendTransaction"] || w.features["solana:signTransaction"];
    if (!f) return false;
    var v = f.supportedTransactionVersions;
    if (v && v.indexOf && v.indexOf("legacy") < 0) return false;
    return (w.chains || []).some(function (c) { return String(c).indexOf("solana:") === 0; });
  }
  function register() {
    for (var i = 0; i < arguments.length; i++) {
      var w = arguments[i];
      if (isSolanaWallet(w) && wallets.every(function (x) { return x.w !== w; })) wallets.push({ kind: "standard", name: String(w.name || "Wallet"), icon: w.icon, w: w });
    }
    renderPicker();
    return function () {};
  }
  var wsApi = Object.freeze({ register: register });
  window.addEventListener("wallet-standard:register-wallet", function (e) { try { e.detail(wsApi); } catch (_) {} });
  try { window.dispatchEvent(new CustomEvent("wallet-standard:app-ready", { detail: wsApi })); } catch (_) {}
  try { var nw = navigator.wallets; if (nw && nw.forEach) nw.forEach(function (cb) { try { if (typeof cb === "function") cb(wsApi); } catch (_) {} }); } catch (_) {}

  function legacyEntries() {
    var out = [], has = function (n) { return wallets.some(function (x) { return x.name.toLowerCase().indexOf(n) >= 0; }); };
    var ph = window.phantom && window.phantom.solana;
    if (ph && ph.isPhantom && !has("phantom")) out.push({ kind: "phantom-legacy", name: "Phantom", icon: null, w: ph });
    var sf = window.solflare;
    if (sf && sf.isSolflare && !has("solflare")) out.push({ kind: "unsupported", name: "Solflare", icon: null, w: null,
      note: "This wallet version does not offer Wallet Standard. Update it, or use the manual steps." });
    return out;
  }
  function allWallets() { return wallets.concat(legacyEntries()); }

  // ---- no wallet found: install links, and on a phone, open this page inside a wallet app ----
  // Universal links (target and ref URL-encoded): Phantom /ul/browse/, Solflare and Backpack /ul/v1/browse/.
  var WALLET_APPS = [
    { name: "Phantom", install: "https://phantom.com/download", browse: "https://phantom.app/ul/browse/" },
    { name: "Solflare", install: "https://solflare.com/download", browse: "https://solflare.com/ul/v1/browse/" },
    { name: "Backpack", install: "https://backpack.app/downloads", browse: "https://backpack.app/ul/v1/browse/" }
  ];
  function isMobile() { return /Android|iPhone|iPad|iPod/i.test(navigator.userAgent || ""); }
  // The page to open inside the wallet: this page, carrying the current order's payment link (#pay=),
  // which init() reads, so the same order is ready to pay there.
  function browseTarget() {
    var base = location.origin + location.pathname;
    var link = req && $("wp-link") ? $("wp-link").value : "";
    return link ? base + "#pay=" + encodeURIComponent(link) : base;
  }
  function browseLink(app) { return app.browse + encodeURIComponent(browseTarget()) + "?ref=" + encodeURIComponent(location.origin); }
  function renderGetWallet(show) {
    var none = $("wp-none"); if (!none) return;
    var box = $("wp-get");
    if (!box) { box = el("div", "wp-get"); box.id = "wp-get"; none.parentNode.insertBefore(box, none.nextSibling); }
    box.hidden = !show; box.textContent = "";
    if (!show) return;
    function links(title, href, label) {
      box.appendChild(el("p", "small", title));
      var ul = el("ul", "wp-get-list");
      WALLET_APPS.forEach(function (a) {
        var li = el("li"), x = el("a", "btn btn-secondary", label + " " + a.name);
        x.href = href(a); x.rel = "noopener";
        if (label === "Install") x.target = "_blank";
        li.appendChild(x); ul.appendChild(li);
      });
      box.appendChild(ul);
    }
    if (isMobile()) links("On your phone, open this page inside your wallet app to pay:", browseLink, "Open in");
    links("No wallet yet? Get one, then come back to this page:", function (a) { return a.install; }, "Install");
  }

  // ---- picker ----
  function renderPicker() {
    var list = $("wp-wallets"); if (!list) return;
    list.textContent = "";
    var ws = allWallets();
    $("wp-none").hidden = ws.length > 0;
    renderGetWallet(ws.length === 0);
    ws.forEach(function (x) {
      var li = el("li"), b = el("button", "wp-wallet");
      b.type = "button";
      if (typeof x.icon === "string" && /^data:image\/(svg\+xml|png|webp|gif|jpeg);/.test(x.icon)) {
        var img = el("img"); img.src = x.icon; img.alt = ""; img.width = 28; img.height = 28; b.appendChild(img);
      } else { b.appendChild(el("span", "wp-wallet-ph", x.name.slice(0, 1))); }
      b.appendChild(el("span", "wp-wallet-name", x.name));
      if (x.kind === "unsupported") { b.disabled = true; b.appendChild(el("span", "wp-wallet-note", x.note)); }
      else b.addEventListener("click", function () { connect(x); });
      li.appendChild(b); list.appendChild(li);
    });
  }
  function openPicker() {
    renderPicker();
    var d = $("wp-picker");
    if (d.showModal) { if (!d.open) d.showModal(); } else d.setAttribute("open", "");
  }
  function closePicker() { var d = $("wp-picker"); if (d.close && d.open) d.close(); else d.removeAttribute("open"); }

  // ---- connect / disconnect ----
  var CONNECT_TIMEOUT_MS = 60000, connectSeq = 0;
  function retryButton(x) {
    var b = el("button", "btn btn-secondary wp-retry", "Retry"); b.type = "button";
    b.addEventListener("click", function () { connect(x); });
    $("wp-msg").appendChild(document.createTextNode(" ")); $("wp-msg").appendChild(b);
  }
  function connect(x) {
    closePicker(); msg("Waiting for " + x.name + "… Approve the connection in your wallet.");
    var seq = ++connectSeq;
    var p;
    if (x.kind === "standard") {
      p = x.w.features["standard:connect"].connect().then(function (res) {
        var accts = (res && res.accounts) || x.w.accounts || [];
        var chain = C.chainId(cfg);
        var a = accts.filter(function (ac) { return !ac.chains || ac.chains.indexOf(chain) >= 0; })[0] || accts[0];
        if (!a) throw new Error("the wallet returned no account");
        return { address: a.address, acct: a };
      });
    } else if (x.kind === "phantom-legacy") {
      p = x.w.connect().then(function (r) { return { address: String((r && r.publicKey) || x.w.publicKey), acct: null }; });
    } else return;
    var timer = null;
    var timeout = new Promise(function (_, reject) {
      timer = setTimeout(function () { var e = new Error("timeout"); e.timeout = true; reject(e); }, CONNECT_TIMEOUT_MS);
    });
    Promise.race([p, timeout]).then(function (a) {
      clearTimeout(timer);
      if (seq !== connectSeq) return;   // a newer attempt (Retry) owns the message now
      if (!C.isPubkey(a.address)) throw new Error("the wallet returned an invalid address");
      sel = x; account = a; renderState(); msg("Connected " + short(a.address) + ". Nothing is sent until you press Pay and approve it in your wallet.", "ok");
      // Show the same wallet as connected in the shared header (the wallet already approved this site, so it
      // answers without a new prompt). The header's swl:wallet event then hands it back to adopt().
      if (x.kind === "standard" && window.SWLWallet && window.SWLWallet.connect && !window.SWLWallet.getAddress()) { try { window.SWLWallet.connect(x.name).catch(function () {}); } catch (_) {} }
    }).catch(function (e) {
      clearTimeout(timer);
      if (seq !== connectSeq) return;
      if (e && e.timeout) {
        msg(x.name + " did not answer within 60 seconds. Open or unlock your wallet, then press Retry. You can also pay with the QR code or link on this page.", "err");
      } else {
        msg("Not connected: " + (e && e.message ? e.message : "request was declined"), "err");
      }
      retryButton(x);
    });
  }
  function disconnect() {
    if (sel && sel.header && window.SWLWallet) { window.SWLWallet.disconnect(); return; }
    var x = sel; sel = null; account = null; renderState(); msg("Disconnected.");
    try {
      if (x && x.kind === "standard" && x.w.features["standard:disconnect"]) x.w.features["standard:disconnect"].disconnect();
      else if (x && x.kind === "phantom-legacy") x.w.disconnect();
    } catch (_) {}
  }

  // ---- order link ----
  function tierText() {
    if (!req) return "";
    if (req.currency === "USDC") return req.tier ? "Matches: " + req.tier.name + " (" + req.tier.usdc + " USDC)" : "";
    if (!solCheck) return "Checking the SOL price…";
    if (solCheck.priceChecked) return "Matches: " + solCheck.tier.name + " (" + solCheck.tier.usdc + " USDC at about $" + solCheck.solUsd.toFixed(2) + "/SOL)";
    return "Could not read the live SOL price, so only the 0.5 SOL limit was checked. Compare the amount with the one shown for your order before you pay.";
  }
  function checkSolPrice() {
    var seq = ++priceSeq, r = req;
    var p = cfg.cluster === "mainnet-beta"
      ? rpc("getMultipleAccounts", [[C.RAYDIUM_SOL_VAULT, C.RAYDIUM_USDC_VAULT], { encoding: "jsonParsed", commitment: "confirmed" }])
          .then(function (x) { return C.solUsdFromVaults(x.value[0], x.value[1]); }).catch(function () { return null; })
      : Promise.resolve(null); // test clusters have no Raydium pool: cap only, with the warning
    p.then(function (usd) {
      if (seq !== priceSeq || r !== req) return;
      try { solCheck = C.matchSolTier(reqCfg || cfg, r.amountAtomic, usd); }
      catch (e) { solCheck = null; req = null; $("wp-order").hidden = true; msg(e.message, "err"); }
      renderState();
    });
  }
  function readLink(server) {
    var v = $("wp-link").value;
    req = null; solCheck = null; priceSeq++; $("wp-order").hidden = true;
    if (!v.trim()) { renderState(); return; }
    try {
      if (server !== true) reqCfg = null;
      req = C.parseSolanaPayLink(v, reqCfg || cfg);
      req.server = server === true;
      $("wp-o-id").textContent = req.orderId;
      $("wp-o-amount").textContent = req.amount + " " + req.currency;
      $("wp-o-to").textContent = req.recipient;
      $("wp-o-ref").textContent = req.reference || "(none; matched by the order-ID memo)";
      var solNote = $("wp-o-solnote");   // not every page has this note (Contract Check does not)
      if (solNote) solNote.hidden = req.currency !== "SOL" || req.server;
      $("wp-order").hidden = false;
      msg(paidOrders[req.orderId] ? "A payment for this order was already sent from this page." : "");
      if (req.currency === "SOL") checkSolPrice();
    } catch (e) { msg(e.message, "err"); }
    renderState();
  }

  function renderState() {
    var connected = !!account;
    $("wp-connect").hidden = connected;
    $("wp-connected").hidden = !connected;
    if (connected) { $("wp-addr").textContent = short(account.address); $("wp-wname").textContent = sel.name; }
    var pay = $("wp-pay");
    var amountOk = req && (req.currency === "USDC" ? !!req.tier : !!solCheck);
    pay.disabled = !(connected && amountOk && !busy && !paidOrders[req.orderId]);
    var tt = $("wp-pay-tier"), tx = tierText();
    if (tt) { tt.textContent = tx; tt.hidden = !tx; tt.className = "wp-tier" + (req && req.currency === "SOL" && solCheck && !solCheck.priceChecked ? " warn" : ""); }
    var ot = $("wp-o-tier"); if (ot) ot.textContent = tx;
    pay.textContent = req ? "Pay " + req.amount + " " + req.currency : "Pay";
    var big = $("wp-pay-amount");
    if (big) { big.textContent = req ? req.amount + " " + req.currency : ""; big.hidden = !req; }
  }

  // ---- pay ----
  function pay() {
    if (!account || !req || busy) return;
    if (paidOrders[req.orderId]) { msg("A payment for this order was already sent from this page.", "err"); return; }
    busy = true; renderState(); msg("Preparing your payment…");
    var ctx = { payer: account.address, req: req, cfg: reqCfg || cfg, recentBlockhash: null, recipientAtaExists: true, solCheck: solCheck };
    var mint = req.currency === "USDC" ? C.expectedUsdcMint(cfg) : null;
    var pre = Promise.resolve();
    if (mint) {
      pre = Promise.all([C.associatedTokenAddress(ctx.payer, mint), C.associatedTokenAddress(C.SALES_SOL, mint)]).then(function (a) {
        // One non-indexed read (public nodes refuse getTokenAccountBalance without a token).
        return rpc("getMultipleAccounts", [[a[0], a[1]], { encoding: "jsonParsed", commitment: "confirmed" }]).then(function (r) {
          var ta = C.tokenAmountOf(r.value[0]);
          var bal = ta && typeof ta.amount === "string" ? BigInt(ta.amount) : 0n;
          if (bal < req.amountAtomic) throw new Error("this wallet does not hold " + req.amount + " USDC in its USDC token account");
          ctx.recipientAtaExists = !!r.value[1];
        });
      });
    }
    pre.then(function () { return rpc("getLatestBlockhash", [{ commitment: "confirmed" }]); })
      .then(function (bh) { ctx.recentBlockhash = bh.value.blockhash; return C.buildPaymentMessage(ctx); })
      .then(function (m) {
        // buildPaymentMessage has already re-decoded m and checked it against the allowlist.
        msg("Approve the payment in " + sel.name + ". Check the amount and the recipient " + short(C.SALES_SOL) + ".");
        return send(m, ctx);
      })
      .then(function (sig) {
        paidOrders[req.orderId] = sig; showSent(sig);
        return watch(sig);
      })
      .catch(function (e) { msg("Payment not sent: " + (e && e.message ? e.message : "declined"), "err"); })
      .then(function () { busy = false; renderState(); });
  }
  function send(m, ctx) {
    var x = sel, tx = C.serializeUnsigned(m);
    if (x.kind === "standard") {
      var chain = C.chainId(cfg), f = x.w.features;
      if (f["solana:signAndSendTransaction"]) {
        return f["solana:signAndSendTransaction"].signAndSendTransaction({ account: account.acct, chain: chain, transaction: tx })
          .then(function (out) { var o = Array.isArray(out) ? out[0] : out; return C.b58encode(o.signature); });
      }
      return f["solana:signTransaction"].signTransaction({ account: account.acct, chain: chain, transaction: tx })
        .then(function (out) {
          var signed = (Array.isArray(out) ? out[0] : out).signedTransaction;
          var parts = C.messageFromTx(signed);
          return C.verifyPaymentMessage(parts.message, ctx, { allowComputeBudget: true }).then(function () {
            var b64 = btoa(String.fromCharCode.apply(null, signed));
            return rpc("sendTransaction", [b64, { encoding: "base64", preflightCommitment: "confirmed" }]);
          });
        });
    }
    if (x.kind === "phantom-legacy") {
      return x.w.request({ method: "signAndSendTransaction", params: { message: C.b58encode(m) } })
        .then(function (r) { return String(r.signature); });
    }
    return Promise.reject(new Error("unsupported wallet"));
  }
  function explorer(sig) {
    if (cfg.cluster === "mainnet-beta") return "https://solscan.io/tx/" + sig;
    if (cfg.cluster === "devnet") return "https://solscan.io/tx/" + sig + "?cluster=devnet";
    return null;
  }
  function showSent(sig) {
    var box = $("wp-sent"); box.hidden = false; box.textContent = "";
    box.appendChild(el("p", null, "Payment sent for order " + req.orderId + "."));
    var p = el("p", null, "Transaction: "), code = el("code", null, sig); p.appendChild(code); box.appendChild(p);
    var url = explorer(sig);
    if (url) { var a = el("a", null, "View on Solscan"); a.href = url; a.rel = "noopener"; a.target = "_blank"; box.appendChild(el("p")).appendChild(a); }
    box.appendChild(el("p", "muted small", "We confirm finalized payments and email you at the delivery address for this order. Keep this transaction ID. Questions? support@solwhalelabs.com"));
    msg("Sent. Waiting for the network to confirm…", "ok");
    // For the online order form (assets/order-form.js): order ID and signature only.
    try { document.dispatchEvent(new CustomEvent("swl:paid", { detail: { orderId: req.orderId, signature: sig, explorer: url || null } })); } catch (_) {}
  }
  function watch(sig) {
    var n = 0;
    return new Promise(function (resolve) {
      (function tick() {
        rpc("getSignatureStatuses", [[sig]]).then(function (r) {
          var s = r && r.value && r.value[0];
          if (s && s.err) { msg("The network reports this transaction failed. Nothing was paid; you can try again or use the manual steps.", "err"); delete paidOrders[req.orderId]; return resolve(); }
          if (s && (s.confirmationStatus === "confirmed" || s.confirmationStatus === "finalized")) { msg("Confirmed on-chain (" + s.confirmationStatus + ").", "ok"); return resolve(); }
          if (++n > 30) { msg("Sent. Confirmation is taking a while; check the transaction link.", "ok"); return resolve(); }
          setTimeout(tick, 2000);
        }).catch(function () { if (++n > 30) return resolve(); setTimeout(tick, 2000); });
      })();
    });
  }

  // ---- EVM (disabled; kept for when the poller watches EVM) ----
  if (EVM_PAY_ENABLED) {
    // EIP-6963 discovery: window "eip6963:announceProvider" events after "eip6963:requestProvider".
    // Methods used if enabled: eth_requestAccounts, eth_chainId, wallet_switchEthereumChain, eth_sendTransaction.
    window.addEventListener("eip6963:announceProvider", function () {});
    window.dispatchEvent(new Event("eip6963:requestProvider"));
  }

  // ---- init ----
  function init(c) {
    cfg = c;
    try { C.assertSalesRecipient(cfg.recipient); C.chainId(cfg); if (cfg.cluster === "mainnet-beta") C.expectedUsdcMint(cfg); }
    catch (e) { root.hidden = true; return; } // wrong recipient or cluster: no wallet button at all
    root.hidden = false;
    $("wp-connect").addEventListener("click", openPicker);
    $("wp-close").addEventListener("click", closePicker);
    $("wp-disconnect").addEventListener("click", disconnect);
    $("wp-pay").addEventListener("click", pay);
    $("wp-link").addEventListener("input", function () { readLink(false); });
    var h = location.hash;
    if (h.indexOf("#pay=") === 0) {
      try {
        $("wp-link").value = decodeURIComponent(h.slice(5)); readLink(false);
        // Opened from an "Open in wallet" link: the page CSS hides this card outside the order panel, so show it here.
        if (window.getComputedStyle && getComputedStyle(root).display === "none") root.style.display = "block";
        root.scrollIntoView();
      } catch (_) {}
    }
    renderState();
    // Header wallet (window.SWLWallet, from the deferred /assets/wallet.js): adopt it for the pay step.
    function adopt() { var H = window.SWLWallet, g = H && H.getWallet(); if (g && (g.kind === "phantom-legacy" || (g.kind === "standard" && isSolanaWallet(g.w)))) { sel = { kind: g.kind, name: g.name, icon: g.icon, w: g.w, header: true }; account = { address: H.getAddress(), acct: g.account }; } else if (sel && sel.header) { sel = null; account = null; } renderState(); }
    window.addEventListener("swl:wallet", adopt); adopt();
    // The page's own Connect button keeps the checkout picker (60-second timeout, Retry, open-in-wallet links); the header picker is not wired to it on purpose.
    ready = true;
    if (pending) { var p = pending; pending = null; loadOrder(p[0], p[1]); }
  }
  // Used by assets/order-form.js: load the payment request the order Worker returned. The link
  // goes through exactly the same checks as a pasted link (Sales recipient, USDC mint, order-ID
  // memo, this page's price list and caps, live SOL price band).
  var ready = false, pending = null;
  // quoted: { id, name, usdc } for a quoted product (Contract Check Custom). Allowed only when this
  // page's config.json sets "allow_quoted": true; the price is still bounded by the page caps.
  function loadOrder(link, quoted) {
    if (!ready) { pending = [link, quoted]; return; }
    reqCfg = null;
    if (quoted && cfg.allow_quoted === true && typeof quoted.usdc === "string" && /^\d{1,4}\.\d{2}$/.test(quoted.usdc)) {
      reqCfg = Object.assign({}, cfg, { tiers: (cfg.tiers || []).concat([{ id: String(quoted.id), name: String(quoted.name), prices: { USDC: quoted.usdc } }]) });
    }
    $("wp-link").value = link; readLink(true);
  }
  window.SWLWalletPay = Object.freeze({ loadOrder: loadOrder });
  fetch("config.json", { credentials: "omit" }).then(function (r) { return r.json(); }).then(init)
    .catch(function () { root.hidden = true; });
})();
