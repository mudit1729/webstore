/* Rangoli Stock — the shop's phone app.
 *
 * Plain JavaScript, no build step. The phone keeps its own copy of the stock
 * list, so scanning works with no signal. Every change (a sale, pieces moved,
 * a rack counted) goes into an outbox with its own reference and is sent when
 * there is a connection; the server applies each one once.
 */
(() => {
  'use strict';

  // ── storage ─────────────────────────────────────────────────────────
  const PREFIX = 'rs1:';
  const store = {
    get(key, fallback) {
      try {
        const raw = localStorage.getItem(PREFIX + key);
        return raw == null ? fallback : JSON.parse(raw);
      } catch (e) { return fallback; }
    },
    set(key, value) {
      try { localStorage.setItem(PREFIX + key, JSON.stringify(value)); } catch (e) { /* private mode or full */ }
    },
  };

  // ── helpers ─────────────────────────────────────────────────────────
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ESC[c]);
  const rupees = (paise) => Math.round((paise || 0) / 100);
  const inr = (paise) => (paise < 0 ? '−₹' : '₹') + Math.abs(rupees(paise)).toLocaleString('en-IN');
  const inrShort = (paise) => {
    const r = Math.abs((paise || 0) / 100);
    const sign = paise < 0 ? '−' : '';
    if (r >= 1e7) return sign + '₹' + (r / 1e7).toFixed(2).replace(/\.?0+$/, '') + ' Cr';
    if (r >= 1e5) return sign + '₹' + (r / 1e5).toFixed(1).replace(/\.0$/, '') + ' L';
    return inr(paise);
  };
  // GST on clothing: 5% when the piece is ₹2,500 or less before GST, else 18%.
  const gstRate = (paise) => (paise * 100 <= 250000 * 105 ? 5 : 18);
  const gstPart = (paise, rate) => paise - Math.round((paise * 100) / (100 + rate));
  const count = (n, one, many) => `${(n || 0).toLocaleString('en-IN')} ${n === 1 ? one : (many || one + 's')}`;
  const newRef = () => {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, '');
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  };
  const nowIso = () => new Date().toISOString();
  const istDate = (d) => new Date(new Date(d).getTime() + 5.5 * 3600e3).toISOString().slice(0, 10);
  const todayIST = () => istDate(Date.now());
  const fmtDay = (d, opts) => new Date(d).toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', ...opts });
  const fmtTime = (d) => new Date(d).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit' });
  const digits = (s) => String(s || '').replace(/\D/g, '');

  function normCode(raw) {
    let code = String(raw || '').trim().toUpperCase().replace(/\s+/g, '');
    if (/^\d{3,}-\d+$/.test(code)) code = 'D-' + code;
    else if (/^D\d/.test(code)) code = 'D-' + code.slice(1);
    return code;
  }

  const ICON = {
    back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 18l-6-6 6-6"/></svg>',
    sell: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8V5h3M17 5h3v3M20 16v3h-3M7 19H4v-3M8 9v6M11 9v6M14 9v6M17 9v6"/></svg>',
    add: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M12.5 11v7M9 14.5h7"/></svg>',
    show: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 10l9-6 9 6M5 10v10h14V10M9 20v-5h6v5"/></svg>',
    count: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 3h6v3H9zM7 4.5H5V21h14V4.5h-2M9 13l2 2 4-4"/></svg>',
    camera: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>',
    check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  };

  // ── state ───────────────────────────────────────────────────────────
  const freshSell = () => ({ items: [], phone: '', payment: 'CARD', where: null, done: null });
  const S = {
    pieces: store.get('pieces', {}),        // code → piece (c, d, t, s, p, k, st, l, tag)
    locations: store.get('locations', []),
    exhibitions: store.get('exhibitions', []),
    since: store.get('since', null),
    home: store.get('home', null),
    outbox: store.get('outbox', []),        // changes waiting to be sent
    notes: store.get('notes', []),          // problems reported back by the server
    sales: store.get('sales', {}),          // op ref → saved sale (bill number, link)
    sell: store.get('sell', null) || freshSell(),
    count: store.get('count', null),
    scan: store.get('scan', null),
    bill: store.get('bill', null),
    tags: store.get('tags', null),
    exList: store.get('exList', []),
    exDetail: store.get('exDetail', {}),
    shop: store.get('shop', null),
    printer: null,
    online: navigator.onLine !== false,
    busy: false,
    ui: {},
  };
  const save = (...keys) => keys.forEach((k) => store.set(k, S[k]));

  const loc = (id) => S.locations.find((l) => l.id === id);
  const locName = (id) => (loc(id) ? loc(id).name : 'no place yet');
  const shelfPlaces = () => S.locations.filter((l) => l.kind !== 'EXHIBITION' && l.active);
  const openShows = () => S.exhibitions.filter((e) => e.status === 'OPEN');
  const showByLocation = (id) => S.exhibitions.find((e) => e.location_id === id);
  const pieceLine = (p) => [p.t, p.s ? `size ${p.s}` : ''].filter(Boolean).join(' · ');

  // ── network ─────────────────────────────────────────────────────────
  class ApiError extends Error {
    constructor(message, status) { super(message); this.status = status; }
  }

  async function api(path, { method = 'GET', json, form } = {}) {
    const headers = { 'X-Stock-App': '1' };
    let body;
    if (json !== undefined) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(json); }
    if (form) body = form;
    let res;
    try {
      res = await fetch(path, { method, headers, body, credentials: 'same-origin', cache: 'no-store' });
    } catch (e) {
      setOnline(false);
      throw new ApiError('No connection right now.', 0);
    }
    setOnline(true);
    let data = {};
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    if (res.status === 401) {
      location.href = '/stock/login?next=/stock';
      throw new ApiError('Signed out', 401);
    }
    if (!res.ok) throw new ApiError(data.error || `Something went wrong (${res.status}).`, res.status);
    return data;
  }

  function setOnline(value) {
    if (S.online !== value) { S.online = value; paintStatus(); }
  }

  function applyLocal(op) {
    if (op.kind === 'sale') {
      op.items.forEach((i) => { const p = S.pieces[i.code]; if (p) p.st = 'SOLD'; });
    } else if (op.kind === 'move') {
      op.codes.forEach((c) => { const p = S.pieces[c]; if (p && p.st !== 'SOLD') { p.l = op.to_location_id; p.st = 'IN_STOCK'; } });
    } else if (op.kind === 'count') {
      const seen = new Set(op.codes);
      Object.values(S.pieces).forEach((p) => {
        if (p.l === op.location_id && p.st === 'IN_STOCK' && !seen.has(p.c)) p.st = 'MISSING';
      });
      op.codes.forEach((c) => { const p = S.pieces[c]; if (p && p.st !== 'SOLD') { p.l = op.location_id; p.st = 'IN_STOCK'; } });
    }
  }

  function queue(op) {
    S.outbox.push(op);
    applyLocal(op);
    save('outbox', 'pieces');
    paintStatus();
    syncNow({ home: false });
  }

  let flushing = null;
  function flush() {
    if (!flushing) flushing = doFlush().finally(() => { flushing = null; });
    return flushing;
  }

  async function doFlush() {
    if (!S.outbox.length) return false;
    S.busy = true;
    paintStatus();
    let failed = false;
    try {
      while (S.outbox.length) {
        const batch = S.outbox.slice(0, 25);
        const { results } = await api('/stock/api/ops', { method: 'POST', json: { ops: batch } });
        const done = new Set();
        (results || []).forEach((r) => {
          done.add(r.ref);
          if (r.kind === 'sale') S.sales[r.ref] = r.ok ? r.sale : { failed: r.error };
          if (!r.ok) {
            failed = true;
            S.notes.unshift({ id: r.ref, kind: 'bad', title: noteTitle(r, false), detail: r.error });
          } else if (r.problems && r.problems.length) {
            S.notes.unshift({ id: r.ref, kind: 'warn', title: noteTitle(r, true), detail: r.problems.join(' ') });
          }
        });
        S.outbox = S.outbox.filter((op) => !done.has(op.ref));
        S.notes = S.notes.slice(0, 30);
        const refs = Object.keys(S.sales);
        if (refs.length > 40) refs.slice(0, refs.length - 40).forEach((k) => delete S.sales[k]);
        save('outbox', 'notes', 'sales');
        if (!done.size) break;
      }
    } catch (e) {
      // Left in the outbox; sent on the next try.
    } finally {
      S.busy = false;
      paintStatus();
    }
    return failed;
  }

  function noteTitle(r, ok) {
    const what = { sale: 'Sale', move: 'Moving pieces', count: 'Stock count' }[r.kind] || 'A change';
    if (r.kind === 'sale' && ok && r.sale) return `Sale ${r.sale.bill_no}: check these`;
    if (r.kind === 'count' && ok) return `Count of ${r.location}: check these`;
    return ok ? `${what}: check these` : `${what} was not saved`;
  }

  async function pull(full) {
    const query = !full && S.since ? '?since=' + encodeURIComponent(S.since) : '';
    const data = await api('/stock/api/sync' + query);
    if (data.full) S.pieces = {};
    data.pieces.forEach((p) => { S.pieces[p.c] = p; });
    S.locations = data.locations;
    S.exhibitions = data.exhibitions;
    S.since = data.now;
    S.outbox.forEach(applyLocal);
    save('pieces', 'locations', 'exhibitions', 'since');
  }

  let syncing = null;
  function syncNow(opts) {
    if (!syncing) syncing = doSync(opts || {}).finally(() => { syncing = null; });
    return syncing;
  }

  async function doSync({ full = false, home = true }) {
    const failed = await flush();
    try {
      await pull(full || failed);
      if (home) { S.home = await api('/stock/api/home'); save('home'); }
    } catch (e) { /* offline: keep what we have */ }
    paintStatus();
    if (!busyTyping()) render();
  }

  // Don't redraw under someone's fingers: a redraw would close the keyboard
  // or wipe a half-filled form. The scan box is safe; render() refocuses it.
  function busyTyping() {
    const el = document.activeElement;
    if (el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) && el.id !== 'scan-input') return true;
    const screen = route();
    return (screen === 'exhibitions' && S.ui.newEx) || screen === 'more';
  }

  // ── feedback ────────────────────────────────────────────────────────
  let audio = null;
  function beep(ok) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      const osc = audio.createOscillator();
      const gain = audio.createGain();
      osc.type = ok ? 'sine' : 'square';
      osc.frequency.value = ok ? 1250 : 220;
      gain.gain.value = 0.07;
      osc.connect(gain);
      gain.connect(audio.destination);
      osc.start();
      osc.stop(audio.currentTime + (ok ? 0.08 : 0.25));
    } catch (e) { /* no sound */ }
    if (navigator.vibrate) navigator.vibrate(ok ? 30 : [60, 40, 60]);
  }

  let toastTimer = null;
  function toast(message, bad) {
    const el = document.getElementById('toast');
    el.textContent = message;
    el.className = 'toast' + (bad ? ' bad' : '');
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, bad ? 5000 : 3200);
  }

  function statusChip() {
    const waiting = S.outbox.length;
    if (!S.online && waiting) return `<button class="chip offline" id="status" data-act="sync"><span class="dot"></span>Offline · ${waiting} waiting</button>`;
    if (!S.online) return '<span class="chip offline" id="status"><span class="dot"></span>Offline</span>';
    if (S.busy) return '<span class="chip waiting" id="status"><span class="dot"></span>Sending…</span>';
    if (waiting) return `<button class="chip waiting" id="status" data-act="sync"><span class="dot"></span>${waiting} waiting to send</button>`;
    return '<span class="chip" id="status"><span class="dot"></span>All saved</span>';
  }

  function paintStatus() {
    const el = document.getElementById('status');
    if (el) el.outerHTML = statusChip();
  }

  // ── routing ─────────────────────────────────────────────────────────
  const route = () => (location.hash || '#home').slice(1);
  const go = (name) => { if (route() === name) render(); else location.hash = name; };

  function header(title, sub, backTo = 'home') {
    return `<header class="top"><div class="title">
      <button class="back" data-act="go" data-to="${esc(backTo)}">${ICON.back}Back</button>
      <h1 class="screen-title">${esc(title)}</h1>${sub ? `<span class="small muted">${sub}</span>` : ''}
    </div>${statusChip()}</header>`;
  }

  function scanBox(placeholder) {
    const camera = 'BarcodeDetector' in window
      ? `<button type="button" class="icon-btn" data-act="camera" aria-label="Scan with the camera">${ICON.camera}</button>` : '';
    return `<form class="scan" data-form="scan" autocomplete="off">
      <input id="scan-input" type="text" inputmode="text" enterkeyhint="go" autocapitalize="characters" spellcheck="false"
        placeholder="${esc(placeholder || 'Scan a tag, or type its code')}" aria-label="Tag code">
      ${camera}
    </form>`;
  }

  // ── screens ─────────────────────────────────────────────────────────
  const SCREENS = {};

  SCREENS.home = () => {
    const stock = Object.values(S.pieces).filter((p) => p.st === 'IN_STOCK');
    const stockCost = stock.reduce((sum, p) => sum + (p.k || 0), 0);
    const home = S.home && S.home.today === todayIST() ? S.home : null;
    const pendingSales = S.outbox.filter((op) => op.kind === 'sale' && istDate(op.at) === todayIST());
    const pendingTotal = pendingSales.reduce((sum, op) => sum + op.items.reduce((s, i) => s + i.price_paise, 0), 0);
    const pendingPieces = pendingSales.reduce((sum, op) => sum + op.items.length, 0);
    const soldPaise = (home ? home.sold_today_paise : 0) + pendingTotal;
    const soldPieces = (home ? home.sold_today_pieces : 0) + pendingPieces;
    const shows = openShows();
    const where = shows.length ? shows.map((e) => e.name).join(', ') : 'Shop';

    const attention = [];
    S.notes.forEach((n) => attention.push(`<div class="alert ${n.kind === 'bad' ? 'bad' : 'warn'}"><span class="bar"></span>
      <span class="what"><strong>${esc(n.title)}</strong><span class="small">${esc(n.detail)}</span></span>
      <button class="remove" data-act="dismiss" data-id="${esc(n.id)}" aria-label="Dismiss">×</button></div>`));
    ((home || S.home || {}).attention || []).forEach((a) => {
      const target = { exhibition: `exhibition-${a.exhibition_id}`, missing: 'count', tags: 'tags', photo: 'photos' }[a.kind];
      const inner = `<span class="bar"></span><span class="what"><strong>${esc(a.title)}</strong><span class="small muted">${esc(a.detail)}</span></span>`;
      attention.push(target
        ? `<button class="alert ${a.kind === 'missing' ? 'bad' : 'warn'}" data-act="go" data-to="${target}">${inner}</button>`
        : `<div class="alert">${inner}</div>`);
    });

    const sold = [];
    pendingSales.forEach((op) => op.items.forEach((i) => {
      const p = S.pieces[i.code] || {};
      sold.push(`<div class="item"><span class="what"><span><span class="code">${esc(i.code)}</span> ${esc(p.t || '')}</span>
        <span class="small muted">${esc({ CARD: 'Card', UPI: 'Google Pay', CASH: 'Cash' }[op.payment])} · waiting to send</span></span>
        <span class="price">${inr(i.price_paise)}</span></div>`);
    }));
    ((home && home.sold_today) || []).forEach((i) => sold.push(`<div class="item"><span class="what">
      <span><span class="code">${esc(i.code)}</span> ${esc(i.title)}</span><span class="small muted">${esc(i.payment_label)} · ${esc(i.bill_no)}</span></span>
      <span class="price">${inr(i.price_paise)}</span></div>`));

    return `<section class="screen">
      <header class="top"><div class="title"><h1 class="brand">Rangoli Stock</h1>
        <span class="small muted">${esc(fmtDay(Date.now(), { weekday: 'long', day: 'numeric', month: 'short' }))} · ${esc(where)}</span></div>
        ${statusChip()}</header>
      <section class="card stats" aria-label="Today">
        <div><span class="section-title">Sold today</span><span class="big">${inr(soldPaise)}</span><span class="small muted">${count(soldPieces, 'piece')}</span></div>
        <div><span class="section-title">In stock</span><span class="big">${stock.length.toLocaleString('en-IN')}</span><span class="small muted">pieces, ${inrShort(stockCost)} at cost</span></div>
      </section>
      <nav class="tiles" aria-label="Tasks">
        <button class="tile primary" data-act="go" data-to="sell">${ICON.sell}<span><strong>Sell</strong><span>Scan tags, send the bill</span></span></button>
        <button class="tile" data-act="go" data-to="add">${ICON.add}<span><strong>Add stock</strong><span>From a supplier bill</span></span></button>
        <button class="tile" data-act="go" data-to="exhibitions">${ICON.show}<span><strong>Exhibition</strong><span>Pieces out and back</span></span></button>
        <button class="tile" data-act="go" data-to="count">${ICON.count}<span><strong>Count stock</strong><span>Scan one rack</span></span></button>
      </nav>
      <nav class="links" aria-label="More">
        <button data-act="go" data-to="tags">Print tags</button>
        <button data-act="go" data-to="photos">Website photos</button>
        <button data-act="go" data-to="more">Shop settings</button>
      </nav>
      ${attention.length ? `<section class="stack" aria-labelledby="attn"><h2 class="section-title" id="attn">Needs attention</h2>${attention.join('')}</section>` : ''}
      <section class="stack" aria-labelledby="sold-h"><h2 class="section-title" id="sold-h">Sold today</h2>
        ${sold.length ? `<div class="list">${sold.join('')}</div>` : '<p class="muted">No sales yet today.</p>'}</section>
    </section>`;
  };

  // Sell ---------------------------------------------------------------
  function saleTotals(items) {
    let total = 0; let g5 = 0; let g18 = 0;
    items.forEach((i) => {
      const rate = gstRate(i.price);
      const gst = gstPart(i.price, rate);
      total += i.price;
      if (rate === 18) g18 += gst; else g5 += gst;
    });
    const parts = [];
    if (g18) parts.push('18%: ' + inr(g18));
    if (g5) parts.push('5%: ' + inr(g5));
    return { total, line: total ? `Includes GST of ${inr(g5 + g18)} (${parts.join(' · ')})` : 'Scan a tag to start' };
  }

  SCREENS.sell = () => {
    const sale = S.sell;
    if (sale.done) return sellDone(sale.done);
    const shows = openShows();
    const wherePicks = shows.length ? `<div class="stack"><span class="section-title">Selling at</span><div class="picks">
      <button class="pick" data-act="where" data-id="" aria-pressed="${sale.where == null}">Shop</button>
      ${shows.map((e) => `<button class="pick" data-act="where" data-id="${e.location_id}" aria-pressed="${sale.where === e.location_id}">${esc(e.name)}</button>`).join('')}
    </div></div>` : '';
    const items = sale.items.map((i, n) => {
      const p = S.pieces[i.code] || {};
      const rate = gstRate(i.price);
      return `<div class="item">
        <span class="what"><span><span class="code">${esc(i.code)}</span> ${esc(p.t || '')}</span>
          <span class="row small muted">${p.s ? `Size ${esc(p.s)} ·` : ''} <span class="gst ${rate === 18 ? 'high' : ''}" id="gst-item-${n}">${rate}% GST</span>
          ${i.price !== p.p && p.p ? `<span>tag ${inr(p.p)}</span>` : ''}</span></span>
        <label class="field" style="width:6.8rem;flex:none"><span class="small">Price ₹</span>
          <input type="number" inputmode="numeric" min="1" value="${rupees(i.price)}" data-bind="sell.items.${n}.price" data-type="rupees"></label>
        <button class="remove" data-act="unsell" data-code="${esc(i.code)}" aria-label="Remove ${esc(i.code)}">×</button>
      </div>`;
    }).join('');
    const totals = saleTotals(sale.items);
    const pays = [['CARD', 'Card'], ['UPI', 'Google Pay'], ['CASH', 'Cash']];
    return `<section class="screen">
      ${header('Sell', 'Bluetooth scanner or camera')}
      ${wherePicks}
      ${scanBox()}
      <section class="stack" aria-labelledby="cart-h">
        <h2 class="section-title" id="cart-h">${count(sale.items.length, 'piece')}</h2>
        ${items ? `<div class="list">${items}</div>` : '<p class="muted">Scan the tag on each piece the customer is buying.</p>'}
      </section>
      <label class="field"><span>Customer's WhatsApp number</span>
        <input type="tel" inputmode="tel" autocomplete="off" placeholder="10-digit mobile number" value="${esc(sale.phone)}" data-bind="sell.phone"></label>
      <div class="stack"><span class="section-title">Paid by</span><div class="segmented">
        ${pays.map(([id, label]) => `<button data-act="pay" data-id="${id}" aria-pressed="${sale.payment === id}">${label}</button>`).join('')}
      </div></div>
      <div class="sticky-foot">
        <div class="total"><span class="muted">Total</span><strong id="sell-total">${inr(totals.total)}</strong></div>
        <span class="small muted" id="sell-gst">${esc(totals.line)}</span>
        <button class="btn btn-primary btn-block" data-act="completeSale" id="complete-sale" ${sale.items.length ? '' : 'disabled'}>Complete sale · ${inr(totals.total)}</button>
      </div>
    </section>`;
  };

  function sellDone(done) {
    const saved = S.sales[done.ref];
    const pending = S.outbox.some((op) => op.ref === done.ref);
    let bill;
    if (saved && saved.failed) {
      bill = `<div class="alert bad"><span class="bar"></span><span class="what"><strong>The sale was not saved</strong><span class="small">${esc(saved.failed)}</span></span></div>`;
    } else if (saved) {
      const msg = `Thank you for shopping at ${(S.shop && S.shop.name) || 'Rangoli Boutique'}! Your bill ${saved.bill_no} for ${inr(saved.total_paise)}: ${saved.bill_url}`;
      const wa = `https://wa.me/${digits(saved.customer_phone)}?text=${encodeURIComponent(msg)}`;
      bill = `<p>Bill <strong>${esc(saved.bill_no)}</strong>, paid by ${esc(saved.payment_label)}.</p>
        <a class="btn btn-primary btn-block" href="${esc(wa)}" target="_blank" rel="noopener">Send the bill on WhatsApp</a>
        <p class="small muted">Opens WhatsApp with the bill link ready to send. <a href="${esc(saved.bill_url)}" target="_blank" rel="noopener">See the bill</a></p>`;
    } else {
      bill = `<p class="muted">${pending && !S.online ? 'Saved on this phone. The bill number and WhatsApp bill come as soon as the phone is back online.' : 'Sending…'}</p>`;
    }
    return `<section class="screen">
      ${header('Sell', '')}
      <div class="card stack">
        <div class="done-mark">${ICON.check}</div>
        <h2 class="mid">Sale saved · ${inr(done.total)}</h2>
        ${bill}
        <p class="small muted">${esc(done.codes.join(', '))} ${done.codes.length === 1 ? 'is' : 'are'} out of the stock list. The website shows a design as Sold once its last piece goes.</p>
      </div>
      <div class="actions">
        <button class="btn btn-primary btn-block" data-act="nextCustomer">Next customer</button>
        <button class="btn btn-block" data-act="go" data-to="home">Back to home</button>
      </div>
    </section>`;
  }

  function addToSale(code) {
    if (S.sell.done) S.sell.done = null; // a scan on the "sale saved" screen starts the next customer
    const p = S.pieces[code];
    if (!p) return fail(`${code} is not in the stock list on this phone.`);
    if (p.st === 'SOLD') return fail(`${code} is already sold.`);
    if (S.sell.items.some((i) => i.code === code)) return fail(`${code} is already in this sale.`);
    if (!S.sell.items.length && S.sell.where == null) {
      const show = showByLocation(p.l);
      if (show && show.status === 'OPEN') S.sell.where = show.location_id;
    }
    S.sell.items.push({ code, price: p.p });
    save('sell');
    beep(true);
    render();
    return `${code} added`;
  }

  // Add stock ------------------------------------------------------------
  const SIZE_CHOICES = ['XS', 'S', 'M', 'L', 'XL', 'XXL', '3XL', 'Free size'];

  function blankLine() {
    return { description: '', title: '', hsn: '', quantity: 1, cost_inr: '', gst_rate: '', price_inr: '', sizes: {} };
  }

  function defaultSizes(quantity) {
    if (quantity >= 4 && quantity % 4 === 0) {
      const each = quantity / 4;
      return { S: each, M: each, L: each, XL: each };
    }
    return {};
  }

  function lineFigures(line) {
    const price = Math.round(parseFloat(line.price_inr) * 100) || 0;
    const cost = Math.round(parseFloat(line.cost_inr) * 100) || 0;
    const rate = gstRate(price);
    const keep = price ? Math.round((price * 100) / (100 + rate)) - cost : 0;
    const sized = Object.values(line.sizes || {}).reduce((s, n) => s + (n || 0), 0);
    return { price, cost, rate, keep, sized, quantity: parseInt(line.quantity, 10) || 0 };
  }

  SCREENS.add = () => {
    if (S.ui.reading) {
      return `<section class="screen">${header('Add stock', '')}
        <div class="card stack"><h2 class="mid">Reading the bill…</h2>
        <p class="muted">This takes about ten seconds. Keep the app open.</p><div class="progress"><span style="width:60%"></span></div></div></section>`;
    }
    const bill = S.bill;
    if (!bill) {
      return `<section class="screen">${header('Add stock', 'From a supplier bill')}
        <div class="card stack">
          <h2 class="mid">Take a photo of the bill</h2>
          <p class="muted">Flat, in good light, with the whole bill in the photo. The app reads the supplier, bill number and each line, and you check them before saving.</p>
          <label class="btn btn-primary btn-block">Take a photo
            <input type="file" accept="image/*" capture="environment" data-file="bill" hidden></label>
          <label class="btn btn-block">Choose a photo
            <input type="file" accept="image/*" data-file="bill" hidden></label>
          <button class="btn btn-quiet" data-act="manualBill">Type the bill in instead</button>
        </div>
        ${S.online ? '' : '<div class="alert warn"><span class="bar"></span><span class="what"><strong>Offline</strong><span class="small">Adding stock needs a connection, because each piece gets its code from the server.</span></span></div>'}
      </section>`;
    }
    const places = shelfPlaces();
    const lines = bill.lines.map((line, n) => {
      const f = lineFigures(line);
      const sizes = SIZE_CHOICES.map((size) => {
        const value = (line.sizes || {})[size] || 0;
        return `<div class="stepper ${value ? 'on' : ''}"><b>${esc(size)}</b>
          <button type="button" data-act="size" data-line="${n}" data-size="${esc(size)}" data-step="-1" aria-label="One fewer ${esc(size)}">−</button>
          <output>${value}</output>
          <button type="button" data-act="size" data-line="${n}" data-size="${esc(size)}" data-step="1" aria-label="One more ${esc(size)}">+</button></div>`;
      }).join('');
      return `<article class="card stack" aria-label="Line ${n + 1}">
        <div class="spread"><span class="section-title">Line ${n + 1}</span>
          ${bill.lines.length > 1 ? `<button class="btn btn-quiet btn-small" data-act="dropLine" data-line="${n}">Remove</button>` : ''}</div>
        ${line.description ? `<p class="small muted">On the bill: ${esc(line.description)}${line.hsn ? ` · HSN ${esc(line.hsn)}` : ''}${line.gst_rate !== '' ? ` · ${esc(line.gst_rate)}% GST` : ''}</p>` : ''}
        <div class="grid-2">
          <label class="field"><span>Pieces</span><input type="number" inputmode="numeric" min="1" max="200" value="${esc(line.quantity)}" data-bind="bill.lines.${n}.quantity" data-type="int"></label>
          <label class="field"><span>Cost each, before GST (₹)</span><input type="number" inputmode="decimal" min="0" step="0.01" value="${esc(line.cost_inr)}" data-bind="bill.lines.${n}.cost_inr"></label>
        </div>
        <label class="field"><span>Name on the tag</span><input type="text" value="${esc(line.title)}" maxlength="60" placeholder="e.g. Salwar suit" data-bind="bill.lines.${n}.title"></label>
        <label class="field"><span>Selling price, with GST (₹)</span><input type="number" inputmode="numeric" min="1" value="${esc(line.price_inr)}" data-bind="bill.lines.${n}.price_inr"></label>
        <div class="row"><span class="gst ${f.rate === 18 ? 'high' : ''}" id="gst-${n}">${f.price ? (f.rate === 18 ? 'Above ₹2,500: 18% GST' : '₹2,500 or less: 5% GST') : 'GST from the price'}</span>
          <span class="small muted" id="keep-${n}">${keepLabel(f)}</span></div>
        <div class="stack"><div class="spread"><span class="section-title">Sizes</span><span class="small" id="sizesum-${n}">${sizeLabel(f)}</span></div>
          <div class="sizes">${sizes}</div></div>
        <details><summary class="small muted">HSN and GST on the bill</summary><div class="grid-2" style="margin-top:8px">
          <label class="field"><span>HSN</span><input type="text" inputmode="numeric" value="${esc(line.hsn)}" data-bind="bill.lines.${n}.hsn"></label>
          <label class="field"><span>GST on the bill (%)</span><input type="number" inputmode="numeric" value="${esc(line.gst_rate)}" data-bind="bill.lines.${n}.gst_rate"></label>
        </div></details>
      </article>`;
    }).join('');
    const pieces = bill.lines.reduce((s, l) => s + (parseInt(l.quantity, 10) || 0), 0);
    return `<section class="screen">
      ${header('Add stock', bill.error ? esc(bill.error) : (bill.bill_id ? 'Read from the photo. Check, then save.' : 'Type the bill in'))}
      <section class="card stack" aria-label="Bill">
        <label class="field"><span>Supplier</span><input type="text" value="${esc(bill.supplier)}" data-bind="bill.supplier" placeholder="e.g. Manya Fashions"></label>
        <div class="grid-2">
          <label class="field"><span>Bill number</span><input type="text" value="${esc(bill.bill_no)}" data-bind="bill.bill_no"></label>
          <label class="field"><span>Date</span><input type="date" value="${esc(bill.bill_date)}" data-bind="bill.bill_date"></label>
        </div>
        <div class="grid-2">
          <label class="field"><span>Bill total (₹)</span><input type="number" inputmode="decimal" value="${esc(bill.total_inr || '')}" data-bind="bill.total_inr"></label>
          <label class="field"><span>Put the pieces on</span><select data-bind="bill.location_id" data-type="int">
            ${places.map((l) => `<option value="${l.id}" ${l.id === bill.location_id ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select></label>
        </div>
      </section>
      ${lines}
      <button class="btn btn-block" data-act="addLine">Add another line</button>
      <div class="sticky-foot">
        <span class="small muted" id="bill-summary">${billSummary(bill)}</span>
        <button class="btn btn-primary btn-block" data-act="saveBill" id="save-bill">Save ${count(pieces, 'piece')} and print tags</button>
        <button class="btn btn-quiet" data-act="discardBill">Start again</button>
      </div>
    </section>`;
  };

  function keepLabel(f) {
    if (!f.price || !f.cost) return '';
    return f.keep >= 0 ? `You keep about ${inr(f.keep)} a piece after GST` : `Below cost by ${inr(-f.keep)} a piece`;
  }
  function sizeLabel(f) {
    if (!f.sized) return 'No sizes: tags show no size';
    return f.sized === f.quantity ? `${f.sized} of ${f.quantity} pieces` : `<span class="error">${f.sized} of ${f.quantity} pieces</span>`;
  }
  function billSummary(bill) {
    const pieces = bill.lines.reduce((s, l) => s + (parseInt(l.quantity, 10) || 0), 0);
    return `Makes ${count(pieces, 'piece')} with tag codes like D-1020-1. They go on the website once they have a photo and a printed tag.`;
  }

  async function readBillPhoto(file) {
    if (!S.online) { toast('Adding stock needs a connection.', true); return; }
    S.ui.reading = true;
    render();
    try {
      const photo = await shrinkPhoto(file, 2200, 0.88);
      const form = new FormData();
      form.append('photo', photo, 'bill.jpg');
      const read = await api('/stock/api/bills/read', { method: 'POST', form });
      const place = shelfPlaces()[0];
      S.bill = {
        bill_id: read.bill_id, error: read.error, supplier: read.supplier, supplier_gstin: read.supplier_gstin,
        bill_no: read.bill_no, bill_date: read.bill_date, total_inr: read.total_inr || '',
        location_id: place ? place.id : null,
        lines: (read.lines || []).map((l) => ({ ...l, sizes: defaultSizes(l.quantity) })),
      };
      if (!S.bill.lines.length) S.bill.lines.push(blankLine());
      if (read.error) toast(read.error, true);
    } catch (e) {
      toast(e.message, true);
    } finally {
      S.ui.reading = false;
      save('bill');
      render();
    }
  }

  // Tags -----------------------------------------------------------------
  SCREENS.tags = () => {
    const tags = S.tags;
    const printer = S.printer;
    const printerLine = printer
      ? (printer.ready ? 'Label printer on the shop laptop · Ready'
        : `The shop laptop's print station is not open${printer.seen_at ? ` (last seen ${esc(fmtDay(printer.seen_at, { day: 'numeric', month: 'short' }))} ${esc(fmtTime(printer.seen_at))})` : ''}. Tags wait and print when it is.`)
      : (S.online ? 'Checking the printer…' : 'Offline');
    if (tags && tags.sent) {
      return `<section class="screen">${header('Print tags', '')}
        <div class="card stack"><div class="done-mark">${ICON.check}</div>
        <h2 class="mid">${count(tags.codes.length, 'tag')} sent to the printer</h2>
        <p>Pin each tag on with the tag gun. Designs with a photo go on the website once their tags are printed.</p>
        <p class="small muted">${printerLine}</p></div>
        <div class="actions"><button class="btn btn-primary btn-block" data-act="tagsDone">Back to home</button>
        <button class="btn btn-block" data-act="go" data-to="photos">Add website photos</button></div></section>`;
    }
    if (tags && tags.codes.length) {
      const preview = tags.preview && tags.codes.includes(tags.preview) ? tags.preview : tags.codes[0];
      const chips = tags.codes.map((c) => {
        const p = S.pieces[c] || {};
        return `<button data-act="previewTag" data-code="${esc(c)}" aria-pressed="${c === preview}">${esc(c.replace(/^D-/, ''))}${p.s ? ' · ' + esc(p.s) : ''}</button>`;
      }).join('');
      return `<section class="screen">${header('Print tags', '50 × 25 mm tags')}
        <div class="tag-preview">${S.online ? `<img src="/stock/tag/${encodeURIComponent(preview)}.svg" alt="Tag ${esc(preview)}">` : `<p class="muted">Tag preview needs a connection. ${esc(preview)}</p>`}</div>
        <section class="stack"><h2 class="section-title">${count(tags.codes.length, 'tag')} · tap one to preview</h2><div class="tag-chips">${chips}</div></section>
        ${scanBox('Scan or type a code to add a tag')}
        <p class="small muted">${printerLine}</p>
        <div class="sticky-foot"><button class="btn btn-primary btn-block" data-act="sendTags">Send ${count(tags.codes.length, 'tag')} to the printer</button>
        <button class="btn btn-quiet" data-act="clearTags">Clear the list</button></div></section>`;
    }
    const untagged = Object.values(S.pieces).filter((p) => p.st === 'IN_STOCK' && !p.tag);
    return `<section class="screen">${header('Print tags', '50 × 25 mm tags')}
      ${untagged.length ? `<div class="card stack"><h2 class="mid">${count(untagged.length, 'piece')} without a tag</h2>
        <p class="muted small">${esc(untagged.slice(0, 8).map((p) => p.c).join(', '))}${untagged.length > 8 ? ' …' : ''}</p>
        <button class="btn btn-primary btn-block" data-act="tagUntagged">Print all ${untagged.length}</button></div>` : '<p class="muted">Every piece has a printed tag.</p>'}
      <section class="stack"><h2 class="section-title">Reprint a tag</h2>${scanBox('Scan or type a code to reprint')}</section>
      <p class="small muted">${printerLine}</p></section>`;
  };

  function addTag(code) {
    const p = S.pieces[code];
    if (!p) return fail(`${code} is not in the stock list on this phone.`);
    S.tags = S.tags && !S.tags.sent ? S.tags : { codes: [], sent: false };
    if (!S.tags.codes.includes(code)) S.tags.codes.push(code);
    S.tags.preview = code;
    save('tags');
    beep(true);
    render();
    return `${code} added`;
  }

  // Exhibitions ------------------------------------------------------------
  SCREENS.exhibitions = () => {
    const list = S.exList.length ? S.exList : S.exhibitions;
    const open = list.filter((e) => e.status === 'OPEN');
    const closed = list.filter((e) => e.status !== 'OPEN');
    const card = (e) => `<button class="alert" data-act="go" data-to="exhibition-${e.id}"><span class="bar" style="background:var(--accent)"></span>
      <span class="what"><strong>${esc(e.name)}</strong><span class="small muted">${esc(dateRange(e))}${e.sold != null ? ` · ${e.sold} sold of ${e.taken}${e.still_out ? ` · ${e.still_out} still out` : ''}` : ''}</span></span>
      ${e.left_paise != null ? `<span class="price">${e.left_paise >= 0 ? '+' : ''}${inr(e.left_paise)}</span>` : ''}</button>`;
    const form = S.ui.newEx ? `<form class="card stack" data-form="newEx">
        <label class="field"><span>Name</span><input type="text" name="name" required placeholder="e.g. Hilife Exhibition"></label>
        <div class="grid-2"><label class="field"><span>First day</span><input type="date" name="start"></label>
          <label class="field"><span>Last day</span><input type="date" name="end"></label></div>
        <label class="field"><span>Stall fee, with GST (₹)</span><input type="number" inputmode="numeric" name="stall_fee_inr" min="0"></label>
        <button class="btn btn-primary btn-block" type="submit">Create exhibition</button>
        <button class="btn btn-quiet" type="button" data-act="toggleNewEx">Cancel</button></form>`
      : '<button class="btn btn-primary btn-block" data-act="toggleNewEx">New exhibition</button>';
    return `<section class="screen">${header('Exhibitions', 'Each show is its own stock place')}
      ${open.length ? `<section class="stack"><h2 class="section-title">On now</h2>${open.map(card).join('')}</section>` : ''}
      ${form}
      ${closed.length ? `<section class="stack"><h2 class="section-title">Earlier exhibitions</h2>${closed.map(card).join('')}</section>` : ''}
    </section>`;
  };

  function dateRange(e) {
    if (!e.start) return 'No dates';
    const a = fmtDay(e.start + 'T12:00:00+05:30', { day: 'numeric', month: 'short' });
    const b = e.end && e.end !== e.start ? fmtDay(e.end + 'T12:00:00+05:30', { day: 'numeric', month: 'short' }) : '';
    return b ? `${a} – ${b}` : a;
  }

  function exhibitionView(id) {
    const base = S.exhibitions.find((e) => e.id === id) || S.exList.find((e) => e.id === id);
    if (!base) return `<section class="screen">${header('Exhibition', '', 'exhibitions')}<p class="muted">Loading…</p></section>`;
    const d = { ...base, ...(S.exDetail[id] || {}) };
    const localOut = Object.values(S.pieces).filter((p) => p.l === d.location_id && p.st === 'IN_STOCK');
    const stillOut = S.online && S.exDetail[id] ? d.still_out : localOut.length;
    const open = d.status === 'OPEN';
    const money = d.sales_paise != null ? `<div class="card stack">
        <div class="spread"><span>Sales</span><span class="price">${inr(d.sales_paise)}</span></div>
        <div class="spread"><span>Cost of the ${count(d.sold, 'piece')}</span><span class="price">${inr(-d.cost_paise)}</span></div>
        <div class="spread"><span>Stall fee</span><span class="price">${inr(-d.stall_fee_paise)}</span></div>
        <div class="spread" style="border-top:1px solid var(--line-soft);padding-top:10px"><strong>Left after cost and fee</strong>
          <strong class="price">${d.left_paise >= 0 ? '+' : ''}${inr(d.left_paise)}</strong></div>
        <p class="small muted">Before staff, travel and GST.</p></div>` : '';
    const confirm = S.ui.confirmClose === id ? `<div class="confirm"><strong>Close ${esc(d.name)}?</strong>
        <p class="small">${stillOut ? `${count(stillOut, 'piece')} not scanned back will be marked missing.` : 'Every piece is back.'} Sales already saved stay counted.</p>
        <div class="row"><button class="btn btn-danger btn-small" data-act="closeEx" data-id="${id}">Close it</button>
        <button class="btn btn-small" data-act="cancelClose">Keep it open</button></div></div>` : '';
    const missing = (d.missing_codes || []).length ? `<div class="alert bad"><span class="bar"></span><span class="what"><strong>${count(d.missing_codes.length, 'piece')} missing after the show</strong>
      <span class="small">${esc(d.missing_codes.slice(0, 12).join(', '))}${d.missing_codes.length > 12 ? ' …' : ''}</span></span></div>` : '';
    return `<section class="screen">
      ${header(d.name, `${esc(dateRange(d))}${open ? '' : ' · closed'}`, 'exhibitions')}
      <section class="card stats three" aria-label="Pieces">
        <div><span class="section-title">Taken</span><span class="mid">${d.taken != null ? d.taken : '—'}</span></div>
        <div><span class="section-title">Sold</span><span class="mid">${d.sold != null ? d.sold : '—'}</span></div>
        <div><span class="section-title">Still out</span><span class="mid">${stillOut}</span></div>
      </section>
      ${money}
      ${missing}
      ${open ? `<div class="actions">
        <button class="btn btn-primary btn-block" data-act="exScan" data-mode="out" data-id="${id}">Scan pieces out</button>
        <button class="btn btn-block" data-act="exScan" data-mode="in" data-id="${id}">Scan ${stillOut ? stillOut + ' ' : ''}back in</button>
        <p class="small muted">Anything not scanned back is flagged as missing when you close the exhibition, so nothing quietly disappears after a show.</p>
        ${confirm || `<button class="btn btn-quiet" data-act="askClose" data-id="${id}">Close the exhibition</button>`}
      </div>` : ''}
    </section>`;
  }

  // Scanning pieces out to / back from a show -------------------------------
  SCREENS.scan = () => {
    const scan = S.scan;
    if (!scan) return SCREENS.exhibitions();
    const show = S.exhibitions.find((e) => e.id === scan.exhibition_id) || { name: 'the exhibition' };
    const out = scan.mode === 'out';
    const rows = scan.codes.slice().reverse().map((c) => {
      const p = S.pieces[c];
      let note = '';
      if (!p) note = '<span class="error">Not in the stock list</span>';
      else if (p.st === 'SOLD') note = '<span class="error">Already sold</span>';
      else if (out && p.l === show.location_id) note = 'Already at the show';
      else note = esc(`from ${locName(p.l)}`);
      return `<div class="item"><span class="what"><span><span class="code">${esc(c)}</span> ${esc(p ? p.t : '')}</span><span class="small muted">${note}</span></span>
        <button class="remove" data-act="unscan" data-code="${esc(c)}" aria-label="Remove ${esc(c)}">×</button></div>`;
    }).join('');
    const remaining = out ? 0 : Object.values(S.pieces).filter((p) => p.l === show.location_id && p.st === 'IN_STOCK' && !scan.codes.includes(p.c)).length;
    const places = shelfPlaces();
    return `<section class="screen">
      ${header(out ? `Taking pieces to ${show.name}` : `Back from ${show.name}`, '', `exhibition-${scan.exhibition_id}`)}
      ${out ? '' : `<label class="field"><span>Put them on</span><select data-bind="scan.to" data-type="int">
        ${places.map((l) => `<option value="${l.id}" ${l.id === scan.to ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select></label>`}
      ${scanBox()}
      <p><strong>${count(scan.codes.length, 'piece')} scanned</strong>${out ? '' : ` · ${remaining} still to scan back`}</p>
      ${rows ? `<div class="list">${rows}</div>` : ''}
      <div class="sticky-foot"><button class="btn btn-primary btn-block" data-act="finishScan" ${scan.codes.length ? '' : 'disabled'}>Done · ${count(scan.codes.length, 'piece')}</button>
      <button class="btn btn-quiet" data-act="cancelScan">Cancel</button></div>
    </section>`;
  };

  function scanForShow(code) {
    if (S.scan.codes.includes(code)) return fail(`${code} is already scanned.`);
    const p = S.pieces[code];
    S.scan.codes.push(code);
    save('scan');
    if (!p || p.st === 'SOLD') { beep(false); render(); return `${code}: check this one`; }
    beep(true);
    render();
    return `${code} scanned`;
  }

  // Count stock --------------------------------------------------------------
  SCREENS.count = () => {
    const c = S.count;
    if (S.ui.countDone) {
      const r = S.ui.countDone;
      return `<section class="screen">${header('Count stock', '')}
        <div class="card stack"><div class="done-mark">${ICON.check}</div><h2 class="mid">${esc(r.name)} counted</h2>
        <p>${count(r.scanned, 'piece')} scanned${r.missing ? `, ${count(r.missing, 'piece')} marked missing` : ', nothing missing'}${r.moved ? `, ${r.moved} moved here` : ''}.</p>
        <p class="small muted">A missing piece goes back in stock as soon as it is scanned anywhere.</p></div>
        <div class="actions"><button class="btn btn-primary btn-block" data-act="countAnother">Count another rack</button>
        <button class="btn btn-block" data-act="go" data-to="home">Back to home</button></div></section>`;
    }
    if (!c) {
      const places = shelfPlaces();
      const missing = Object.values(S.pieces).filter((p) => p.st === 'MISSING');
      return `<section class="screen">${header('Count stock', 'Scan every piece on one rack')}
        <div class="stack"><span class="section-title">Which rack?</span><div class="picks">
        ${places.map((l) => {
          const n = Object.values(S.pieces).filter((p) => p.l === l.id && p.st === 'IN_STOCK').length;
          return `<button class="pick" data-act="startCount" data-id="${l.id}">${esc(l.name)} · ${n}</button>`;
        }).join('')}</div></div>
        ${missing.length ? `<div class="alert bad"><span class="bar"></span><span class="what"><strong>${count(missing.length, 'piece')} missing</strong>
          <span class="small">${esc(missing.slice(0, 12).map((p) => `${p.c} (${locName(p.l)})`).join(', '))}${missing.length > 12 ? ' …' : ''}</span></span></div>` : ''}
        <p class="small muted">Counting each rack once a month gives the stock value that a true profit figure needs.</p></section>`;
    }
    const here = loc(c.location_id) || { name: 'this rack' };
    const scanned = new Set(c.codes);
    const expected = Object.values(S.pieces).filter((p) => p.l === c.location_id && p.st === 'IN_STOCK');
    const found = expected.filter((p) => scanned.has(p.c));
    const notFound = expected.filter((p) => !scanned.has(p.c));
    const elsewhere = c.codes.map((code) => S.pieces[code]).filter((p) => p && p.st !== 'SOLD' && (p.l !== c.location_id || p.st !== 'IN_STOCK'));
    const unknown = c.codes.filter((code) => !S.pieces[code]);
    const sold = c.codes.map((code) => S.pieces[code]).filter((p) => p && p.st === 'SOLD');
    const cost = expected.reduce((s, p) => s + (p.k || 0), 0);
    const pct = expected.length ? Math.round((found.length / expected.length) * 100) : 100;
    const pieceRow = (p, note) => `<div class="item"><span class="what"><span><span class="code">${esc(p.c)}</span> ${esc(p.t)}</span>
      <span class="small muted">${note}</span></span><span class="price">${inr(p.p)}</span></div>`;
    const confirm = S.ui.confirmCount ? `<div class="confirm"><strong>Finish the count of ${esc(here.name)}?</strong>
      <p class="small">${notFound.length ? `${count(notFound.length, 'piece')} not found will be marked missing.` : 'Every expected piece was found.'}</p>
      <div class="row"><button class="btn btn-primary btn-small" data-act="finishCount">Finish</button><button class="btn btn-small" data-act="keepCounting">Keep scanning</button></div></div>` : '';
    return `<section class="screen">
      ${header('Count stock', `Counting · ${esc(here.name)}`)}
      ${scanBox()}
      <div class="card stack"><p><strong>${found.length} of ${expected.length}</strong> expected pieces scanned</p>
        <div class="progress"><span style="width:${pct}%"></span></div>
        <p class="small muted">Stock on this rack at cost: ${inr(cost)}</p></div>
      ${notFound.length ? `<section class="stack"><h2 class="section-title">Not found yet · ${notFound.length}</h2><div class="list">
        ${notFound.slice(0, 60).map((p) => pieceRow(p, p.s ? `Size ${esc(p.s)}` : '')).join('')}</div></section>` : ''}
      ${elsewhere.length ? `<section class="stack"><h2 class="section-title">Found, but listed somewhere else</h2><div class="list">
        ${elsewhere.map((p) => pieceRow(p, `${p.st === 'MISSING' ? 'Marked missing' : 'Listed at ' + esc(locName(p.l))} · moves here when you finish`)).join('')}</div></section>` : ''}
      ${unknown.length || sold.length ? `<div class="alert bad"><span class="bar"></span><span class="what"><strong>Check these</strong>
        <span class="small">${esc([...unknown.map((u) => `${u}: not in the stock list`), ...sold.map((p) => `${p.c}: already sold`)].join(' · '))}</span></span></div>` : ''}
      <div class="sticky-foot">${confirm || `<button class="btn btn-primary btn-block" data-act="askFinishCount">Finish count</button>`}
        <button class="btn btn-quiet" data-act="cancelCount">Stop without saving</button></div>
    </section>`;
  };

  function countScan(code) {
    if (S.count.codes.includes(code)) return fail(`${code} is already counted.`);
    S.count.codes.push(code);
    save('count');
    const p = S.pieces[code];
    const ok = p && p.st !== 'SOLD';
    beep(!!ok);
    render();
    return ok ? `${code} counted` : `${code}: check this one`;
  }

  // Website photos ---------------------------------------------------------
  SCREENS.photos = () => {
    const need = ((S.home && S.home.attention) || []).find((a) => a.kind === 'photo');
    const list = need ? need.products : [];
    const lookup = S.ui.photoFor;
    const row = (dressId, title) => `<div class="item"><span class="what"><span class="code">${esc(dressId)}</span><span>${esc(title)}</span></span>
      <label class="btn btn-small btn-primary">Photo<input type="file" accept="image/*" capture="environment" data-file="product" data-dress="${esc(dressId)}" hidden></label></div>`;
    return `<section class="screen">${header('Website photos', 'A design goes on the website with a photo and a printed tag')}
      ${list.length ? `<section class="stack"><h2 class="section-title">Need a photo · ${list.length}</h2><div class="list">${list.map((p) => row(p.dress_id, p.title)).join('')}</div></section>`
        : '<p class="muted">Every design in stock has a photo.</p>'}
      <section class="stack"><h2 class="section-title">Replace a design's photo</h2>${scanBox('Scan any of its tags, or type D-1020')}
        ${lookup ? `<div class="list">${row(lookup.dress_id, lookup.title)}</div>` : ''}</section>
    </section>`;
  };

  function photoLookup(code) {
    const dress = /^\d{3,}$/.test(code) ? 'D-' + code : code.replace(/^(D-\d+)(-\d+)?$/, '$1');
    const p = Object.values(S.pieces).find((x) => x.d === dress);
    S.ui.photoFor = { dress_id: dress, title: p ? p.t : '' };
    beep(true);
    render();
    return dress;
  }

  async function uploadProductPhoto(dressId, file) {
    if (!S.online) { toast('Adding a photo needs a connection.', true); return; }
    toast('Saving the photo…');
    try {
      const photo = await shrinkPhoto(file, 1600, 0.86);
      const form = new FormData();
      form.append('photo', photo, 'photo.jpg');
      const r = await api(`/stock/api/products/${encodeURIComponent(dressId)}/photo`, { method: 'POST', form });
      toast(r.status === 'PUBLISHED' ? `${dressId} is on the website now.` : `Photo saved. ${dressId} goes on the website once its tag is printed.`);
      S.ui.photoFor = null;
      syncNow({ home: true });
    } catch (e) {
      toast(e.message, true);
    }
  }

  // Settings ---------------------------------------------------------------
  SCREENS.more = () => {
    const shop = S.shop || {};
    const places = S.locations.filter((l) => l.kind !== 'EXHIBITION');
    return `<section class="screen">${header('Shop settings', '')}
      <form class="card stack" data-form="shop"><h2 class="section-title">On the customer's bill</h2>
        <label class="field"><span>Shop name</span><input type="text" name="name" value="${esc(shop.name || 'Rangoli Boutique')}"></label>
        <label class="field"><span>Address</span><input type="text" name="address" value="${esc(shop.address || '')}"></label>
        <div class="grid-2"><label class="field"><span>GSTIN</span><input type="text" name="gstin" value="${esc(shop.gstin || '')}" autocapitalize="characters" maxlength="15"></label>
          <label class="field"><span>Phone</span><input type="tel" name="phone" value="${esc(shop.phone || '')}"></label></div>
        <button class="btn btn-primary" type="submit">Save shop details</button></form>
      <section class="stack"><h2 class="section-title">Racks and rooms</h2>
        <div class="list">${places.map((l) => `<div class="item"><span class="what">${esc(l.name)}</span><span class="small muted">${l.kind === 'STORE' ? 'Store room' : 'Shop'}</span></div>`).join('')}</div>
        <form class="row" data-form="place"><input type="text" name="name" placeholder="e.g. Rack 4 · Sarees" class="grow" style="flex:1 1 12rem">
          <button class="btn" type="submit">Add</button></form></section>
      <section class="card soft stack"><h2 class="section-title">On the shop laptop</h2>
        <p class="small">Open <strong>www.rangoli-boutique.com/stock/print</strong> and leave it open. Tags sent from this phone print there.</p>
        <p class="small"><strong>www.rangoli-boutique.com/stock/dashboard</strong> shows each month's profit and GST, suppliers, exhibitions and customers.</p></section>
      <section class="stack"><h2 class="section-title">This phone</h2>
        <p class="small muted">Stock list updated ${S.since ? esc(fmtDay(S.since, { day: 'numeric', month: 'short' }) + ' ' + fmtTime(S.since)) : 'never'} · ${count(Object.keys(S.pieces).length, 'piece')} known · ${count(S.outbox.length, 'change')} waiting</p>
        <button class="btn" data-act="fullSync">Update the stock list now</button>
        <form method="post" action="/stock/logout" data-form="logout"><button class="btn btn-quiet" type="submit">Sign out of this phone</button></form>
      </section></section>`;
  };

  // ── scanning ──────────────────────────────────────────────────────────
  function fail(message) {
    beep(false);
    toast(message, true);
    return message;
  }

  function onScan(raw) {
    const code = normCode(raw);
    if (!code) return '';
    const screen = route();
    if (screen === 'photos') return photoLookup(code);
    if (!S.pieces[code] && S.online) {
      // Maybe added on another device since the last update.
      pull(false).then(() => { if (S.pieces[code]) onScan(code); else dispatchScan(screen, code); }).catch(() => dispatchScan(screen, code));
      return 'Looking up…';
    }
    return dispatchScan(screen, code);
  }

  function dispatchScan(screen, code) {
    if (screen === 'sell') return addToSale(code);
    if (screen === 'count' && S.count) return countScan(code);
    if (screen === 'scan' && S.scan) return scanForShow(code);
    if (screen === 'tags') return addTag(code);
    if (screen === 'home') { go('sell'); return addToSale(code); }
    const p = S.pieces[code];
    if (!p) return fail(`${code} is not in the stock list.`);
    toast(`${code} · ${pieceLine(p)} · ${inr(p.p)} · ${p.st === 'SOLD' ? 'sold' : locName(p.l)}`);
    return code;
  }

  // Bluetooth scanners type the code fast and press Enter. Catch that even
  // when no text box has focus.
  let keyBuffer = '';
  let lastKey = 0;
  document.addEventListener('keydown', (e) => {
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT')) return;
    const now = performance.now();
    if (now - lastKey > 80) keyBuffer = '';
    lastKey = now;
    if (e.key === 'Enter') {
      if (keyBuffer.length >= 4) { e.preventDefault(); onScan(keyBuffer); }
      keyBuffer = '';
    } else if (e.key.length === 1) {
      keyBuffer += e.key;
    }
  });

  async function openCamera() {
    if (!('BarcodeDetector' in window)) { toast('Use the scanner or type the code on this phone.', true); return; }
    let detector;
    try { detector = new window.BarcodeDetector({ formats: ['code_128'] }); } catch (e) { toast('The camera can\'t read tags on this phone.', true); return; }
    const wrap = document.createElement('div');
    wrap.className = 'camera';
    wrap.innerHTML = '<video playsinline muted></video><div class="frame"></div><div class="bar-top"><span>Point at a tag</span><button type="button">Done</button></div><div class="last" aria-live="polite"></div>';
    document.body.appendChild(wrap);
    const video = wrap.querySelector('video');
    let stream = null;
    let stopped = false;
    let lastCode = '';
    let lastAt = 0;
    const stop = () => {
      stopped = true;
      if (stream) stream.getTracks().forEach((t) => t.stop());
      wrap.remove();
    };
    wrap.querySelector('button').addEventListener('click', stop);
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio: false });
    } catch (e) {
      stop();
      toast('The camera is not available. Allow camera use for this site, or use the scanner.', true);
      return;
    }
    video.srcObject = stream;
    video.play().catch(() => {});
    const tick = async () => {
      if (stopped) return;
      try {
        const found = await detector.detect(video);
        for (const b of found) {
          const code = normCode(b.rawValue);
          const t = Date.now();
          if (code && (code !== lastCode || t - lastAt > 2500)) {
            lastCode = code;
            lastAt = t;
            wrap.querySelector('.last').textContent = onScan(code) || code;
          }
        }
      } catch (e) { /* frame not ready */ }
      setTimeout(tick, 220);
    };
    tick();
  }

  async function shrinkPhoto(file, maxSide, quality) {
    try {
      const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
      const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
      return blob || file;
    } catch (e) {
      return file; // the server resizes too
    }
  }

  // ── actions ───────────────────────────────────────────────────────────
  const ACT = {
    go: (d) => go(d.to),
    sync: () => syncNow({ home: true }),
    fullSync: () => { toast('Updating…'); syncNow({ full: true }).then(() => toast('Stock list updated.')); },
    camera: () => openCamera(),
    dismiss: (d) => { S.notes = S.notes.filter((n) => n.id !== d.id); save('notes'); render(); },

    where: (d) => { S.sell.where = d.id ? parseInt(d.id, 10) : null; save('sell'); render(); },
    pay: (d) => { S.sell.payment = d.id; save('sell'); render(); },
    unsell: (d) => { S.sell.items = S.sell.items.filter((i) => i.code !== d.code); save('sell'); render(); },
    completeSale: () => {
      const sale = S.sell;
      if (!sale.items.length) return;
      const phone = digits(sale.phone);
      if (phone && !(phone.length === 10 || (phone.length === 12 && phone.startsWith('91')))) {
        toast('The WhatsApp number should have 10 digits.', true);
        return;
      }
      if (sale.items.some((i) => !(i.price > 0))) { toast('Every piece needs a price.', true); return; }
      const op = {
        ref: newRef(), kind: 'sale', at: nowIso(), location_id: sale.where,
        items: sale.items.map((i) => ({ code: i.code, price_paise: i.price })),
        customer_phone: phone, payment: sale.payment,
      };
      const total = saleTotals(sale.items).total;
      S.sell = { ...freshSell(), where: sale.where, done: { ref: op.ref, total, codes: op.items.map((i) => i.code) } };
      save('sell');
      queue(op);
      render();
    },
    nextCustomer: () => { S.sell.done = null; save('sell'); render(); },

    manualBill: () => {
      const place = shelfPlaces()[0];
      S.bill = { bill_id: null, supplier: '', bill_no: '', bill_date: todayIST(), total_inr: '', location_id: place ? place.id : null, lines: [blankLine()] };
      save('bill'); render();
    },
    addLine: () => { S.bill.lines.push(blankLine()); save('bill'); render(); },
    dropLine: (d) => { S.bill.lines.splice(parseInt(d.line, 10), 1); save('bill'); render(); },
    size: (d) => {
      const line = S.bill.lines[parseInt(d.line, 10)];
      line.sizes = line.sizes || {};
      const next = Math.max(0, (line.sizes[d.size] || 0) + parseInt(d.step, 10));
      if (next) line.sizes[d.size] = next; else delete line.sizes[d.size];
      save('bill'); render();
    },
    discardBill: () => {
      if (S.ui.confirmDiscard) { S.bill = null; S.ui.confirmDiscard = false; save('bill'); render(); return; }
      S.ui.confirmDiscard = true;
      toast('Tap "Start again" once more to throw this bill away.');
      setTimeout(() => { S.ui.confirmDiscard = false; }, 4000);
    },
    saveBill: async (d, el) => {
      const bill = S.bill;
      for (const [n, line] of bill.lines.entries()) {
        const f = lineFigures(line);
        if (!line.title.trim()) { toast(`Line ${n + 1}: add the name for the tag.`, true); return; }
        if (!f.price) { toast(`Line ${n + 1}: add the selling price.`, true); return; }
        if (!f.cost) { toast(`Line ${n + 1}: add the cost.`, true); return; }
        if (f.sized && f.sized !== f.quantity) { toast(`Line ${n + 1}: the sizes add up to ${f.sized}, not ${f.quantity}.`, true); return; }
      }
      if (!S.online) { toast('Saving stock needs a connection.', true); return; }
      el.disabled = true;
      el.textContent = 'Saving…';
      try {
        const saved = await api('/stock/api/bills', { method: 'POST', json: bill });
        S.bill = null;
        S.tags = { codes: saved.codes, sent: false, preview: saved.codes[0] };
        save('bill', 'tags');
        await syncNow({ home: true });
        toast(`${count(saved.codes.length, 'piece')} saved.`);
        go('tags');
      } catch (e) {
        toast(e.message, true);
        el.disabled = false;
        el.textContent = 'Try saving again';
      }
    },

    previewTag: (d) => { S.tags.preview = d.code; save('tags'); render(); },
    clearTags: () => { S.tags = null; save('tags'); render(); },
    tagUntagged: () => {
      const codes = Object.values(S.pieces).filter((p) => p.st === 'IN_STOCK' && !p.tag).map((p) => p.c).slice(0, 500);
      S.tags = { codes, sent: false, preview: codes[0] }; save('tags'); render();
    },
    sendTags: async (d, el) => {
      if (!S.online) { toast('Sending tags needs a connection.', true); return; }
      el.disabled = true;
      try {
        await api('/stock/api/print-jobs', { method: 'POST', json: { codes: S.tags.codes } });
        S.tags.sent = true; save('tags'); render();
      } catch (e) { toast(e.message, true); el.disabled = false; }
    },
    tagsDone: () => { S.tags = null; save('tags'); go('home'); },

    toggleNewEx: () => { S.ui.newEx = !S.ui.newEx; render(); },
    exScan: (d) => {
      const id = parseInt(d.id, 10);
      const show = S.exhibitions.find((e) => e.id === id);
      const shelf = shelfPlaces()[0];
      S.scan = { mode: d.mode, exhibition_id: id, to: d.mode === 'out' ? show.location_id : (shelf ? shelf.id : null), codes: [] };
      save('scan'); go('scan');
    },
    unscan: (d) => { S.scan.codes = S.scan.codes.filter((c) => c !== d.code); save('scan'); render(); },
    cancelScan: () => { const id = S.scan.exhibition_id; S.scan = null; save('scan'); go(`exhibition-${id}`); },
    finishScan: () => {
      const scan = S.scan;
      const codes = scan.codes.filter((c) => S.pieces[c] && S.pieces[c].st !== 'SOLD');
      if (codes.length) queue({ ref: newRef(), kind: 'move', at: nowIso(), to_location_id: scan.to, codes });
      toast(`${count(codes.length, 'piece')} ${scan.mode === 'out' ? 'taken to the show' : 'back in the shop'}.`);
      S.scan = null; save('scan');
      go(`exhibition-${scan.exhibition_id}`);
    },
    askClose: (d) => { S.ui.confirmClose = parseInt(d.id, 10); render(); },
    cancelClose: () => { S.ui.confirmClose = null; render(); },
    closeEx: async (d) => {
      const id = parseInt(d.id, 10);
      try {
        await flush();
        S.exDetail[id] = await api(`/stock/api/exhibitions/${id}/close`, { method: 'POST', json: {} });
        S.ui.confirmClose = null;
        save('exDetail');
        await syncNow({ home: true });
      } catch (e) { toast(e.message, true); }
    },

    startCount: (d) => { S.count = { location_id: parseInt(d.id, 10), started_at: nowIso(), codes: [] }; S.ui.countDone = null; save('count'); render(); },
    askFinishCount: () => { S.ui.confirmCount = true; render(); },
    keepCounting: () => { S.ui.confirmCount = false; render(); },
    cancelCount: () => {
      if (S.count.codes.length && !S.ui.confirmCancelCount) { S.ui.confirmCancelCount = true; toast('Tap "Stop without saving" again to throw this count away.'); return; }
      S.count = null; S.ui.confirmCancelCount = false; save('count'); render();
    },
    finishCount: () => {
      const c = S.count;
      const expected = Object.values(S.pieces).filter((p) => p.l === c.location_id && p.st === 'IN_STOCK');
      const scanned = new Set(c.codes);
      const moved = c.codes.filter((code) => S.pieces[code] && S.pieces[code].st !== 'SOLD' && (S.pieces[code].l !== c.location_id || S.pieces[code].st !== 'IN_STOCK')).length;
      S.ui.countDone = { name: locName(c.location_id), scanned: c.codes.length, missing: expected.filter((p) => !scanned.has(p.c)).length, moved };
      queue({ ref: newRef(), kind: 'count', at: nowIso(), started_at: c.started_at, location_id: c.location_id, codes: c.codes });
      S.count = null; S.ui.confirmCount = false; save('count'); render();
    },
    countAnother: () => { S.ui.countDone = null; render(); },
  };

  // Forms
  const FORMS = {
    scan: (form) => {
      const input = form.querySelector('input');
      const value = input.value;
      input.value = '';
      if (value.trim()) onScan(value);
      const again = document.getElementById('scan-input');
      if (again) again.focus();
    },
    newEx: async (form) => {
      const data = Object.fromEntries(new FormData(form));
      try {
        const ex = await api('/stock/api/exhibitions', { method: 'POST', json: data });
        S.ui.newEx = false;
        S.exDetail[ex.id] = ex;
        save('exDetail');
        await syncNow({ home: false });
        go(`exhibition-${ex.id}`);
      } catch (e) { toast(e.message, true); }
    },
    shop: async (form) => {
      try {
        S.shop = await api('/stock/api/shop', { method: 'POST', json: Object.fromEntries(new FormData(form)) });
        save('shop'); toast('Shop details saved.'); render();
      } catch (e) { toast(e.message, true); }
    },
    place: async (form) => {
      try {
        await api('/stock/api/locations', { method: 'POST', json: Object.fromEntries(new FormData(form)) });
        await syncNow({ home: false }); toast('Added.');
      } catch (e) { toast(e.message, true); }
    },
    logout: (form) => {
      if (S.outbox.length && !S.ui.confirmLogout) {
        S.ui.confirmLogout = true;
        toast(`${count(S.outbox.length, 'change')} not sent yet. Tap Sign out again to sign out anyway.`, true);
        return false;
      }
      return true;
    },
  };

  // Binding text boxes to state, with live sums instead of a full redraw
  // (redrawing would close the phone's keyboard).
  function setPath(path, raw, type) {
    const parts = path.split('.');
    let target = S;
    for (let i = 0; i < parts.length - 1; i += 1) target = target[parts[i]];
    let value = raw;
    if (type === 'int') value = parseInt(raw, 10) || 0;
    if (type === 'rupees') value = Math.round((parseFloat(raw) || 0) * 100);
    target[parts[parts.length - 1]] = value;
    save(parts[0]);
  }

  function live() {
    const screen = route();
    if (screen === 'sell' && !S.sell.done) {
      const t = saleTotals(S.sell.items);
      const total = document.getElementById('sell-total');
      if (total) total.textContent = inr(t.total);
      const line = document.getElementById('sell-gst');
      if (line) line.textContent = t.line;
      const button = document.getElementById('complete-sale');
      if (button) button.textContent = `Complete sale · ${inr(t.total)}`;
      S.sell.items.forEach((i, n) => {
        const chip = document.getElementById(`gst-item-${n}`);
        if (chip) { const r = gstRate(i.price); chip.textContent = `${r}% GST`; chip.className = `gst ${r === 18 ? 'high' : ''}`; }
      });
    }
    if (screen === 'add' && S.bill) {
      S.bill.lines.forEach((line, n) => {
        const f = lineFigures(line);
        const chip = document.getElementById(`gst-${n}`);
        if (chip) {
          chip.textContent = f.price ? (f.rate === 18 ? 'Above ₹2,500: 18% GST' : '₹2,500 or less: 5% GST') : 'GST from the price';
          chip.className = `gst ${f.rate === 18 && f.price ? 'high' : ''}`;
        }
        const keep = document.getElementById(`keep-${n}`);
        if (keep) keep.textContent = keepLabel(f);
        const sum = document.getElementById(`sizesum-${n}`);
        if (sum) sum.innerHTML = sizeLabel(f);
      });
      const pieces = S.bill.lines.reduce((s, l) => s + (parseInt(l.quantity, 10) || 0), 0);
      const button = document.getElementById('save-bill');
      if (button) button.textContent = `Save ${count(pieces, 'piece')} and print tags`;
      const summary = document.getElementById('bill-summary');
      if (summary) summary.textContent = billSummary(S.bill);
    }
  }

  document.addEventListener('click', (e) => {
    const el = e.target.closest('[data-act]');
    if (!el || el.disabled) return;
    const fn = ACT[el.dataset.act];
    if (fn) { e.preventDefault(); fn(el.dataset, el, e); }
  });
  document.addEventListener('submit', (e) => {
    const form = e.target.closest('[data-form]');
    if (!form) return;
    const fn = FORMS[form.dataset.form];
    if (!fn) return;
    const allow = fn(form);
    if (allow !== true) e.preventDefault();
  });
  document.addEventListener('input', (e) => {
    const el = e.target;
    if (el.dataset && el.dataset.bind && el.tagName !== 'SELECT') {
      setPath(el.dataset.bind, el.value, el.dataset.type);
      live();
    }
  });
  document.addEventListener('change', (e) => {
    const el = e.target;
    if (el.dataset && el.dataset.bind && el.tagName === 'SELECT') {
      setPath(el.dataset.bind, el.value, el.dataset.type);
      render();
    }
    if (el.dataset && el.dataset.file && el.files && el.files[0]) {
      const file = el.files[0];
      el.value = '';
      if (el.dataset.file === 'bill') readBillPhoto(file);
      if (el.dataset.file === 'product') uploadProductPhoto(el.dataset.dress, file);
    }
  });

  // ── rendering ─────────────────────────────────────────────────────────
  const $app = document.getElementById('app');
  let lastRoute = null;

  function render() {
    const name = route();
    const m = /^exhibition-(\d+)$/.exec(name);
    const html = m ? exhibitionView(parseInt(m[1], 10)) : (SCREENS[name] || SCREENS.home)();
    const changed = name !== lastRoute;
    const focused = document.activeElement && document.activeElement.id;
    $app.innerHTML = html;
    if (changed) { window.scrollTo(0, 0); lastRoute = name; }
    const scan = document.getElementById('scan-input');
    if (scan && (changed || focused === 'scan-input') && !S.ui.reading) {
      // Keep the box ready for the Bluetooth scanner without popping the
      // keyboard up on every screen change.
      if (focused === 'scan-input' || window.matchMedia('(pointer: fine)').matches) scan.focus();
    }
  }

  function onRoute() {
    const name = route();
    S.ui.confirmClose = null;
    S.ui.confirmCount = false;
    render();
    if (!S.online) return;
    const m = /^exhibition-(\d+)$/.exec(name);
    if (m) {
      const id = parseInt(m[1], 10);
      flush().then(() => api(`/stock/api/exhibitions/${id}`)).then((d) => { S.exDetail[id] = d; save('exDetail'); render(); }).catch(() => {});
    } else if (name === 'exhibitions') {
      api('/stock/api/exhibitions').then((d) => { S.exList = d.exhibitions; save('exList'); render(); }).catch(() => {});
    } else if (name === 'tags') {
      api('/stock/api/printer').then((d) => { S.printer = d; render(); }).catch(() => {});
    } else if (name === 'more') {
      api('/stock/api/shop').then((d) => { S.shop = d; save('shop'); render(); }).catch(() => {});
    } else if (name === 'home' || name === 'photos') {
      syncNow({ home: true });
    }
  }

  window.addEventListener('hashchange', onRoute);
  window.addEventListener('online', () => { S.online = true; syncNow({ home: true }); });
  window.addEventListener('offline', () => setOnline(false));
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') syncNow({ home: route() === 'home' }); });
  setInterval(() => { if (document.visibilityState === 'visible') syncNow({ home: route() === 'home' }); }, 30000);

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/stock/sw.js', { scope: '/stock' }).catch(() => {});
  }

  render();
  onRoute();
  if (!S.shop) api('/stock/api/shop').then((d) => { S.shop = d; save('shop'); }).catch(() => {});
  syncNow({ full: true, home: true });
})();
