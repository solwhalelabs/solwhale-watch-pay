/*! SolWhale Watch wallet-pay core v1.0.0 (MIT, SolWhale Labs). Hand-written, no third-party code.
 *
 * Pure functions for the "Connect only to pay" flow:
 *   - parse a Solana Pay transfer link for an order (from the order service),
 *   - assert the recipient is the approved Sales address (hardcoded below),
 *   - build ONE plain transfer (SystemProgram.transfer for SOL, SPL transferChecked for USDC,
 *     plus an idempotent create of the Sales USDC token account only if it is missing),
 *     carrying the order-ID memo and the Solana Pay reference as a read-only non-signer key,
 *   - decode the built message again and check it against an instruction allowlist before sending.
 * Nothing here talks to a wallet, stores anything, or signs anything.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.SWLPayCore = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // ---- Approved recipients (must match config.json "recipient"; any other value is refused) ----
  var SALES_SOL = "EswD7FenHrwKLHpfNkEXZctd1Luz5yLKEsUjFv1TCA4H";
  var SALES_EVM = "0x672791c02ff009e8ba37A4C59ed9E2e0F67D201d";
  var MAINNET_USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";
  var USDC_DECIMALS = 6, SOL_DECIMALS = 9;
  // Amount caps: a link above the top tier is refused (refunds are reviewed case by case, so a crafted link must not
  // prefill a large payment). Top tier is 12 USDC; SOL cap leaves margin over 12 USDC at current rates.
  var MAX_USDC_ATOMIC = 12000000n;     // 12 USDC   (default cap: the largest Watch product)
  var MAX_SOL_LAMPORTS = 500000000n;   // 0.5 SOL
  // A page's config.json may raise its caps (Contract Check: "caps": {"USDC": "5000.00", "SOL": "100"}),
  // never above these hard ceilings.
  var HARD_MAX_USDC_ATOMIC = 5000000000n;     // 5,000 USDC (largest Contract Check Custom quote)
  var HARD_MAX_SOL_LAMPORTS = 100000000000n;  // 100 SOL
  // The amount must come from the product config: USDC must equal a tier price exactly; a SOL quote
  // must sit within SOL_BAND_MIN..SOL_BAND_MAX of a tier price converted at the live SOL/USD price.
  var SOL_BAND_MIN = 0.5, SOL_BAND_MAX = 2;
  // Live SOL/USD: the same on-chain source as the poller's quote (Raydium AMM v4 SOL/USDC pool reserves).
  var RAYDIUM_SOL_VAULT = "DQyrAcCrDXQ7NeoqGgDCZwBvWDcYmFCjSb9JtteuvPpz";
  var RAYDIUM_USDC_VAULT = "HLmqeL62xR1QoZ1HKKbXRrdN1p3phKpxRMb2VVopvBBz";

  var SYSTEM_PROGRAM = "11111111111111111111111111111111";
  var TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA";
  var ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL";
  var MEMO_PROGRAM = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr";
  var ORDER_ID_RE = /^SWP-[A-Z0-9]{6,16}$/;

  function PayError(msg) { var e = new Error(msg); e.name = "PayError"; return e; }

  // ---- base58 ----
  var ALPHA = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
  var AMAP = {}; for (var ai = 0; ai < ALPHA.length; ai++) AMAP[ALPHA[ai]] = ai;
  function b58encode(bytes) {
    var digits = [];
    for (var i = 0; i < bytes.length; i++) {
      var carry = bytes[i];
      for (var j = 0; j < digits.length; j++) { carry += digits[j] << 8; digits[j] = carry % 58; carry = (carry / 58) | 0; }
      while (carry) { digits.push(carry % 58); carry = (carry / 58) | 0; }
    }
    var out = "";
    for (var k = 0; k < bytes.length && bytes[k] === 0; k++) out += "1";
    for (var q = digits.length - 1; q >= 0; q--) out += ALPHA[digits[q]];
    return out;
  }
  function b58decode(str) {
    if (typeof str !== "string" || !str.length) throw PayError("empty base58 string");
    var bytes = [];
    for (var i = 0; i < str.length; i++) {
      var carry = AMAP[str[i]];
      if (carry === undefined) throw PayError("invalid base58 character");
      for (var j = 0; j < bytes.length; j++) { carry += bytes[j] * 58; bytes[j] = carry & 0xff; carry >>= 8; }
      while (carry) { bytes.push(carry & 0xff); carry >>= 8; }
    }
    for (var k = 0; k < str.length && str[k] === "1"; k++) bytes.push(0);
    return Uint8Array.from(bytes.reverse());
  }
  function pubkeyBytes(addr) {
    var b = b58decode(addr);
    if (b.length !== 32) throw PayError("not a 32-byte Solana address");
    return b;
  }
  function isPubkey(addr) { try { pubkeyBytes(addr); return true; } catch (e) { return false; } }

  // ---- recipient assert ----
  function assertSalesRecipient(addr) {
    if (addr !== SALES_SOL) throw PayError("refusing to pay: recipient is not the approved Sales address");
    pubkeyBytes(addr);
    return addr;
  }
  function assertSalesRecipientEvm(addr) {
    if (typeof addr !== "string" || addr.toLowerCase() !== SALES_EVM.toLowerCase())
      throw PayError("refusing to pay: EVM recipient is not the approved Sales address");
    return SALES_EVM;
  }

  // ---- amounts ----
  function toAtomic(str, decimals) {
    if (typeof str !== "string" || !/^\d+(\.\d+)?$/.test(str)) throw PayError("amount is not a plain decimal number");
    var parts = str.split("."), frac = parts[1] || "";
    if (frac.length > decimals) throw PayError("amount has more decimals than the token allows");
    var v = BigInt(parts[0] + frac.padEnd(decimals, "0"));
    if (v <= 0n) throw PayError("amount must be positive");
    if (v > 0xffffffffffffffffn) throw PayError("amount too large");
    return v;
  }
  function fromAtomic(v, decimals) {
    var s = v.toString().padStart(decimals + 1, "0");
    var i = s.slice(0, s.length - decimals), f = s.slice(s.length - decimals).replace(/0+$/, "");
    return f ? i + "." + f : i;
  }

  // ---- Solana Pay link parsing ----
  // cfg: the page's config.json ({recipient, usdc_mint, cluster}).
  function parseSolanaPayLink(link, cfg) {
    if (!cfg) throw PayError("config not loaded");
    assertSalesRecipient(cfg.recipient);
    link = String(link || "").trim();
    var m = /^solana:([1-9A-HJ-NP-Za-km-z]{32,44})\?(.*)$/.exec(link);
    if (!m) throw PayError("this is not a Solana Pay transfer link (it should start with solana:)");
    assertSalesRecipient(m[1]);
    var q = new URLSearchParams(m[2]);
    var allowed = { "amount": 1, "spl-token": 1, "reference": 1, "label": 1, "message": 1, "memo": 1 };
    q.forEach(function (_v, k) { if (!allowed[k]) throw PayError("unexpected link field: " + k); });
    ["amount", "spl-token", "memo", "label", "message"].forEach(function (k) {
      if (q.getAll(k).length > 1) throw PayError("link has more than one " + k);
    });
    var memo = q.get("memo");
    if (!memo || !ORDER_ID_RE.test(memo)) throw PayError("the link has no valid order ID memo (SWP-...)");
    var refs = q.getAll("reference");
    if (refs.length > 1) throw PayError("link has more than one reference");
    var reference = refs[0] || null;
    if (reference !== null) {
      pubkeyBytes(reference);
      if (reference === SALES_SOL) throw PayError("reference must not be the recipient");
    }
    var spl = q.get("spl-token");
    var currency, mint = null, decimals;
    if (spl) {
      var expectMint = expectedUsdcMint(cfg);
      if (spl !== expectMint) throw PayError("the link's token is not the USDC mint this checkout accepts");
      currency = "USDC"; mint = spl; decimals = USDC_DECIMALS;
    } else { currency = "SOL"; decimals = SOL_DECIMALS; }
    var amountStr = q.get("amount");
    if (!amountStr) throw PayError("the link has no amount");
    var atomic = toAtomic(amountStr, decimals);
    assertUnderCap(currency, atomic, cfg);
    var out = { recipient: m[1], currency: currency, mint: mint, decimals: decimals, amount: amountStr,
             amountAtomic: atomic, reference: reference, orderId: memo, tier: null };
    if (currency === "USDC") out.tier = matchUsdcTier(cfg, atomic);
    return out;
  }
  function capFor(currency, cfg) {
    var def = currency === "USDC" ? MAX_USDC_ATOMIC : currency === "SOL" ? MAX_SOL_LAMPORTS : null;
    var hard = currency === "USDC" ? HARD_MAX_USDC_ATOMIC : HARD_MAX_SOL_LAMPORTS;
    var v = cfg && cfg.caps && cfg.caps[currency];
    if (def === null || typeof v !== "string") return def;
    var c; try { c = toAtomic(v, currency === "USDC" ? USDC_DECIMALS : SOL_DECIMALS); } catch (e) { return def; }
    return c > hard ? hard : c;
  }
  function assertUnderCap(currency, atomic, cfg) {
    var cap = capFor(currency, cfg);
    if (cap === null) throw PayError("unsupported currency");
    if (typeof atomic !== "bigint" || atomic > cap)
      throw PayError("refusing to pay: the amount is above the largest order (" + fromAtomic(cap, currency === "USDC" ? USDC_DECIMALS : SOL_DECIMALS) + " " + currency + "). Check the amount shown for your order.");
    return atomic;
  }
  function tierUsdcAtomic(t) {
    var p = t && t.prices && t.prices.USDC;
    if (typeof p !== "string") return null;
    try { return toAtomic(p, USDC_DECIMALS); } catch (e) { return null; }
  }
  function tiers(cfg) { return (cfg && Array.isArray(cfg.tiers)) ? cfg.tiers : []; }
  // USDC: the amount must be EXACTLY one of the config tier prices.
  function matchUsdcTier(cfg, atomic) {
    var hit = tiers(cfg).filter(function (t) { return tierUsdcAtomic(t) === atomic; })[0];
    if (!hit) throw PayError("refusing to pay: " + fromAtomic(atomic, USDC_DECIMALS) + " USDC is not the price of any product. Check the amount shown for your order.");
    return { id: hit.id, name: hit.name, usdc: hit.prices.USDC };
  }
  // SOL: within the band of a tier price at solUsd (USD per SOL). Returns the closest tier, or throws.
  // solUsd null/invalid => no band check possible; caller shows a warning (cap still applies).
  function matchSolTier(cfg, lamports, solUsd) {
    assertUnderCap("SOL", lamports, cfg);
    if (!(typeof solUsd === "number" && isFinite(solUsd) && solUsd > 0)) return { tier: null, priceChecked: false };
    var best = null;
    tiers(cfg).forEach(function (t) {
      var u = tierUsdcAtomic(t); if (u === null) return;
      var expected = Number(u) / 1e6 / solUsd * 1e9;          // lamports for this tier at solUsd
      var ratio = Number(lamports) / expected;
      if (ratio >= SOL_BAND_MIN && ratio <= SOL_BAND_MAX) {
        var dist = Math.abs(Math.log(ratio));
        if (!best || dist < best.dist) best = { dist: dist, ratio: ratio, t: t };
      }
    });
    if (!best) throw PayError("refusing to pay: " + fromAtomic(lamports, SOL_DECIMALS) + " SOL does not match any product price at the current SOL price. Check the amount shown for your order.");
    return { tier: { id: best.t.id, name: best.t.name, usdc: best.t.prices.USDC }, priceChecked: true, ratio: best.ratio, solUsd: solUsd };
  }
  // Token amount from a jsonParsed account (getMultipleAccounts value item) or a getTokenAccountBalance result.
  function tokenAmountOf(x) {
    if (!x) return null;
    var ta = (x.value && x.value.uiAmountString !== undefined) ? x.value
      : (x.data && x.data.parsed && x.data.parsed.info && x.data.parsed.info.tokenAmount) || null;
    return ta && typeof ta.amount === "string" ? ta : (ta && ta.uiAmountString !== undefined ? ta : null);
  }
  // Price from the two Raydium vault accounts (jsonParsed). null if unusable.
  function solUsdFromVaults(solRes, usdcRes) {
    try {
      var s = parseFloat(tokenAmountOf(solRes).uiAmountString), u = parseFloat(tokenAmountOf(usdcRes).uiAmountString);
      if (!(s > 0 && u > 0)) return null;
      var p = u / s; return (isFinite(p) && p > 1 && p < 100000) ? p : null;
    } catch (e) { return null; }
  }
  // Full amount policy, used by build and verify too. solCheck: result of matchSolTier, or undefined.
  function assertAmountAllowed(cfg, req, solCheck) {
    assertUnderCap(req.currency, req.amountAtomic, cfg);
    if (req.currency === "USDC") return matchUsdcTier(cfg, req.amountAtomic);
    if (!solCheck) throw PayError("SOL amount has not been checked against the product prices");
    if (solCheck.priceChecked) return matchSolTier(cfg, req.amountAtomic, solCheck.solUsd).tier;
    return null; // no live price: cap only (the page shows a warning)
  }
  function expectedUsdcMint(cfg) {
    if (cfg.cluster === "mainnet-beta") {
      if (cfg.usdc_mint !== MAINNET_USDC_MINT) throw PayError("config usdc_mint is not mainnet USDC");
      return MAINNET_USDC_MINT;
    }
    // Test clusters only (no real funds): the test mint comes from the test-only config.
    if (cfg.cluster === "devnet" || cfg.cluster === "localnet") { pubkeyBytes(cfg.usdc_mint); return cfg.usdc_mint; }
    throw PayError("unsupported cluster");
  }
  function chainId(cfg) {
    if (cfg.cluster === "mainnet-beta") return "solana:mainnet";
    if (cfg.cluster === "devnet") return "solana:devnet";
    if (cfg.cluster === "localnet") return "solana:localnet";
    throw PayError("unsupported cluster");
  }

  // ---- ed25519 on-curve check (for program-derived addresses) ----
  var P = (1n << 255n) - 19n;
  function mod(a) { var r = a % P; return r >= 0n ? r : r + P; }
  function pow(b, e) { var r = 1n; b = mod(b); while (e > 0n) { if (e & 1n) r = mod(r * b); b = mod(b * b); e >>= 1n; } return r; }
  var D = mod(-121665n * pow(121666n, P - 2n));
  var SQRT_M1 = pow(2n, (P - 1n) / 4n);
  function isOnCurve(bytes) {
    var y = 0n;
    for (var i = 31; i >= 0; i--) y = (y << 8n) | BigInt(i === 31 ? bytes[i] & 0x7f : bytes[i]);
    var sign = (bytes[31] & 0x80) !== 0;
    if (y >= P) return false;
    var y2 = mod(y * y), u = mod(y2 - 1n), v = mod(D * y2 + 1n);
    var v3 = mod(v * v * v), v7 = mod(v3 * v3 * v);
    var x = mod(u * v3 * pow(mod(u * v7), (P - 5n) / 8n));
    var vx2 = mod(v * x * x);
    if (vx2 === u) { /* ok */ } else if (vx2 === mod(-u)) { x = mod(x * SQRT_M1); } else return false;
    if (x === 0n && sign) return false;
    return true;
  }
  function concat(arrs) {
    var n = 0; arrs.forEach(function (a) { n += a.length; });
    var out = new Uint8Array(n), o = 0;
    arrs.forEach(function (a) { out.set(a, o); o += a.length; });
    return out;
  }
  var enc = new TextEncoder();
  function sha256(bytes) {
    var c = (typeof crypto !== "undefined" && crypto.subtle) ? crypto : null;
    if (!c) throw PayError("WebCrypto is not available");
    return c.subtle.digest("SHA-256", bytes).then(function (h) { return new Uint8Array(h); });
  }
  function findProgramAddress(seeds, programId) {
    var prog = pubkeyBytes(programId), tag = enc.encode("ProgramDerivedAddress");
    function tryNonce(n) {
      if (n < 0) return Promise.reject(PayError("no viable program address"));
      return sha256(concat(seeds.concat([Uint8Array.of(n), prog, tag]))).then(function (h) {
        return isOnCurve(h) ? tryNonce(n - 1) : b58encode(h);
      });
    }
    return tryNonce(255);
  }
  function associatedTokenAddress(owner, mint) {
    return findProgramAddress([pubkeyBytes(owner), pubkeyBytes(TOKEN_PROGRAM), pubkeyBytes(mint)], ATA_PROGRAM);
  }

  // ---- legacy transaction message ----
  function compactU16(n) { var out = []; for (;;) { var b = n & 0x7f; n >>= 7; if (n) out.push(b | 0x80); else { out.push(b); return out; } } }
  function readCompactU16(buf, o) { var v = 0, s = 0, b; do { b = buf[o.i++]; v |= (b & 0x7f) << s; s += 7; } while (b & 0x80); return v; }
  function u64le(v) { var out = new Uint8Array(8); for (var i = 0; i < 8; i++) { out[i] = Number(v & 0xffn); v >>= 8n; } return out; }
  function readU64le(b, off) { var v = 0n; for (var i = 7; i >= 0; i--) v = (v << 8n) | BigInt(b[off + i]); return v; }

  function compileMessage(feePayer, instructions, recentBlockhash) {
    var metas = {}; var order = [];
    function add(k, s, w) {
      if (!metas[k]) { metas[k] = { pubkey: k, isSigner: false, isWritable: false }; order.push(k); }
      metas[k].isSigner = metas[k].isSigner || s; metas[k].isWritable = metas[k].isWritable || w;
    }
    add(feePayer, true, true);
    instructions.forEach(function (ix) {
      ix.keys.forEach(function (k) { add(k.pubkey, k.isSigner, k.isWritable); });
      add(ix.programId, false, false);
    });
    var list = order.map(function (k) { return metas[k]; });
    var groups = [[], [], [], []];
    list.forEach(function (m) { groups[(m.isSigner ? 0 : 2) + (m.isWritable ? 0 : 1)].push(m); });
    // fee payer stays first in group 0
    var keys = groups[0].concat(groups[1], groups[2], groups[3]);
    var idx = {}; keys.forEach(function (m, i) { idx[m.pubkey] = i; });
    var bytes = [groups[0].length + groups[1].length, groups[1].length, groups[3].length];
    bytes = bytes.concat(compactU16(keys.length));
    var parts = [Uint8Array.from(bytes)];
    keys.forEach(function (m) { parts.push(pubkeyBytes(m.pubkey)); });
    parts.push(pubkeyBytes(recentBlockhash));
    parts.push(Uint8Array.from(compactU16(instructions.length)));
    instructions.forEach(function (ix) {
      var head = [idx[ix.programId]].concat(compactU16(ix.keys.length));
      ix.keys.forEach(function (k) { head.push(idx[k.pubkey]); });
      head = head.concat(compactU16(ix.data.length));
      parts.push(Uint8Array.from(head)); parts.push(ix.data);
    });
    return concat(parts);
  }
  function decodeMessage(msg) {
    var o = { i: 0 };
    if (msg[0] & 0x80) throw PayError("versioned messages are not used by this checkout");
    var header = { numRequiredSignatures: msg[o.i++], numReadonlySigned: msg[o.i++], numReadonlyUnsigned: msg[o.i++] };
    var nk = readCompactU16(msg, o), keys = [];
    for (var i = 0; i < nk; i++) { keys.push(b58encode(msg.slice(o.i, o.i + 32))); o.i += 32; }
    var blockhash = b58encode(msg.slice(o.i, o.i + 32)); o.i += 32;
    var ni = readCompactU16(msg, o), ixs = [];
    for (var j = 0; j < ni; j++) {
      var pid = msg[o.i++], na = readCompactU16(msg, o), accts = [];
      for (var a = 0; a < na; a++) accts.push(msg[o.i++]);
      var dl = readCompactU16(msg, o), data = msg.slice(o.i, o.i + dl); o.i += dl;
      ixs.push({ programIndex: pid, accounts: accts, data: data });
    }
    if (o.i !== msg.length) throw PayError("trailing bytes in message");
    function writable(i) {
      var ns = header.numRequiredSignatures;
      if (i < ns) return i < ns - header.numReadonlySigned;
      return i < nk - header.numReadonlyUnsigned;
    }
    return {
      header: header, keys: keys, recentBlockhash: blockhash,
      instructions: ixs.map(function (ix) {
        return { programId: keys[ix.programIndex], accounts: ix.accounts.map(function (k) {
          return { pubkey: keys[k], isSigner: k < header.numRequiredSignatures, isWritable: writable(k) }; }), data: ix.data };
      })
    };
  }

  // ---- instruction builders ----
  function memoIx(orderId) { return { programId: MEMO_PROGRAM, keys: [], data: enc.encode(orderId) }; }
  function refKeys(reference) { return reference ? [{ pubkey: reference, isSigner: false, isWritable: false }] : []; }

  // ctx: { payer, req (from parseSolanaPayLink), cfg, recentBlockhash, recipientAtaExists (USDC) }
  function buildPaymentMessage(ctx) {
    var req = ctx.req, cfg = ctx.cfg;
    assertSalesRecipient(cfg.recipient); assertSalesRecipient(req.recipient);
    if (req.recipient !== cfg.recipient) throw PayError("link recipient does not match config");
    pubkeyBytes(ctx.payer);
    if (ctx.payer === SALES_SOL) throw PayError("payer and recipient are the same");
    if (req.reference === ctx.payer) throw PayError("reference must not be the payer");
    assertAmountAllowed(cfg, req, ctx.solCheck);
    var ixsP;
    if (req.currency === "SOL") {
      var data = concat([Uint8Array.of(2, 0, 0, 0), u64le(req.amountAtomic)]);
      ixsP = Promise.resolve([memoIx(req.orderId), { programId: SYSTEM_PROGRAM, data: data,
        keys: [{ pubkey: ctx.payer, isSigner: true, isWritable: true }, { pubkey: SALES_SOL, isSigner: false, isWritable: true }].concat(refKeys(req.reference)) }]);
    } else {
      var mint = expectedUsdcMint(cfg);
      if (req.mint !== mint) throw PayError("mint mismatch");
      ixsP = Promise.all([associatedTokenAddress(ctx.payer, mint), associatedTokenAddress(SALES_SOL, mint)]).then(function (a) {
        var src = a[0], dst = a[1], out = [];
        if (!ctx.recipientAtaExists) {
          out.push({ programId: ATA_PROGRAM, data: Uint8Array.of(1), keys: [
            { pubkey: ctx.payer, isSigner: true, isWritable: true }, { pubkey: dst, isSigner: false, isWritable: true },
            { pubkey: SALES_SOL, isSigner: false, isWritable: false }, { pubkey: mint, isSigner: false, isWritable: false },
            { pubkey: SYSTEM_PROGRAM, isSigner: false, isWritable: false }, { pubkey: TOKEN_PROGRAM, isSigner: false, isWritable: false }] });
        }
        out.push(memoIx(req.orderId));
        out.push({ programId: TOKEN_PROGRAM, data: concat([Uint8Array.of(12), u64le(req.amountAtomic), Uint8Array.of(USDC_DECIMALS)]), keys: [
          { pubkey: src, isSigner: false, isWritable: true }, { pubkey: mint, isSigner: false, isWritable: false },
          { pubkey: dst, isSigner: false, isWritable: true }, { pubkey: ctx.payer, isSigner: true, isWritable: false }].concat(refKeys(req.reference)) });
        return out;
      });
    }
    return ixsP.then(function (ixs) {
      var msg = compileMessage(ctx.payer, ixs, ctx.recentBlockhash);
      return verifyPaymentMessage(msg, ctx).then(function () { return msg; });
    });
  }

  // Decode a message and check it against the allowlist. Resolves true or rejects with PayError.
  // opts.allowComputeBudget: accept ComputeBudget instructions a wallet may add when it returns a signed tx.
  var COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111";
  function verifyPaymentMessage(msg, ctx, opts) {
    opts = opts || {};
    var req = ctx.req, cfg = ctx.cfg;
    return Promise.resolve().then(function () {
      assertSalesRecipient(cfg.recipient);
      assertAmountAllowed(cfg, req, ctx.solCheck);
      var d = decodeMessage(msg);
      if (d.header.numRequiredSignatures !== 1) throw PayError("only the buyer may sign");
      if (d.keys[0] !== ctx.payer) throw PayError("fee payer is not the connected wallet");
      var mint = req.currency === "USDC" ? expectedUsdcMint(cfg) : null;
      return (mint ? Promise.all([associatedTokenAddress(ctx.payer, mint), associatedTokenAddress(SALES_SOL, mint)]) : Promise.resolve([null, null])).then(function (atas) {
        var src = atas[0], dst = atas[1], transfers = 0, memos = 0, creates = 0;
        function k(ix, i) { return ix.accounts[i] && ix.accounts[i].pubkey; }
        function refOk(ix, n) {
          if (req.reference) {
            if (ix.accounts.length !== n + 1 || k(ix, n) !== req.reference || ix.accounts[n].isSigner || ix.accounts[n].isWritable)
              throw PayError("reference key missing or not read-only");
          } else if (ix.accounts.length !== n) throw PayError("unexpected extra accounts on transfer");
        }
        d.instructions.forEach(function (ix) {
          if (ix.programId === MEMO_PROGRAM) {
            if (ix.accounts.length || new TextDecoder().decode(ix.data) !== req.orderId) throw PayError("memo is not the order ID");
            memos++;
          } else if (ix.programId === SYSTEM_PROGRAM) {
            if (req.currency !== "SOL") throw PayError("unexpected System instruction");
            if (ix.data.length !== 12 || ix.data[0] !== 2 || ix.data[1] || ix.data[2] || ix.data[3]) throw PayError("System instruction is not a transfer");
            if (k(ix, 0) !== ctx.payer || k(ix, 1) !== SALES_SOL) throw PayError("SOL transfer is not payer -> Sales");
            if (readU64le(ix.data, 4) !== req.amountAtomic) throw PayError("SOL amount does not match the order");
            refOk(ix, 2); transfers++;
          } else if (ix.programId === TOKEN_PROGRAM) {
            if (req.currency !== "USDC") throw PayError("unexpected Token instruction");
            if (ix.data.length !== 10 || ix.data[0] !== 12 || ix.data[9] !== USDC_DECIMALS) throw PayError("Token instruction is not transferChecked");
            if (k(ix, 0) !== src || k(ix, 1) !== mint || k(ix, 2) !== dst || k(ix, 3) !== ctx.payer) throw PayError("USDC transfer is not payer -> Sales token account");
            if (readU64le(ix.data, 1) !== req.amountAtomic) throw PayError("USDC amount does not match the order");
            refOk(ix, 4); transfers++;
          } else if (ix.programId === ATA_PROGRAM) {
            if (req.currency !== "USDC" || ix.data.length !== 1 || ix.data[0] !== 1) throw PayError("ATA instruction is not create-idempotent");
            if (k(ix, 0) !== ctx.payer || k(ix, 1) !== dst || k(ix, 2) !== SALES_SOL || k(ix, 3) !== mint || k(ix, 4) !== SYSTEM_PROGRAM || k(ix, 5) !== TOKEN_PROGRAM)
              throw PayError("ATA create is not for the Sales USDC account");
            creates++;
          } else if (ix.programId === COMPUTE_BUDGET && opts.allowComputeBudget) {
            if (ix.accounts.length || (ix.data[0] !== 2 && ix.data[0] !== 3)) throw PayError("unexpected ComputeBudget instruction");
          } else {
            throw PayError("instruction for a program that is not allowed: " + ix.programId);
          }
        });
        if (transfers !== 1 || memos !== 1 || creates > 1) throw PayError("transaction must hold exactly one transfer and one memo");
        return true;
      });
    });
  }
  function serializeUnsigned(msg) { return concat([Uint8Array.of(1), new Uint8Array(64), msg]); }
  function messageFromTx(tx) {
    var o = { i: 0 }, n = readCompactU16(tx, o);
    return { message: tx.slice(o.i + 64 * n), signatures: n };
  }

  // ---- EVM (built but disabled in the UI: the payment poller does not watch EVM chains) ----
  function evmNativeTx(from, to, weiBig) {
    assertSalesRecipientEvm(to);
    if (!/^0x[0-9a-fA-F]{40}$/.test(from)) throw PayError("bad EVM from address");
    if (typeof weiBig !== "bigint" || weiBig <= 0n) throw PayError("bad EVM amount");
    return { from: from, to: SALES_EVM, value: "0x" + weiBig.toString(16), data: "0x" };
  }
  function evmTokenTransferTx(from, tokenContract, to, amountBig) {
    assertSalesRecipientEvm(to);
    if (!/^0x[0-9a-fA-F]{40}$/.test(from) || !/^0x[0-9a-fA-F]{40}$/.test(tokenContract)) throw PayError("bad EVM address");
    if (typeof amountBig !== "bigint" || amountBig <= 0n) throw PayError("bad EVM amount");
    var data = "0xa9059cbb" + SALES_EVM.slice(2).toLowerCase().padStart(64, "0") + amountBig.toString(16).padStart(64, "0");
    return { from: from, to: tokenContract, value: "0x0", data: data };
  }
  function verifyEvmTx(tx) {
    if (tx.data === "0x" || !tx.data) { assertSalesRecipientEvm(tx.to); return true; }
    if (!/^0xa9059cbb[0-9a-f]{128}$/.test(tx.data)) throw PayError("EVM call is not ERC-20 transfer()");
    if (tx.value && tx.value !== "0x0") throw PayError("token transfer must not carry value");
    assertSalesRecipientEvm("0x" + tx.data.slice(34, 74));
    return true;
  }

  return {
    SALES_SOL: SALES_SOL, SALES_EVM: SALES_EVM, MAINNET_USDC_MINT: MAINNET_USDC_MINT,
    MAX_USDC_ATOMIC: MAX_USDC_ATOMIC, MAX_SOL_LAMPORTS: MAX_SOL_LAMPORTS, assertUnderCap: assertUnderCap, capFor: capFor,
    HARD_MAX_USDC_ATOMIC: HARD_MAX_USDC_ATOMIC, HARD_MAX_SOL_LAMPORTS: HARD_MAX_SOL_LAMPORTS,
    SOL_BAND_MIN: SOL_BAND_MIN, SOL_BAND_MAX: SOL_BAND_MAX, RAYDIUM_SOL_VAULT: RAYDIUM_SOL_VAULT, RAYDIUM_USDC_VAULT: RAYDIUM_USDC_VAULT,
    matchUsdcTier: matchUsdcTier, matchSolTier: matchSolTier, solUsdFromVaults: solUsdFromVaults, tokenAmountOf: tokenAmountOf, assertAmountAllowed: assertAmountAllowed,
    PROGRAMS: { SYSTEM: SYSTEM_PROGRAM, TOKEN: TOKEN_PROGRAM, ATA: ATA_PROGRAM, MEMO: MEMO_PROGRAM },
    b58encode: b58encode, b58decode: b58decode, isPubkey: isPubkey, isOnCurve: isOnCurve,
    assertSalesRecipient: assertSalesRecipient, assertSalesRecipientEvm: assertSalesRecipientEvm,
    toAtomic: toAtomic, fromAtomic: fromAtomic, parseSolanaPayLink: parseSolanaPayLink, chainId: chainId,
    expectedUsdcMint: expectedUsdcMint, associatedTokenAddress: associatedTokenAddress,
    compileMessage: compileMessage, decodeMessage: decodeMessage,
    buildPaymentMessage: buildPaymentMessage, verifyPaymentMessage: verifyPaymentMessage,
    serializeUnsigned: serializeUnsigned, messageFromTx: messageFromTx,
    evmNativeTx: evmNativeTx, evmTokenTransferTx: evmTokenTransferTx, verifyEvmTx: verifyEvmTx
  };
});
