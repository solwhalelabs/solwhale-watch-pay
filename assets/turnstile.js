/*! SolWhale checkout: Cloudflare Turnstile loader v1.0.0 (MIT, SolWhale Labs).
 *
 * The order service checks a Turnstile token on every order. This file puts the widget on a form.
 * It reads "turnstile_sitekey" from the page's config.json (the site key is public, not a secret).
 * Until config.json holds a real key (it starts with 0x; Cloudflare's 1x/2x/3x test keys also work for local tests) nothing is loaded and no widget shows;
 * the order service only enforces the check once its own secret is set.
 *
 * When a key is set, the only third-party code the page loads is Cloudflare's challenge script
 * from challenges.cloudflare.com. The widget writes its token into the form's hidden field
 * "cf-turnstile-response", which order-form.js and cc.js send as turnstile_token.
 * Tokens work once, so every order request resets the widget (resetAll).
 */
(function () {
  "use strict";
  var KEY_RE = /^[0-3]x[0-9A-Za-z_-]{16,64}$/;   // real keys start 0x; Cloudflare test keys start 1x, 2x, 3x
  var API = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
  var keyP = null, apiP = null, boxes = [];

  function siteKey() {
    if (!keyP) keyP = fetch("config.json", { credentials: "omit" })
      .then(function (r) { return r.json(); })
      .then(function (c) { var k = c && c.turnstile_sitekey; return typeof k === "string" && KEY_RE.test(k) ? k : ""; })
      .catch(function () { return ""; });
    return keyP;
  }
  function loadApi() {
    if (window.turnstile) return Promise.resolve(window.turnstile);
    if (!apiP) apiP = new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = API; s.async = true; s.defer = true;
      s.onload = function () { window.turnstile ? resolve(window.turnstile) : reject(new Error("no turnstile")); };
      s.onerror = function () { apiP = null; reject(new Error("turnstile script blocked")); };
      document.head.appendChild(s);
    });
    return apiP;
  }
  function form(box) { return box.closest ? box.closest("form") : null; }
  function tokenOf(f) { var i = f && f.querySelector('input[name="cf-turnstile-response"]'); return i ? i.value : ""; }

  // box: an empty element inside a <form>. Shown and filled only when a site key is configured.
  function mount(box) {
    if (!box) return Promise.resolve(false);
    return siteKey().then(function (key) {
      if (!key) return false;
      return loadApi().then(function (ts) {
        box.hidden = false;
        var id = ts.render(box, { sitekey: key, theme: "auto" });
        boxes.push({ box: box, id: id });
        return true;
      });
    }).catch(function () { return false; });
  }
  // True when this form shows a widget that has not produced a token yet.
  function pending(f) {
    return boxes.some(function (b) { return form(b.box) === f && !tokenOf(f); });
  }
  function resetAll() {
    boxes.forEach(function (b) { try { window.turnstile.reset(b.id); } catch (e) { /* widget gone */ } });
  }
  window.SWLTurnstile = Object.freeze({ mount: mount, pending: pending, resetAll: resetAll, KEY_RE: KEY_RE });
})();
