/* The shop's phone app, served at two addresses.
 *
 * Rangoli Team (/team), for everyone in the shop:
 *   Purchase          a supplier bill becomes pieces, and their tags print on
 *                     a Bluetooth label printer (bt-print.js). Its Return tab
 *                     sends pieces back to their supplier (online only).
 *   Sale              scan the tags, take payment, send the bill on WhatsApp.
 * Rangoli Master (/master), for the owner:
 *   inventory, suppliers, customers, exhibitions, the figures, the website's
 *   visitors and settings, behind a second, owner-only password (or Face ID, set
 *   up in Settings; faceid.js) that locks again after 10 idle minutes. On a
 *   laptop /master moves on to the bigger dashboard.
 *
 * Plain JavaScript, no build step. The phone keeps its own copy of the stock
 * list (without costs), so scanning works with no signal. Every change (a
 * sale, pieces moved, tags printed) goes into an outbox with
 * its own reference and is sent when there is a connection; the server
 * applies each one once.
 */
(() => {
  'use strict';

  const APP = document.body.dataset.app === 'master' ? 'master' : 'team';
  const BASE = '/' + APP;

  const RP = window.RangoliPrinter || { supported: false, state: { status: 'idle' }, settings: { dpi: 203 }, onChange: () => {} };
  const FACE = window.RangoliFaceID || { supported: () => false, knownHere: () => false };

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
    drop(key) {
      try { localStorage.removeItem(PREFIX + key); } catch (e) { /* no storage */ }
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
  // The markup buttons under a selling price: the cost as typed plus 50%,
  // 100% or 150%, rounded up to ₹100.
  const MARKUPS = [50, 100, 150];
  const markupPrice = (costPaise, pct) => Math.ceil((costPaise * (100 + pct)) / 1000000) * 10000;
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
  const fmtBillDate = (d) => (d ? fmtDay(d + 'T12:00:00+05:30', { day: 'numeric', month: 'short', year: 'numeric' }) : '');
  const digits = (s) => String(s || '').replace(/\D/g, '');

  // A piece that is no longer the shop's to sell or move: sold, or gone back to its supplier.
  const isGone = (p) => p.st === 'SOLD' || p.st === 'RETURNED';
  const goneNote = (code, p) => (p.st === 'RETURNED' ? `${code} went back to the supplier.` : `${code} is already sold.`);

  function normCode(raw) {
    let code = String(raw || '').trim().toUpperCase().replace(/\s+/g, '');
    if (/^\d{3,}-\d+$/.test(code)) code = 'D-' + code;
    else if (/^D\d/.test(code)) code = 'D-' + code.slice(1);
    return code;
  }

  const svg = (d, w = 1.8) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${w}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
  const ICON = {
    back: svg('<path d="M15 18l-6-6 6-6"/>', 2),
    chevron: svg('<path d="M9 6l6 6-6 6"/>', 2),
    camera: svg('<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>'),
    check: svg('<path d="M5 12.5l4.5 4.5L19 7.5"/>', 2.4),
    lock: svg('<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>', 2),
    unlock: svg('<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 7.6-1.8"/>', 2),
    doc: svg('<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 12h7M9 16h5"/>'),
    printer: svg('<path d="M7 9V3h10v6M7 17H4v-7h16v7h-3"/><path d="M7 14h10v7H7z"/>'),
    bluetooth: svg('<path d="M7 7l10 10-5 5V2l5 5L7 17"/>', 2),
    list: svg('<path d="M4 6h16M4 12h16M4 18h10"/>'),
    show: svg('<path d="M3 10l9-6 9 6M5 10v10h14V10M9 20v-5h6v5"/>'),
    truck: svg('<path d="M3 6h11v10H3zM14 9h4l3 3v4h-7"/><circle cx="7" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/>'),
    people: svg('<circle cx="9" cy="8" r="3.2"/><path d="M3.5 19.5c.6-3.3 2.8-5 5.5-5s4.9 1.7 5.5 5M15.5 5.2a3 3 0 0 1 0 5.6M17.5 14.8c1.6.6 2.6 2.2 3 4.7"/>'),
    sliders: svg('<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>'),
    chart: svg('<path d="M5 20V11M12 20V5M19 20v-7M3 20h18"/>'),
    globe: svg('<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.4 2.5 3.6 5.5 3.6 9s-1.2 6.5-3.6 9c-2.4-2.5-3.6-5.5-3.6-9S9.6 5.5 12 3z"/>'),
    face: svg('<path d="M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2M9 9.5v1M15 9.5v1M12 9.5v3.5h-1M9.5 16c1.4 1 3.6 1 5 0"/>'),
  };

  // ── state ───────────────────────────────────────────────────────────
  const freshSell = () => ({ items: [], name: '', cc: '91', phone: '', payment: 'CARD', where: null, done: null });
  // An exchange: the earlier bill, the pieces brought back (codes on that
  // bill) and the pieces taken instead. Where it happens is S.sell.where.
  const freshExch = () => ({ q: '', results: null, bill: null, returns: [], items: [], name: '', cc: '91', phone: '', pay: '', done: null });
  // A return to a supplier: the pieces going back (each with its supplier and
  // cost, from the server), the supplier picked for pieces with no bill, the
  // reason, the confirm step and, once saved, the return.
  const freshRet = () => ({ items: [], supplier: '', note: '', confirm: false, ref: null, done: null });
  const S = {
    pieces: store.get('pieces', {}),        // code → piece (c, d, t, s, p, st, l, tag); no cost
    locations: store.get('locations', []),
    exhibitions: store.get('exhibitions', []),
    suppliers: store.get('suppliers', []),  // the shop's supplier names, latest bill first
    since: store.get('since', null),
    home: store.get('home', null),          // today's sales and Purchase jobs
    outbox: store.get('outbox', []),        // changes waiting to be sent
    notes: store.get('notes', []),          // problems reported back by the server
    sales: store.get('sales', {}),          // op ref → saved sale (bill number, link)
    sell: store.get('sell', null) || freshSell(),
    exch: { ...freshExch(), ...(store.get('exch', null) || {}), loading: false, error: '' },
    ret: { ...freshRet(), ...(store.get('ret', null) || {}) },
    retList: { data: null, error: '' },     // recent returns: never kept on the phone
    scan: store.get('scan', null),
    bill: store.get('bill', null),
    tags: store.get('tags', null),          // { codes, preview, stage: list | check | done, via }
    shop: store.get('shop', null),
    owner: store.get('owner', null),        // { setup, unlocked, until, grant, faceid }
    // The owner's figures stay in memory only, never on the phone's storage.
    master: null,
    exList: [],
    exDetail: {},
    inv: { q: '', status: 'IN_STOCK', place: '', data: null, loading: false, error: '' },
    online: navigator.onLine !== false,
    busy: false,
    ui: {},
  };
  const save = (...keys) => keys.forEach((k) => store.set(k, S[k]));

  // Earlier versions kept costs and show figures on the phone. Workers'
  // phones don't any more.
  Object.values(S.pieces).forEach((p) => { delete p.k; });
  if (S.home) delete S.home.stock_cost_paise;
  store.drop('exList');
  store.drop('exDetail');
  if (S.tags && !S.tags.stage) S.tags.stage = S.tags.sent ? 'done' : 'list';
  save('pieces', 'home', 'tags');

  const loc = (id) => S.locations.find((l) => l.id === id);
  const locName = (id) => (loc(id) ? loc(id).name : 'no place yet');
  const shelfPlaces = () => S.locations.filter((l) => l.kind !== 'EXHIBITION' && l.active);
  const openShows = () => S.exhibitions.filter((e) => e.status === 'OPEN');
  const showByLocation = (id) => S.exhibitions.find((e) => e.location_id === id);
  const pieceLine = (p) => [p.t, p.s ? `size ${p.s}` : ''].filter(Boolean).join(' · ');
  const labelFor = (p) => ({ code: p.c, title: p.t, size: p.s, price_paise: p.p, supplier: p.sc || '' });
  const labelSize = () => {
    const L = (RP.labels || {})[RP.settings.label] || { w: 40, h: 30 };
    return `${L.w} × ${L.h} mm`;
  };

  // ── the owner's lock on Master ────────────────────────────────────────
  const OWNER_IDLE = 10 * 60e3;
  const OWNER_OPS = new Set(['move', 'count']);
  let lastPing = 0;
  let ownerSaveTimer = null;
  const ownerOpen = () => !!(S.owner && S.owner.unlocked && S.owner.until > Date.now());

  function forgetOwnerData() {
    S.master = null;
    S.exList = [];
    S.exDetail = {};
    S.inv.data = null;
    resetOwnerViews();
  }

  // Business stats, bills, suppliers, customers and the website's visitors:
  // never kept on the phone.
  function resetOwnerViews() {
    S.stats = { month: null, data: null, error: '', editCosts: false, costsError: '', costDraft: null, q: '', bills: null, billsError: '' };
    S.site = { days: 30, data: {}, error: '' }; // data: days → report
    S.saleFix = {};
    S.sup = { data: null, error: '' };
    S.cust = { data: null, error: '' };
    // Face ID: the devices set up, and setting it up on this one (faceIdSection).
    S.keys = { list: null, error: '', step: '', stepError: '', ready: null };
  }
  resetOwnerViews();

  function setOwner(info) {
    // faceid: whether Master has Face ID set up (the server's yes or no).
    const faceid = info && 'faceid' in info ? !!info.faceid : !!(S.owner && S.owner.faceid);
    if (info && info.unlocked) {
      S.owner = { setup: info.setup, unlocked: true, until: Date.now() + (info.idle_minutes || 10) * 60e3, grant: info.grant, faceid };
      lastPing = Date.now();
    } else {
      S.owner = { setup: (info && info.setup) || (S.owner && S.owner.setup) || null, unlocked: false, faceid };
      forgetOwnerData();
    }
    save('owner');
  }

  function lockOwner(tellServer) {
    const was = S.owner && S.owner.unlocked;
    setOwner(null);
    S.ui.ownerError = '';
    if (was && tellServer && S.online) api('/team/api/owner/lock', { method: 'POST', json: {} }).catch(() => {});
  }

  // Using Master keeps it open. Scanning a rack doesn't call the server, so
  // tell it every couple of minutes that the owner is still here.
  function touchOwner() {
    if (!ownerOpen()) return;
    const now = Date.now();
    S.owner.until = now + OWNER_IDLE;
    if (now - lastPing > 120e3 && S.online) {
      lastPing = now;
      api('/team/api/owner?touch=1').then((info) => {
        if (!info.unlocked) { setOwner(info); render(); }
      }).catch(() => {});
    }
    clearTimeout(ownerSaveTimer);
    ownerSaveTimer = setTimeout(() => save('owner'), 1000);
  }

  function checkIdle() {
    if (S.owner && S.owner.unlocked && !ownerOpen()) {
      lockOwner(true);
      if (viewOf(route()) === 'master') { render(); toast('Master locked after 10 minutes without use.'); }
    }
  }

  // ── network ─────────────────────────────────────────────────────────
  class ApiError extends Error {
    constructor(message, status) { super(message); this.status = status; }
  }
  const TOO_BIG = 'That photo is too big to send. Take a new photo with the camera.';

  async function api(path, { method = 'GET', json, form, background } = {}) {
    const headers = { 'X-Stock-App': '1' };
    if (background) headers['X-Stock-Background'] = '1'; // a refresh, not the owner using Master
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
    let data = {};
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    return answer(res.status, data);
  }

  // Like api(), for a photo going up: XMLHttpRequest, because fetch() can't
  // say how much of an upload has gone. onSent gets 0 to 1 as it goes.
  function upload(path, form, onSent) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', path);
      xhr.setRequestHeader('X-Stock-App', '1');
      xhr.timeout = 180e3; // a bill can take close to two minutes when the first reader gives up
      xhr.upload.onprogress = (e) => { if (e.lengthComputable && e.total) onSent(Math.min(1, e.loaded / e.total)); };
      xhr.upload.onload = () => onSent(1);
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
        try { resolve(answer(xhr.status, data)); } catch (err) { reject(err); }
      };
      xhr.onerror = () => { setOnline(false); reject(new ApiError('No connection right now.', 0)); };
      xhr.ontimeout = () => reject(new ApiError('No answer from the server. Try again.', 0));
      xhr.send(form);
    });
  }

  // What api() and upload() do with the server's answer.
  function answer(status, data) {
    setOnline(true);
    if (!data || typeof data !== 'object') data = {};
    if (status === 401) {
      location.href = '/team/login?next=' + BASE;
      throw new ApiError('Signed out', 401);
    }
    if (status === 403 && data.error === 'owner_locked') {
      const was = S.owner && S.owner.unlocked;
      setOwner(data.owner || null);
      if (was && viewOf(route()) === 'master') render();
      throw new ApiError('Master is locked. Unlock it again.', 403);
    }
    if (status === 413) throw new ApiError(data.error || TOO_BIG, 413); // only a photo is ever that big
    if (status < 200 || status > 299) throw new ApiError(data.error || `Something went wrong (${status}).`, status);
    return data;
  }

  function setOnline(value) {
    if (S.online !== value) { S.online = value; paintStatus(); }
  }

  function applyLocal(op) {
    if (op.kind === 'sale') {
      op.items.forEach((i) => { const p = S.pieces[i.code]; if (p) p.st = 'SOLD'; });
    } else if (op.kind === 'exchange') {
      // Pieces brought back go to the show's stall, or the shop's first rack.
      const shelf = op.location_id || (shelfPlaces()[0] || {}).id;
      op.returns.forEach((c) => { const p = S.pieces[c]; if (p) { p.st = 'IN_STOCK'; if (shelf) p.l = shelf; } });
      op.items.forEach((i) => { const p = S.pieces[i.code]; if (p) p.st = 'SOLD'; });
    } else if (op.kind === 'move') {
      op.codes.forEach((c) => { const p = S.pieces[c]; if (p && !isGone(p)) { p.l = op.to_location_id; p.st = 'IN_STOCK'; } });
    } else if (op.kind === 'count') {
      const seen = new Set(op.codes);
      Object.values(S.pieces).forEach((p) => {
        if (p.l === op.location_id && p.st === 'IN_STOCK' && !seen.has(p.c)) p.st = 'MISSING';
      });
      op.codes.forEach((c) => { const p = S.pieces[c]; if (p && !isGone(p)) { p.l = op.location_id; p.st = 'IN_STOCK'; } });
    } else if (op.kind === 'tags') {
      op.codes.forEach((c) => { const p = S.pieces[c]; if (p) p.tag = true; });
    }
  }

  function queue(op) {
    // A count or show scan the owner made can still be saved after Master
    // locks (say, the phone was offline at the venue).
    if (OWNER_OPS.has(op.kind) && S.owner && S.owner.grant) op.grant = S.owner.grant;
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
    if (!S.outbox.length) return { failed: false, sale: false };
    S.busy = true;
    paintStatus();
    let failed = false;
    let sale = false; // a sale left the outbox, so today's figures changed
    try {
      while (S.outbox.length) {
        const batch = S.outbox.slice(0, 25);
        const { results } = await api('/team/api/ops', { method: 'POST', json: { ops: batch } });
        const done = new Set();
        (results || []).forEach((r) => {
          if (r.retry) return; // the server was busy: stays in the outbox, sent again next time
          done.add(r.ref);
          if (r.kind === 'sale' || r.kind === 'exchange') {
            sale = true;
            S.sales[r.ref] = r.ok ? r.sale : { failed: r.error };
          }
          if (!r.ok) {
            failed = true;
            S.notes.unshift({ id: r.ref, op: r.kind, kind: 'bad', title: noteTitle(r, false), detail: r.error });
          } else if (r.problems && r.problems.length) {
            S.notes.unshift({ id: r.ref, op: r.kind, kind: 'warn', title: noteTitle(r, true), detail: r.problems.join(' ') });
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
    return { failed, sale };
  }

  function noteTitle(r, ok) {
    const what = { sale: 'Sale', exchange: 'Exchange', move: 'Moving pieces', count: 'Stock count', tags: 'Printed tags' }[r.kind] || 'A change';
    if ((r.kind === 'sale' || r.kind === 'exchange') && ok && r.sale) return `${what} ${r.sale.bill_no}: check these`;
    if (r.kind === 'count' && ok) return `Count of ${r.location}: check these`;
    return ok ? `${what}: check these` : `${what} was not saved`;
  }

  async function pull(full) {
    // Pieces kept from before tags carried the supplier's code: fetch them all once.
    if (!full && Object.values(S.pieces).some((p) => !('sc' in p))) full = true;
    const query = !full && S.since ? '?since=' + encodeURIComponent(S.since) : '';
    const data = await api('/team/api/sync' + query);
    if (data.full) S.pieces = {};
    data.pieces.forEach((p) => { S.pieces[p.c] = p; });
    // Pieces the owner deleted on the laptop (added by mistake): forget them,
    // and take them off a tag list waiting to print and off a sale or
    // exchange being rung up. After a full sync, a code the server no longer
    // lists is gone too.
    const removed = Array.isArray(data.removed) ? data.removed : [];
    removed.forEach((c) => { delete S.pieces[c]; });
    const gone = (c) => removed.includes(c) || (data.full && !S.pieces[c]);
    if (S.tags && Array.isArray(S.tags.codes)) {
      const left = S.tags.codes.filter((c) => !gone(c));
      if (left.length !== S.tags.codes.length) { S.tags.codes = left; save('tags'); }
    }
    const dropped = [];
    [['sell', S.sell], ['exch', S.exch]].forEach(([key, cart]) => {
      if (!cart || !Array.isArray(cart.items) || cart.done) return;
      const left = cart.items.filter((i) => !gone(i.code));
      if (left.length === cart.items.length) return;
      cart.items.filter((i) => gone(i.code)).forEach((i) => dropped.push(i.code));
      cart.items = left;
      save(key);
    });
    if (dropped.length) {
      toast(`${dropped.join(', ')} ${dropped.length === 1 ? 'was' : 'were'} removed on the laptop, so ${dropped.length === 1 ? 'it is' : 'they are'} off this sale.`, true);
      if (!busyTyping()) render();
    }
    S.locations = data.locations;
    S.exhibitions = data.exhibitions;
    if (Array.isArray(data.suppliers)) S.suppliers = data.suppliers;
    S.since = data.now;
    S.outbox.forEach(applyLocal);
    save('pieces', 'locations', 'exhibitions', 'suppliers', 'since');
  }

  // A request that arrives while a sync is running waits for it, then runs
  // one more sync with every waiting caller's options merged.
  let syncing = null;
  let followUp = null;
  function syncNow(opts) {
    const o = { full: !!(opts && opts.full), home: !(opts && opts.home === false) };
    if (!syncing) {
      syncing = doSync(o).finally(() => { syncing = null; });
      return syncing;
    }
    if (followUp) {
      followUp.opts = { full: followUp.opts.full || o.full, home: followUp.opts.home || o.home };
    } else {
      followUp = { opts: o };
      followUp.promise = syncing.catch(() => {}).then(() => {
        const next = followUp.opts;
        followUp = null;
        return syncNow(next);
      });
    }
    return followUp.promise;
  }

  async function doSync({ full = false, home = true }) {
    const { failed, sale } = await flush();
    try {
      await pull(full || failed);
      if (home || sale) {
        S.home = await api('/team/api/home');
        save('home');
      }
      if (home) {
        if (viewOf(route()) === 'master' && ownerOpen()) S.master = await api('/team/api/master', { background: true });
      }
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
    return (screen === 'exhibitions' && S.ui.newEx) || screen === 'settings' || (screen === 'stats' && S.stats.editCosts);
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
    if (waiting) return `<button class="chip waiting" id="status" data-act="sync"><span class="dot"></span>${waiting} waiting</button>`;
    return '<span class="chip" id="status"><span class="dot"></span>All saved</span>';
  }

  function paintStatus() {
    const el = document.getElementById('status');
    if (el) el.outerHTML = statusChip();
  }

  // ── routing ─────────────────────────────────────────────────────────
  const ROUTE_VIEW = {
    record: 'record', tags: 'record', photos: 'record', return: 'record',
    sale: 'sale', exchange: 'sale',
    master: 'master', inventory: 'master', exhibitions: 'master', scan: 'master', settings: 'master',
    suppliers: 'master', customers: 'master', stats: 'master', website: 'master',
  };
  const LEGACY = { home: null, sell: 'sale', add: 'record', more: 'settings' };
  const isRoute = (name) => name in ROUTE_VIEW || /^(exhibition|bill)-\d+$/.test(name) || /^piece-[A-Za-z0-9-]+$/.test(name);
  const viewOf = (name) => ROUTE_VIEW[name] || 'master';
  const tagsWaiting = () => !!(S.tags && S.tags.codes && S.tags.codes.length && S.tags.stage !== 'done');
  const entryFor = (view) => (view === 'record' ? (tagsWaiting() && !S.bill ? 'tags' : 'record') : view);

  const homeOf = () => (APP === 'master' ? 'master' : entryFor(store.get('lastView', 'sale')));
  const ownApp = (name) => ((viewOf(name) === 'master') === (APP === 'master'));

  function route() {
    const raw = (location.hash || '').slice(1);
    const name = isRoute(raw) ? raw : (LEGACY[raw] || '');
    return name && ownApp(name) ? name : homeOf();
  }

  // A link into the other app (an old bookmark, say) opens that app.
  function otherApp() {
    const raw = (location.hash || '').slice(1);
    const name = isRoute(raw) ? raw : LEGACY[raw];
    return name && !ownApp(name) ? (APP === 'master' ? '/team#' : '/master#') + name : null;
  }

  // Master on a laptop is the dashboard: same sections, more room.
  const DASH_HASH = { inventory: 'inventory', suppliers: 'suppliers', customers: 'customers', exhibitions: 'exhibitions', stats: 'stats', website: 'website', settings: 'settings' };
  function laptopDashboard() {
    if (APP !== 'master' || /[?&]phone\b/.test(location.search)) return null;
    if (!matchMedia('(min-width: 1000px) and (pointer: fine)').matches) return null;
    const raw = (location.hash || '').slice(1);
    if (raw === 'scan') return null; // racks are scanned with this screen, even on a laptop
    const hash = /^(piece|bill)-/.test(raw) ? raw : (DASH_HASH[raw] || (raw.startsWith('exhibition-') ? 'exhibitions' : ''));
    return '/master/dashboard' + (hash ? '#' + hash : '');
  }
  const go = (name) => { if ((location.hash || '').slice(1) === name) render(); else location.hash = name; };

  // ── shared pieces of a screen ─────────────────────────────────────────
  function switcher(view) {
    const tab = (id, label, icon) => `<button type="button" class="vtab vtab-${id}" data-act="view" data-to="${id}"${view === id ? ' aria-current="page"' : ''}>${icon || ''}${label}</button>`;
    if (APP === 'master') return '';
    return `<nav class="views" aria-label="Views">${tab('record', 'Purchase')}${tab('sale', 'Sale')}</nav>`;
  }

  // sub is HTML: callers escape what goes in it.
  function topBar(title, { sub = '', back = '', right = '' } = {}) {
    return `<header class="top">
      <div class="title">${back ? `<button class="back" data-act="go" data-to="${esc(back)}" aria-label="Back">${ICON.back}</button>` : ''}
        <div class="title-text"><h1 class="screen-title">${esc(title)}</h1>${sub ? `<span class="small muted">${sub}</span>` : ''}</div></div>
      <div class="top-right">${right}${statusChip()}</div></header>`;
  }

  // The Purchase view's title is also its switch between stock coming in
  // (a supplier bill) and goods going back to a supplier, as Sale's is
  // between a sale and an exchange.
  function purchaseTop(current, { sub = '', back = '' } = {}) {
    const tab = (id, act, label) => `<button type="button" class="title-tab" data-act="${act}" data-to="${id}"${current === id ? ' aria-current="page"' : ''}>${label}</button>`;
    return `<header class="top">
      <div class="title">${back ? `<button class="back" data-act="go" data-to="${esc(back)}" aria-label="Back">${ICON.back}</button>` : ''}
        <div class="title-text"><nav class="title-tabs" aria-label="Purchase or return"><h1 class="sr-only">${current === 'return' ? 'Return' : 'Purchase'}</h1>${tab('record', 'view', 'Purchase')}${tab('return', 'go', 'Return')}</nav>
          ${sub ? `<span class="small muted">${sub}</span>` : ''}</div></div>
      <div class="top-right">${statusChip()}</div></header>`;
  }

  function steps(current) {
    const names = ['Bill photo', 'Check the items', 'Print tags'];
    return `<ol class="steps" aria-label="Steps">${names.map((name, i) => `<li class="${i < current ? 'done' : ''}"${i === current - 1 ? ' aria-current="step"' : ''}><span></span>${name}</li>`).join('')}</ol>`;
  }

  // Every phone with a camera can scan tags: Chrome on Android with its own
  // barcode reader, iPhones with scan.js.
  const hasCamera = () => !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  const cameraButton = () => (hasCamera()
    ? `<button type="button" class="icon-btn" data-act="camera" aria-label="Scan with the camera">${ICON.camera}</button>` : '');

  function scanBox(placeholder, big) {
    return `<form class="scan${big ? ' big' : ''}" data-form="scan" autocomplete="off">
      <input id="scan-input" type="text" inputmode="text" enterkeyhint="go" autocapitalize="characters" spellcheck="false"
        placeholder="${esc(placeholder || 'Scan a tag, or type its code')}" aria-label="Tag code">
      ${cameraButton()}
    </form>`;
  }

  function listRow({ act, to, href, title, detail, dot }) {
    const inner = `${dot ? `<span class="dot dot-${dot}" aria-hidden="true"></span>` : ''}
      <span class="what"><strong>${esc(title)}</strong>${detail ? `<span class="small muted">${esc(detail)}</span>` : ''}</span>`;
    if (href) return `<a class="list-row" href="${esc(href)}">${inner}${ICON.chevron}</a>`;
    if (act) return `<button type="button" class="list-row" data-act="${esc(act)}"${to ? ` data-to="${esc(to)}"` : ''}>${inner}${ICON.chevron}</button>`;
    return `<div class="list-row">${inner}</div>`;
  }

  const alertBox = (kind, title, detail, extra = '') => `<div class="alert ${kind}"><span class="bar"></span>
    <span class="what"><strong>${esc(title)}</strong>${detail ? `<span class="small">${esc(detail)}</span>` : ''}</span>${extra}</div>`;

  // Problems the server sent back, shown in the view they belong to.
  function notesFor(view) {
    const mine = { sale: ['sale', 'exchange'], record: ['tags'], master: ['move', 'count', undefined] }[view] || [];
    const list = S.notes.filter((n) => mine.includes(n.op));
    if (!list.length) return '';
    return `<section class="stack tight" aria-label="Problems">${list.map((n) => alertBox(n.kind === 'bad' ? 'bad' : 'warn', n.title, n.detail,
      `<button class="remove" data-act="dismiss" data-id="${esc(n.id)}" aria-label="Dismiss">×</button>`)).join('')}</section>`;
  }

  // Today's sales, counting ones still waiting to be sent.
  function todayTotals() {
    const home = S.home && S.home.today === todayIST() ? S.home : null;
    const pending = S.outbox.filter((op) => (op.kind === 'sale' || op.kind === 'exchange') && istDate(op.at) === todayIST());
    const backPaise = (op) => (op.back_items || []).reduce((s, i) => s + i.price_paise, 0);
    const pendingPaise = pending.reduce((sum, op) => sum + op.items.reduce((s, i) => s + i.price_paise, 0) - backPaise(op), 0);
    const pendingPieces = pending.reduce((sum, op) => sum + op.items.length - (op.returns || []).length, 0);
    return {
      home,
      pending,
      bills: (home ? home.bills_today || 0 : 0) + pending.filter((op) => op.kind === 'sale').length,
      paise: (home ? home.sold_today_paise : 0) + pendingPaise,
      pieces: (home ? home.sold_today_pieces : 0) + pendingPieces,
    };
  }

  // ── Purchase: step 1, the bill photo ────────────────────────────────────
  const SCREENS = {};

  SCREENS.record = () => (S.ui.read ? readingScreen() : S.bill ? recordLines() : recordStart());

  function recordStart() {
    const att = (S.home && S.home.attention) || [];
    const untagged = att.find((a) => a.kind === 'tags');
    const photos = att.find((a) => a.kind === 'photo');
    const jobs = [];
    if (tagsWaiting()) jobs.push(listRow({ act: 'go', to: 'tags', title: `${count(S.tags.codes.length, 'tag')} waiting to print`, detail: 'Pick up where you left off', dot: 'warn' }));
    else if (untagged) jobs.push(listRow({ act: 'tagUntagged', title: untagged.title, detail: 'Print them now', dot: 'warn' }));
    if (photos) jobs.push(listRow({ act: 'go', to: 'photos', title: photos.title, detail: photos.detail }));
    jobs.push(listRow({ act: 'go', to: 'tags', title: 'Reprint a tag', detail: 'Scan or type the code of a piece' }));
    return `<section class="screen">
      ${switcher('record')}
      ${purchaseTop('record', { sub: 'Step 1 of 3 · Photo of the bill' })}
      ${steps(1)}
      ${notesFor('record')}
      ${S.ui.readError ? alertBox('bad', 'The bill was not read', S.ui.readError, '<button class="remove" data-act="dropReadError" aria-label="Dismiss">×</button>') : ''}
      <section class="card stack hero-card">
        <span class="hero-icon">${ICON.doc}</span>
        <h2 class="mid">New stock from a supplier bill</h2>
        <p class="muted">Lay the bill flat in good light, with all of it in the photo. The app reads the supplier, the bill number and each item. You check them, then print the tags.</p>
        <label class="btn btn-primary btn-block btn-big">${ICON.camera}Take a photo of the bill
          <input type="file" accept="image/*" capture="environment" data-file="bill" hidden></label>
        <div class="grid-2 btns">
          <label class="btn">Choose a photo<input type="file" accept="image/*" data-file="bill" hidden></label>
          <button class="btn" data-act="manualBill">Type it in</button>
        </div>
      </section>
      ${S.online ? '' : alertBox('warn', 'Offline', 'Saving new stock needs a connection, because each piece gets its code from the server. Reprinting tags works offline.')}
      <section class="stack tight" aria-labelledby="jobs-h"><h2 class="section-title" id="jobs-h">Other jobs</h2><div class="list">${jobs.join('')}</div></section>
    </section>`;
  }

  // ── Purchase: reading the bill, with its progress ─────────────────────
  // S.ui.read while a bill photo is on its way: { step, sent, began, bar }.
  // The steps: photo (made smaller on the phone), send (going up; sent is 0
  // to 1), read (the server reads it, often tens of seconds), done. A redraw
  // (a sync, say) draws it again from here; a timer moves it on every second.
  const READ_STEPS = { photo: 'Getting the photo ready…', send: 'Sending the photo…', read: 'Reading the bill…', done: 'Bill read' };
  let readTimer = null;

  // How long a bill takes on this phone, from choosing the photo to the
  // answer, going by the last few: the middle one, and the range without
  // the odd quick or slow one.
  function readUsual() {
    const kept = store.get('readTimes', []);
    const times = (Array.isArray(kept) ? kept : []).filter((n) => n > 0).sort((a, b) => a - b);
    if (times.length < 3) return { mid: 30, lo: 20, hi: 40 };
    const middle = times.length >= 5 ? times.slice(1, -1) : times;
    const lo = Math.max(5, Math.floor(middle[0] / 5) * 5);
    const hi = Math.max(lo + 10, Math.ceil(middle[middle.length - 1] / 5) * 5);
    return { mid: Math.max(5, times[Math.floor(times.length / 2)]), lo, hi };
  }

  function rememberReadTime(seconds) {
    const kept = store.get('readTimes', []);
    store.set('readTimes', (Array.isArray(kept) ? kept : []).concat(Math.round(seconds)).slice(-6));
  }

  function readProgress(read) {
    const secs = Math.max(0, (Date.now() - read.began) / 1000);
    const usual = readUsual();
    // The bar fills towards 90% over the usual time (about 80% at it) and
    // never passes 90% before the answer comes. Getting the photo ready and
    // sending it hold it back to the first fifth.
    let pct = 100;
    if (read.step !== 'done') {
      const eased = 90 * (1 - Math.exp(-2.3 * secs / usual.mid));
      const cap = read.step === 'photo' ? 5 : read.step === 'send' ? 5 + 15 * read.sent : 90;
      pct = Math.max(read.bar || 0, Math.min(eased, cap));
    }
    read.bar = pct;
    // The server gives its first reader 45 s, then tries a quicker one: a
    // guess from the clock only, so the words say "may".
    let note = read.step === 'done' ? '' : 'Keep the app open.';
    if (read.step === 'read' && secs >= 45) note = 'Taking longer than usual. It may be trying a quicker reader. Keep the app open.';
    else if (read.step === 'read' && secs > Math.max(usual.hi + 10, usual.hi * 1.5)) note = 'Taking longer than usual. Keep the app open.';
    return {
      step: READ_STEPS[read.step],
      time: `${Math.floor(secs)} s`,
      pct: Math.round(pct),
      detail: read.step === 'send' ? `${Math.round(read.sent * 100)}% sent` : `Usually ${usual.lo}–${usual.hi} s`,
      note,
    };
  }

  function readingScreen() {
    const p = readProgress(S.ui.read);
    return `<section class="screen">${switcher('record')}${purchaseTop('record', { sub: 'Step 1 of 3 · Reading the bill' })}${steps(1)}
      <div class="card stack reading">
        <div class="reading-head"><div role="status" aria-live="polite"><h2 class="mid" id="read-step">${p.step}</h2></div>
          <span class="reading-time num muted" id="read-time">${p.time}</span></div>
        <div class="progress" id="read-bar" role="progressbar" aria-label="Progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${p.pct}"><span style="width:${p.pct}%"></span></div>
        <p class="small muted" id="read-detail">${p.detail}</p>
        <p class="small" id="read-note" role="status" aria-live="polite">${p.note}</p>
      </div></section>`;
  }

  // Moves the reading screen on without a full redraw.
  function paintRead() {
    const bar = document.getElementById('read-bar');
    if (!S.ui.read || !bar) return;
    const p = readProgress(S.ui.read);
    [['read-step', p.step], ['read-time', p.time], ['read-detail', p.detail], ['read-note', p.note]].forEach(([id, text]) => {
      const el = document.getElementById(id);
      if (el && el.textContent !== text) el.textContent = text; // the same words again aren't read out again
    });
    bar.setAttribute('aria-valuenow', p.pct);
    bar.firstElementChild.style.width = p.pct + '%';
  }

  async function readBillPhoto(file) {
    if (S.ui.read) return; // one bill at a time
    // Not S.online: that is false after any failed sync, say one while the
    // photo picker was open. Try, and say so if it fails.
    if (navigator.onLine === false) { S.ui.readError = 'Reading a bill needs a connection.'; render(); return; }
    const read = { step: 'photo', sent: 0, began: Date.now(), bar: 0 };
    S.ui.read = read;
    S.ui.readError = '';
    render();
    clearInterval(readTimer);
    readTimer = setInterval(paintRead, 1000);
    try {
      const photo = await shrinkPhoto(file, 2200, 0.88);
      read.step = 'send';
      paintRead();
      const form = new FormData();
      form.append('photo', photo, 'bill.jpg');
      const got = await upload('/team/api/bills/read', form, (sent) => {
        read.sent = sent;
        if (sent >= 1) read.step = 'read';
        paintRead();
      });
      read.step = 'done';
      paintRead();
      if (!got.error) rememberReadTime((Date.now() - read.began) / 1000);
      const place = shelfPlaces()[0];
      S.bill = {
        bill_id: got.bill_id, error: got.error, supplier: got.supplier, read_supplier: got.supplier || '', supplier_gstin: got.supplier_gstin,
        bill_no: got.bill_no, bill_date: got.bill_date, total_inr: got.total_inr || '',
        location_id: place ? place.id : null,
        lines: (got.lines || []).map((l) => ({ ...l, sizes: defaultSizes(l.quantity) })),
      };
      if (!S.bill.lines.length) S.bill.lines.push(blankLine());
      S.ui.editBill = !!got.error;
      save('bill');
      if (got.error) toast(got.error, true);
      await new Promise((resolve) => setTimeout(resolve, 400)); // the full bar, for a moment
    } catch (e) {
      S.ui.readError = e.message;
    } finally {
      clearInterval(readTimer);
      S.ui.read = null;
      render();
    }
  }

  // ── Purchase: step 2, check the lines ───────────────────────────────────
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
    const sized = Object.values(line.sizes || {}).reduce((s, n) => s + (n || 0), 0);
    return { price, cost, sized, quantity: parseInt(line.quantity, 10) || 0 };
  }

  function priceNotes(f, n) {
    return f.price && f.cost && f.price < f.cost ? '<span class="small error">Less than the cost</span>' : '';
  }

  // MU = markup on the cost. A button is lit when the price is that markup.
  function markupButtons(f, n) {
    return MARKUPS.map((pct) => {
      const price = f.cost ? markupPrice(f.cost, pct) : 0;
      return `<button type="button" data-act="markup" data-line="${n}" data-pct="${pct}" aria-pressed="${!!price && price === f.price}" aria-label="Markup ${pct}%${price ? ': ' + inr(price) : ''}"${price ? '' : ' disabled'}>MU ${pct}%</button>`;
    }).join('');
  }

  // GST on the supplier's bill, as read from the photo or picked here.
  // Saved with each piece; left unpicked, the server takes 5% for a cost up
  // to ₹2,500 and 18% above.
  const GST_RATES = [5, 18];
  function gstButtons(line, n) {
    const rate = line.gst_rate === undefined || line.gst_rate === null ? '' : String(line.gst_rate);
    const other = rate && !GST_RATES.includes(Number(rate)) ? `<span class="small muted">The bill says ${esc(rate)}%</span>` : '';
    return `<div class="stack tight"><span class="field-label" id="gst-label-${n}">GST on the bill</span>
        <div class="segmented" role="group" aria-labelledby="gst-label-${n}">${GST_RATES.map((r) => `<button type="button" data-act="gst" data-line="${n}" data-rate="${r}" aria-pressed="${rate !== '' && Number(rate) === r}">${r}%</button>`).join('')}</div>${other}</div>`;
  }

  function sizeLabel(f) {
    if (!f.sized) return `<span class="muted">Pick the size of each piece: it prints on the tag</span>`;
    return f.sized === f.quantity ? `${f.sized} of ${f.quantity} pieces` : `<span class="error">${f.sized} of ${f.quantity} pieces</span>`;
  }

  const billPieces = (bill) => bill.lines.reduce((s, l) => s + (parseInt(l.quantity, 10) || 0), 0);
  const billSummary = (bill) => `Makes ${count(billPieces(bill), 'piece')}, each with its own tag code.`;

  // Which supplier the bill is from: the shop's own list, latest bill first,
  // with the name read from the photo picked already. Purchase doesn't ask
  // where the pieces go; they start on the first rack, and Inventory moves them.
  const sameName = (a, b) => String(a || '').trim().toLowerCase() === String(b || '').trim().toLowerCase();
  function supplierPicks(bill) {
    const typed = String(bill.supplier || '').trim();
    const known = S.suppliers.slice(0, 6);
    const names = typed && !known.some((n) => sameName(n, typed)) ? [typed, ...known.slice(0, 5)] : known;
    if (!names.length) return '';
    const other = !!S.ui.otherSupplier;
    const read = String(bill.read_supplier || '').trim();
    let note = '';
    if (read && sameName(typed, read)) note = 'Read from the bill';
    else if (read && typed) note = `Changed from ${read}, the name read from the bill`;
    else if (typed && !S.suppliers.some((n) => sameName(n, typed))) note = 'A new supplier. It is added when the bill is saved.';
    return `<section class="stack tight" aria-labelledby="from-supplier">
        <span class="field-label" id="from-supplier">Which supplier is this from?</span>
        <div class="picks" role="group" aria-labelledby="from-supplier">
          ${names.map((n) => `<button class="pick" data-act="billSupplier" data-name="${esc(n)}" aria-pressed="${!other && sameName(n, typed)}">${esc(n)}</button>`).join('')}
          <button class="pick" data-act="billSupplierOther" aria-pressed="${other}">Someone else</button>
        </div>
        ${note && !other ? `<span class="small muted">${esc(note)}</span>` : ''}
      </section>`;
  }

  function recordLines() {
    const bill = S.bill;
    const compact = bill.bill_id && !S.ui.editBill && bill.supplier && bill.bill_no;
    const total = parseFloat(bill.total_inr);
    const billCard = compact
      ? `<section class="card bill-card" aria-label="Supplier bill">
          <span class="bill-thumb" aria-hidden="true"><span></span><span></span><span></span><span></span></span>
          <span class="what"><strong>${esc(bill.supplier)}</strong>
            <span class="small muted">Bill ${esc(bill.bill_no)}${bill.bill_date ? ' · ' + esc(fmtBillDate(bill.bill_date)) : ''}${total ? ' · ₹' + Math.round(total).toLocaleString('en-IN') : ''}</span></span>
          <span class="bill-side"><span class="pill">Read from photo</span><button class="link-btn" data-act="editBill">Edit</button></span>
        </section>`
      : `<section class="card stack" aria-label="Supplier bill">
          <div class="spread"><h2 class="section-title">The bill</h2>${bill.bill_id ? '<button class="link-btn" data-act="editBill">Done</button>' : ''}</div>
          ${bill.error ? `<p class="small error">${esc(bill.error)}</p>` : ''}
          ${S.ui.otherSupplier || !S.suppliers.length ? `<label class="field"><span>Supplier</span><input id="bill-supplier" type="text" value="${esc(bill.supplier)}" data-bind="bill.supplier" list="supplier-names" autocomplete="off" placeholder="Supplier's name"></label>
          <datalist id="supplier-names">${S.suppliers.map((n) => `<option value="${esc(n)}"></option>`).join('')}</datalist>` : ''}
          <div class="grid-2">
            <label class="field"><span>Bill number</span><input type="text" value="${esc(bill.bill_no)}" data-bind="bill.bill_no"></label>
            <label class="field"><span>Date</span><input type="date" value="${esc(bill.bill_date)}" data-bind="bill.bill_date"></label>
          </div>
          <label class="field"><span>Bill total (₹)</span><input type="number" inputmode="decimal" value="${esc(bill.total_inr || '')}" data-bind="bill.total_inr"></label>
        </section>`;
    const lines = bill.lines.map((line, n) => {
      const f = lineFigures(line);
      const notes = priceNotes(f, n);
      const sizes = SIZE_CHOICES.map((size) => {
        const value = (line.sizes || {})[size] || 0;
        return `<div class="stepper ${value ? 'on' : ''}"><b>${esc(size)}</b>
          <button type="button" data-act="size" data-line="${n}" data-size="${esc(size)}" data-step="-1" aria-label="One fewer ${esc(size)}">−</button>
          <output>${value}</output>
          <button type="button" data-act="size" data-line="${n}" data-size="${esc(size)}" data-step="1" aria-label="One more ${esc(size)}">+</button></div>`;
      }).join('');
      return `<article class="card stack line-card" aria-label="Item ${n + 1}">
        <div class="line-head"><span>${line.description ? 'On the bill: ' + esc(line.description) : `Item ${n + 1}`}</span>
          <span class="row nowrap">${bill.lines.length > 1 ? `<button class="remove" data-act="dropLine" data-line="${n}" aria-label="Remove item ${n + 1}">×</button>` : ''}</span></div>
        <div class="grid-2">
          <label class="field"><span>Pieces</span><input type="number" inputmode="numeric" min="1" max="200" value="${esc(line.quantity)}" data-bind="bill.lines.${n}.quantity" data-type="int"></label>
          <label class="field"><span>Cost each (₹)</span><input type="number" inputmode="decimal" min="0" step="0.01" value="${esc(line.cost_inr)}" data-bind="bill.lines.${n}.cost_inr"></label>
        </div>
        ${gstButtons(line, n)}
        <label class="field"><span>Name on the tag</span><input type="text" value="${esc(line.title)}" maxlength="60" placeholder="e.g. Salwar suit" data-bind="bill.lines.${n}.title"></label>
        <label class="field"><span>Selling price (₹)</span><input class="price-input" type="number" inputmode="numeric" min="1" value="${esc(line.price_inr)}" data-bind="bill.lines.${n}.price_inr"></label>
        <div class="segmented markups" id="markups-${n}" role="group" aria-label="Markup on the cost">${markupButtons(f, n)}</div>
        <div class="row" id="price-notes-${n}"${notes ? '' : ' hidden'}>${notes}</div>
        <div class="stack tight"><div class="spread"><span class="field-label">Sizes</span><span class="small" id="sizesum-${n}">${sizeLabel(f)}</span></div>
          <div class="sizes">${sizes}</div></div>
      </article>`;
    }).join('');
    const fromSupplier = supplierPicks(bill);
    return `<section class="screen">
      ${switcher('record')}
      ${purchaseTop('record', { sub: 'Step 2 of 3 · Check the items' })}
      ${steps(2)}
      ${billCard}
      ${fromSupplier}
      ${lines}
      <button class="btn btn-block" data-act="addLine">Add another item</button>
      <div class="sticky-foot">
        <span class="small muted center" id="bill-summary">${billSummary(bill)}</span>
        <button class="btn btn-primary btn-block btn-big" data-act="saveBill" id="save-bill"${savingBill ? ' disabled' : ''}>${savingBill ? 'Saving…' : `Save and print ${count(billPieces(bill), 'tag')}`}</button>
        <button class="btn btn-quiet" data-act="discardBill">Start again</button>
      </div>
    </section>`;
  }

  // ── Purchase: step 3, print tags ────────────────────────────────────────
  function printerCard() {
    if (!RP.supported) {
      return `<section class="card printer-card"><div class="row nowrap"><span class="p-icon">${ICON.printer}</span>
        <span class="what"><strong>No printer in this browser</strong>
        <span class="small muted">No iPhone browser lets a website use a printer on a cable. On an iPhone, open www.rangoli-boutique.com/team in the Bluefy browser and print by Bluetooth. Chrome on an Android phone can do both.</span></span></div></section>`;
    }
    const st = RP.state;
    const cable = st.via === 'usb';
    const plug = svg('<path d="M9 3v4M15 3v4M6 7h12v4a6 6 0 0 1-12 0zM12 17v4"/>');
    const both = RP.bluetooth && RP.usb;
    const line = {
      idle: st.name ? `${esc(st.name)} · not connected` : 'Not connected yet',
      connecting: 'Connecting…',
      connected: `${esc(st.name)} · connected by ${cable ? 'cable' : 'Bluetooth'}`,
      printing: st.stopping ? 'Stopping after this tag…' : `Printing ${Math.min(st.done + 1, st.total)} of ${st.total}…`,
      error: esc(st.error || 'Not connected'),
    }[st.status] || '';
    const dot = { connected: 'ok', printing: 'ok', connecting: 'warn', error: 'bad' }[st.status] || 'off';
    const busy = st.status === 'printing' || st.status === 'connecting';
    const s = RP.settings;
    // With both ways open, one button each; otherwise one Connect button.
    const pick = busy ? '' : both
      ? `<div class="grid-2 btns"><button class="btn btn-quiet btn-small" data-act="choosePrinter" data-via="bluetooth">${ICON.bluetooth}Bluetooth</button>
          <button class="btn btn-quiet btn-small" data-act="choosePrinter" data-via="usb">${plug}Cable</button></div>`
      : '';
    const one = busy || both ? '' : `<button class="btn btn-quiet btn-small" data-act="choosePrinter" data-via="${RP.usb ? 'usb' : 'bluetooth'}">${st.status === 'connected' ? 'Change' : 'Connect'}</button>`;
    return `<section class="card printer-card stack tight" aria-label="Printer">
      <div class="row nowrap"><span class="p-icon">${cable ? plug : st.via === 'bluetooth' || !RP.usb ? ICON.bluetooth : ICON.printer}</span>
        <span class="what"><strong>Label printer</strong><span class="small muted status-line"><span class="dot dot-${dot}"></span>${line}</span></span>
        ${one}</div>
      ${pick}
      ${st.status === 'printing' ? `<div class="progress"><span style="width:${Math.round((st.done / Math.max(1, st.total)) * 100)}%"></span></div>` : ''}
      <details data-keep="printerSettings"${S.ui.printerSettings ? ' open' : ''}><summary class="small muted">Printer settings</summary>
        <div class="stack tight" style="margin-top:10px">
          <label class="field"><span>Label size</span><select data-printer="label">
            <option value="40x30"${s.label === '40x30' ? ' selected' : ''}>40 × 30 mm</option>
            <option value="50x25"${s.label === '50x25' ? ' selected' : ''}>50 × 25 mm</option></select></label>
          <label class="field"><span>Printer make</span><select data-printer="lang">
            <option value="auto"${s.lang !== 'phomemo' && s.lang !== 'tspl' ? ' selected' : ''}>Work it out from the name${st.name && RP.language ? ` (${RP.language() === 'phomemo' ? 'Phomemo' : 'other'})` : ''}</option>
            <option value="phomemo"${s.lang === 'phomemo' ? ' selected' : ''}>Phomemo (M110, M220…)</option>
            <option value="tspl"${s.lang === 'tspl' ? ' selected' : ''}>Other label printer (TSPL)</option></select></label>
          <label class="field"><span>Printer resolution</span><select data-printer="dpi">
            <option value="203"${s.dpi === 203 ? ' selected' : ''}>203 dpi (most label printers)</option>
            <option value="300"${s.dpi === 300 ? ' selected' : ''}>300 dpi</option></select></label>
          <label class="check"><input type="checkbox" data-printer="invert"${s.invert ? ' checked' : ''}>Flip the colours (if tags come out black)</label>
          <label class="check"><input type="checkbox" data-printer="turn"${s.turn ? ' checked' : ''}>Turn tags around (if they print upside down)</label>
          <label class="field"><span>Darkness, 1 to 15</span><input type="number" inputmode="numeric" min="1" max="15" value="${esc(s.darkness)}" data-printer="darkness"></label>
          <div class="row"><button class="btn btn-small" data-act="testPrint"${busy ? ' disabled' : ''}>Print a test tag</button>
            ${st.name ? '<button class="btn btn-quiet btn-small" data-act="forgetPrinter">Forget this printer</button>' : ''}</div>
          <p class="small muted">Works with Phomemo label printers and with label printers that understand TSPL, by Bluetooth Low Energy${RP.usb ? ' or by a cable plugged into the phone' : ''}.</p>
          ${RP.usb ? '' : '<p class="small muted">A printer on a cable can\'t be used from an iPhone. Use Bluetooth.</p>'}
        </div></details>
    </section>`;
  }

  SCREENS.tags = () => {
    const tags = S.tags;
    if (tags && tags.stage === 'done') return tagsDone(tags);
    const body = tags && tags.codes.length ? tagList(tags) : tagEmpty();
    return `<section class="screen">${switcher('record')}${purchaseTop('record', { sub: 'Step 3 of 3 · Print tags', back: 'record' })}${steps(3)}${notesFor('record')}${body}</section>`;
  };

  function tagList(tags) {
    const preview = tags.preview && tags.codes.includes(tags.preview) ? tags.preview : tags.codes[0];
    const p = S.pieces[preview];
    const chips = tags.codes.map((c) => {
      const piece = S.pieces[c] || {};
      return `<button data-act="previewTag" data-code="${esc(c)}" aria-pressed="${c === preview}"><b>${esc(c.replace(/^D-/, ''))}</b>${piece.s ? `<span>${esc(piece.s)}</span>` : ''}</button>`;
    }).join('');
    let stage;
    if (p) stage = `<canvas id="tag-canvas" class="tag-canvas" role="img" aria-label="Tag ${esc(preview)}" data-code="${esc(preview)}"></canvas>`;
    else if (S.online) stage = `<img class="tag-canvas" src="/team/tag/${encodeURIComponent(preview)}.svg" alt="Tag ${esc(preview)}">`;
    else stage = `<p class="muted">${esc(preview)} is not on this phone yet.</p>`;
    const n = tags.codes.length;
    const printing = RP.state.status === 'printing' || RP.state.status === 'connecting';
    let foot;
    if (tags.stage === 'check') {
      foot = `<div class="confirm ok"><strong>Did all ${count(n, 'tag')} come out right?</strong>
        <p class="small">Check each barcode is sharp and nothing is cut off.</p>
        <div class="grid-2"><button class="btn btn-primary" data-act="tagsPrinted">Yes, all printed</button>
        <button class="btn" data-act="printTags">Print again</button></div></div>`;
    } else if (!RP.supported) {
      foot = `<button class="btn btn-block btn-big" data-act="tagsDone">Print them later</button>
        <span class="small muted center">They stay on the list of pieces without a printed tag.</span>`;
    } else if (RP.state.status === 'printing') {
      foot = `<button class="btn btn-block btn-big" data-act="stopPrint"${RP.state.stopping ? ' disabled' : ''}>${RP.state.stopping ? 'Stopping after this tag…' : `Stop printing · ${Math.min(RP.state.done + 1, RP.state.total)} of ${RP.state.total}`}</button>`;
    } else if (tagsLeft(tags).length) {
      const left = tagsLeft(tags).length;
      foot = `<div class="grid-2"><button class="btn btn-primary btn-big" data-act="printLeft"${printing ? ' disabled' : ''}>${ICON.printer}Print the ${count(left, 'tag')} left</button>
        <button class="btn btn-big" data-act="printTags"${printing ? ' disabled' : ''}>Print all ${n}</button></div>`;
    } else {
      foot = `<button class="btn btn-primary btn-block btn-big" data-act="printTags"${printing ? ' disabled' : ''}>${ICON.printer}${printing ? 'Printing…' : `Print ${count(n, 'tag')}`}</button>`;
    }
    return `
      <section class="tag-stage" aria-label="Tag preview">${stage}
        <span class="small muted">What prints · ${p ? `${esc(labelSize())} · ${RP.settings.dpi} dpi` : '50 × 25 mm'}</span></section>
      <section class="stack tight"><div class="spread"><h2 class="section-title">${count(n, 'tag')} · tap one to see it</h2>
        <button class="link-btn" data-act="clearTags">Clear the list</button></div>
        <div class="tag-chips">${chips}</div></section>
      ${scanBox('Scan or type a code to add a tag')}
      ${printerCard()}
      <div class="sticky-foot">${foot}</div>`;
  }

  function tagEmpty() {
    const untagged = Object.values(S.pieces).filter((p) => p.st === 'IN_STOCK' && !p.tag);
    return `${untagged.length ? `<div class="card stack"><h2 class="mid">${count(untagged.length, 'piece')} without a printed tag</h2>
        <p class="muted small">${esc(untagged.slice(0, 8).map((p) => p.c).join(', '))}${untagged.length > 8 ? ' …' : ''}</p>
        <button class="btn btn-primary btn-block" data-act="tagUntagged">Add all ${untagged.length} to the list</button></div>`
      : '<p class="muted">Every piece in stock has a printed tag.</p>'}
      <section class="stack tight"><h2 class="section-title">Reprint a tag</h2>${scanBox('Scan or type a code to reprint')}</section>
      ${printerCard()}`;
  }

  function tagsDone(tags) {
    const n = tags.codes.length;
    return `<section class="screen">${switcher('record')}${purchaseTop('record', { sub: 'All three steps done' })}${steps(4)}
      <div class="card stack done-card"><div class="done-mark">${ICON.check}</div>
        <h2 class="mid">${count(n, 'tag')} printed</h2>
        <p>Pin each tag on with the tag gun. A design goes on the website once it also has a photo.</p></div>
      <div class="actions"><button class="btn btn-primary btn-block btn-big" data-act="tagsDone">Add the next bill</button>
        <button class="btn btn-block" data-act="tagsToPhotos">Add website photos</button></div></section>`;
  }

  function addTag(code) {
    const p = S.pieces[code];
    if (!p) return fail(`${code} is not in the stock list on this phone.`);
    if (!S.tags || S.tags.stage === 'done') S.tags = { codes: [], stage: 'list' };
    if (!S.tags.codes.includes(code)) S.tags.codes.push(code);
    S.tags.preview = code;
    S.tags.stage = 'list';
    save('tags');
    beep(true);
    render();
    return `${code} added`;
  }

  // ── Purchase: website photos ────────────────────────────────────────────
  SCREENS.photos = () => {
    const need = ((S.home && S.home.attention) || []).find((a) => a.kind === 'photo');
    const list = need ? need.products : [];
    const lookup = S.ui.photoFor;
    const row = (dressId, title) => `<div class="item"><span class="what"><span class="code">${esc(dressId)}</span><span>${esc(title)}</span></span>
      <label class="btn btn-small btn-primary">${ICON.camera}Take<input type="file" accept="image/*" capture="environment" data-file="product" data-dress="${esc(dressId)}" hidden></label>
      <label class="btn btn-small">Choose<input type="file" accept="image/*" data-file="product" data-dress="${esc(dressId)}" hidden></label></div>`;
    return `<section class="screen">${switcher('record')}${topBar('Website photos', { back: 'record', sub: 'A design goes on the website with a photo and a printed tag' })}
      ${list.length ? `<section class="stack tight"><h2 class="section-title">Need a photo · ${list.length}</h2><div class="list">${list.map((p) => row(p.dress_id, p.title)).join('')}</div></section>`
        : '<p class="muted">Every design in stock has a photo.</p>'}
      <section class="stack tight"><h2 class="section-title">Replace a design's photo</h2>${scanBox('Scan any of its tags, or type D-1020')}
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
    if (navigator.onLine === false) { toast('Adding a photo needs a connection.', true); return; }
    toast('Saving the photo…');
    try {
      const photo = await shrinkPhoto(file, 1600, 0.86);
      const form = new FormData();
      form.append('photo', photo, 'photo.jpg');
      const r = await api(`/team/api/products/${encodeURIComponent(dressId)}/photo`, { method: 'POST', form });
      toast(r.status === 'PUBLISHED' ? `${dressId} is on the website now.` : `Photo saved. ${dressId} goes on the website once its tag is printed.`);
      S.ui.photoFor = null;
      syncNow({ home: true });
    } catch (e) {
      toast(e.message, true);
    }
  }

  // ── Purchase: Return, goods going back to a supplier ──────────────────
  // Scan the pieces going back. The server checks each one and says whose it
  // is and what it cost (this phone's stock list has neither), so a return
  // needs the internet. One supplier per return: the one on the pieces'
  // bills, or for pieces with no bill, the one picked from the list. Then the
  // reason, a check, and the return gets its number. It can be undone today.
  const retSupplier = (R) => (R.items.find((i) => i.supplier) || {}).supplier || '';
  const retTo = (R) => retSupplier(R) || R.supplier;
  const retTotal = (R) => R.items.reduce((s, i) => s + (i.cost_paise || 0), 0);
  const retOffline = () => alertBox('warn', 'Offline', 'A return needs the internet: each piece is checked with the server. Try again when the phone is back online.');
  let savingReturn = false;

  function retRow(i, removable) {
    const detail = [sizeText(i.size), i.supplier || 'No supplier bill', i.bill_no ? `bill ${i.bill_no}` : '', i.missing ? 'was marked missing' : ''].filter(Boolean).join(' · ');
    return `<div class="cart-item">
        <span class="what"><span><span class="code">${esc(i.code)}</span> ${esc(i.title)}</span>
          <span class="small muted">${esc(detail)}</span></span>
        <span class="num-col"><span class="price">${inr(i.cost_paise)}</span><span class="small muted">cost</span></span>
        ${removable ? `<button class="remove" data-act="unret" data-code="${esc(i.code)}" aria-label="Remove ${esc(i.code)}">×</button>` : ''}
      </div>`;
  }

  // For pieces with no supplier bill: the shop's suppliers, latest bill first.
  function retSupplierPicks(R) {
    const names = S.suppliers;
    if (!names.length) return alertBox('warn', 'No suppliers on this phone yet', 'Update the stock list in Master, Settings, then try again.');
    const top = names.slice(0, 6);
    const rest = names.slice(6);
    const picked = R.supplier && !top.some((n) => sameName(n, R.supplier)) ? R.supplier : '';
    return `<section class="stack tight" aria-labelledby="ret-to">
        <span class="field-label" id="ret-to">${R.items.length === 1 ? 'This piece has' : 'These pieces have'} no supplier bill. Which supplier are they going back to?</span>
        <div class="picks" role="group" aria-labelledby="ret-to">
          ${top.map((n) => `<button class="pick" data-act="retSupplier" data-name="${esc(n)}" aria-pressed="${sameName(n, R.supplier)}">${esc(n)}</button>`).join('')}
        </div>
        ${rest.length ? `<label class="field"><span>Someone else on the list</span><select data-bind="ret.supplier">
          <option value=""${picked ? '' : ' selected'}>Choose…</option>
          ${rest.map((n) => `<option value="${esc(n)}"${sameName(n, picked) ? ' selected' : ''}>${esc(n)}</option>`).join('')}</select></label>` : ''}
      </section>`;
  }

  function recentReturns() {
    const { data, error } = S.retList;
    let body;
    if (error) body = `<p class="small muted">${esc(error)}</p>`;
    else if (!data) body = `<p class="small muted">${S.online ? 'Loading…' : 'Shown when the phone is online.'}</p>`;
    else if (!data.returns.length) body = '<p class="muted small">Nothing has gone back to a supplier yet.</p>';
    else {
      body = `<div class="list">${data.returns.map((r) => {
        const ask = S.ui.retUndo === r.id;
        const line = [fmtDay(r.at, { day: 'numeric', month: 'short' }), count(r.pieces, 'piece'), r.cancelled ? 'Undone' : '', r.note].filter(Boolean).join(' · ');
        return `<div class="item"><span class="what"><span><span class="code">${esc(r.return_no)}</span> ${esc(r.supplier)}</span>
            <span class="small muted">${esc(line)}</span>
            ${ask ? `<span class="confirm" role="alertdialog" aria-label="Undo this return"><strong>Undo return ${esc(r.return_no)}?</strong>
              <span class="small">Its ${count(r.pieces, 'piece')} go back into stock where they were.</span>
              <span class="row"><button class="btn btn-danger btn-small" data-act="retUndo" data-id="${esc(r.id)}"${S.online ? '' : ' disabled'}>Undo it</button>
              <button class="btn btn-small" data-act="retUndoNo">Keep it</button></span></span>`
              : r.can_undo ? `<span class="row"><button class="btn btn-quiet btn-small" data-act="retUndoAsk" data-id="${esc(r.id)}">Undo</button></span>` : ''}</span>
          <span class="num-col"><span class="price${r.cancelled ? ' muted' : ''}">${inr(r.total_cost_paise)}</span></span></div>`;
      }).join('')}</div>
      <p class="small muted">A return can be undone on the day it was made.</p>`;
    }
    return `<section class="stack tight" aria-labelledby="ret-recent"><h2 class="section-title" id="ret-recent">Recent returns</h2>${body}</section>`;
  }

  SCREENS.return = () => {
    const R = S.ret;
    const head = `${switcher('record')}${purchaseTop('return')}`;
    if (R.done) return returnDone(head, R.done);
    const to = retTo(R);
    const total = retTotal(R);
    const n = R.items.length;
    if (R.confirm && n && to) {
      return `<section class="screen">${head}
        <div class="card stack">
          <h2 class="mid">Send ${count(n, 'piece')} back to ${esc(to)}?</h2>
          <div class="cart">${R.items.map((i) => retRow(i, false)).join('')}</div>
          <div class="total"><span class="muted">Cost</span><strong>${inr(total)}</strong></div>
          ${R.note ? `<p><span class="muted">Why:</span> ${esc(R.note)}</p>` : ''}
          <p class="small muted">They come off the stock list and the website. If it is a mistake, it can be undone today.</p>
        </div>
        ${S.online ? '' : retOffline()}
        <div class="sticky-foot">
          <button class="btn btn-primary btn-block btn-big" data-act="saveReturn" id="save-return"${savingReturn ? ' disabled' : ''}>${savingReturn ? 'Saving…' : 'Yes, send them back'}</button>
          <button class="btn btn-quiet" data-act="retEdit">Change something</button>
        </div>
      </section>`;
    }
    const fromBill = retSupplier(R);
    const supplier = !n ? '' : fromBill
      ? `<p>Going back to <strong>${esc(fromBill)}</strong>, from ${n === 1 ? 'its' : 'their'} supplier bill.</p>`
      : retSupplierPicks(R);
    return `<section class="screen">${head}
      ${S.online ? '' : retOffline()}
      ${scanBox('Scan a tag, or type its code', true)}
      <section class="stack tight" aria-labelledby="ret-h">
        <h2 class="section-title" id="ret-h">${n ? `${count(n, 'piece')} going back` : 'Going back to the supplier'}</h2>
        ${n ? `<div class="cart">${R.items.map((i) => retRow(i, true)).join('')}</div>` : `<div class="empty-cart"><p>Scan the tag on each piece going back to the supplier.</p>
          <p class="small muted">Only pieces in stock can go back, all from one supplier.</p></div>`}
      </section>
      ${supplier}
      ${n ? `<label class="field"><span>Why are they going back?</span>
        <input type="text" autocomplete="off" maxlength="200" placeholder="Optional, e.g. stitching fault" value="${esc(R.note || '')}" data-bind="ret.note"></label>` : recentReturns()}
      <div class="sticky-foot">
        <div class="total"><span class="muted">Cost</span><strong>${inr(total)}</strong></div>
        <span class="small muted">${n ? `${count(n, 'piece')}${to ? ` to ${esc(to)}` : ''}` : 'Scan a tag to start'}</span>
        <button class="btn btn-primary btn-block btn-big" data-act="retNext" ${n && to ? '' : 'disabled'}>Check the return</button>
      </div>
    </section>`;
  };

  function returnDone(head, r) {
    const ask = S.ui.retUndo === r.id;
    const undo = r.cancelled ? '' : !r.can_undo ? '' : ask
      ? `<div class="confirm" role="alertdialog" aria-label="Undo this return"><strong>Undo return ${esc(r.return_no)}?</strong>
          <p class="small">Its ${count(r.pieces, 'piece')} go back into stock where they were.</p>
          <div class="row"><button class="btn btn-danger btn-small" data-act="retUndo" data-id="${esc(r.id)}"${S.online ? '' : ' disabled'}>Undo it</button>
          <button class="btn btn-small" data-act="retUndoNo">Keep it</button></div></div>`
      : `<button class="btn btn-quiet btn-block" data-act="retUndoAsk" data-id="${esc(r.id)}">Undo this return</button>`;
    const codes = r.items.map((i) => i.code);
    return `<section class="screen">${head}
      <div class="card stack done-card">
        ${r.cancelled ? '' : `<div class="done-mark">${ICON.check}</div>`}
        <h2 class="mid">${r.cancelled ? `Return ${esc(r.return_no)} undone` : `Return ${esc(r.return_no)} saved`}</h2>
        <p>${count(r.pieces, 'piece')} ${r.cancelled ? (r.pieces === 1 ? 'was going' : 'were going') : 'going'} back to <strong>${esc(r.supplier)}</strong> · cost ${inr(r.total_cost_paise)}</p>
        ${r.note ? `<p><span class="muted">Why:</span> ${esc(r.note)}</p>` : ''}
        <div class="cart">${r.items.map((i) => retRow({ ...i, supplier: r.supplier }, false)).join('')}</div>
        <p class="small muted">${esc(codes.join(', '))} ${r.cancelled ? `${codes.length === 1 ? 'is' : 'are'} back in stock.` : `${codes.length === 1 ? 'is' : 'are'} off the stock list and the website.`}</p>
      </div>
      <button class="btn btn-primary btn-block btn-big" data-act="nextReturn">Start another return</button>
      ${undo}
    </section>`;
  }

  async function loadReturns() {
    if (!S.online) return;
    try {
      S.retList = { data: await api('/team/api/returns'), error: '' };
    } catch (e) {
      S.retList = { data: S.retList.data, error: e.message };
    }
    if (route() === 'return' && !busyTyping()) render();
  }

  // A scan on the Return screen: ask the server about the piece.
  function retScan(code) {
    if (S.ret.done) { S.ret = freshRet(); S.ui.retUndo = null; }
    const R = S.ret;
    R.confirm = false;
    if (R.items.some((i) => i.code === code)) return fail(`${code} is already in this return.`);
    if (navigator.onLine === false) return fail('A return needs the internet. Try again when the phone is back online.');
    api(`/team/api/returns/piece/${encodeURIComponent(code)}`).then((p) => {
      const X = S.ret; // the screen may have moved on meanwhile
      if (X.items.some((i) => i.code === p.code)) return;
      const from = retSupplier(X);
      if (p.supplier && from && !sameName(p.supplier, from)) {
        fail(`${p.code} is from ${p.supplier}. This return is for ${from}. Send each supplier's pieces back on their own.`);
        return;
      }
      if (p.supplier && !from && X.supplier && !sameName(p.supplier, X.supplier)) {
        fail(`${p.code} is from ${p.supplier}, not ${X.supplier}. Send each supplier's pieces back on their own.`);
        return;
      }
      X.items.push(p);
      X.ref = null; // a different return now: it gets a new reference
      save('ret');
      beep(true);
      render();
    }).catch((e) => { fail(e.message); });
    return 'Checking…';
  }

  async function saveReturn(el) {
    const R = S.ret;
    if (savingReturn || !R.items.length) return;
    if (!retTo(R)) { R.confirm = false; render(); toast('Pick the supplier they are going back to.', true); return; }
    if (navigator.onLine === false) { toast('A return needs the internet. Try again when the phone is back online.', true); return; }
    if (!R.ref) { R.ref = newRef(); save('ret'); } // a retry after a lost answer sends the same reference
    savingReturn = true;
    el.disabled = true;
    el.textContent = 'Saving…';
    try {
      const done = await api('/team/api/returns', {
        method: 'POST',
        json: { ref: R.ref, codes: R.items.map((i) => i.code), supplier: retSupplier(R) ? '' : R.supplier, note: String(R.note || '').trim() },
      });
      S.ret = { ...freshRet(), done };
      S.ui.retUndo = null;
      save('ret');
      syncNow({ home: false }); // the pieces leave this phone's stock list
      loadReturns();
    } catch (e) {
      toast(e.message, true);
    } finally {
      savingReturn = false;
    }
    render();
  }

  async function undoReturn(id) {
    if (!S.online) { toast('Undoing a return needs the internet.', true); return; }
    try {
      const r = await api(`/team/api/returns/${encodeURIComponent(id)}/undo`, { method: 'POST', json: {} });
      if (S.ret.done && S.ret.done.id === r.id) { S.ret.done = r; save('ret'); }
      toast(`Return ${r.return_no} is undone. Its pieces are back in stock.`);
      syncNow({ home: false });
      loadReturns();
    } catch (e) {
      toast(e.message, true);
    }
    S.ui.retUndo = null;
    render();
  }

  // ── Sale ──────────────────────────────────────────────────────────────
  function saleTotals(items) {
    const total = items.reduce((s, i) => s + (i.price || 0), 0);
    return { total, line: items.length ? count(items.length, 'piece') : 'Scan a tag to start' };
  }

  const placeName = (where) => (where == null ? 'Home' : ((S.exhibitions.find((e) => e.location_id === where) || {}).name || 'Exhibition'));
  const PAY_LABEL = { CARD: 'Card', UPI: 'Google Pay', CASH: 'Cash', EVEN: 'Even exchange' };
  const sizeText = (size) => (!size ? '' : /^free/i.test(size) ? 'Free size' : `Size ${size}`);

  // Where a sale or exchange happens: at home (the shop) or at an open
  // exhibition. Always on screen, so it is chosen, not remembered.
  function placePicker() {
    const shows = openShows();
    const where = S.sell.where;
    return `<div class="picks" role="group" aria-label="Selling at">
      <button class="pick" data-act="where" data-id="" aria-pressed="${where == null}">Home</button>
      ${shows.map((e) => `<button class="pick" data-act="where" data-id="${e.location_id}" aria-pressed="${where === e.location_id}">${esc(e.name)}</button>`).join('')}
      ${shows.length ? '' : '<button class="pick off" data-act="noShow">At an exhibition</button>'}
    </div>`;
  }

  // The Sale view's title is also its switch between a sale and an exchange.
  function saleTop(current) {
    const tab = (id, label) => `<button type="button" class="title-tab" data-act="go" data-to="${id}"${current === id ? ' aria-current="page"' : ''}>${label}</button>`;
    return `<header class="top">
      <nav class="title-tabs" aria-label="Sale or exchange"><h1 class="sr-only">${current === 'exchange' ? 'Exchange' : 'Sale'}</h1>${tab('sale', 'Sale')}${tab('exchange', 'Exchange')}</nav>
      <div class="top-right">${statusChip()}</div></header>`;
  }

  // WhatsApp numbers: India by default. Customers abroad (NRI) get their
  // country's code; the server stores the number with it (+14155550123).
  const COUNTRIES = [['91', '+91', 'India'], ['1', '+1', 'US and Canada'], ['44', '+44', 'UK'], ['971', '+971', 'UAE'],
    ['65', '+65', 'Singapore'], ['61', '+61', 'Australia']];
  function phoneField(key, st) {
    const cc = st.cc || '91';
    const shown = (COUNTRIES.find((c) => c[0] === cc) || COUNTRIES[0])[1];
    return `<div class="field"><span id="${key}-phone-l">Customer's phone number</span>
      <span class="prefixed phone">
        <span class="cc"><span aria-hidden="true">${shown}</span>
          <select data-bind="${key}.cc" aria-label="Country">${COUNTRIES.map(([c, code, name]) => `<option value="${c}"${c === cc ? ' selected' : ''}>${name} ${code}</option>`).join('')}</select></span>
        <input type="tel" inputmode="tel" autocomplete="off" aria-labelledby="${key}-phone-l"
          placeholder="${cc === '91' ? '10-digit mobile number' : 'Number without the country code'}" value="${esc(st.phone || '')}" data-bind="${key}.phone"></span></div>`;
  }

  // The number as the server takes it, or what is wrong with it.
  function phoneOut(st) {
    const raw = String(st.phone || '').trim();
    if (!raw) return { value: '' };
    let d = digits(raw);
    if (raw.startsWith('+')) return d.length >= 8 && d.length <= 15 ? { value: '+' + d } : { error: 'Check the phone number.' };
    const cc = st.cc || '91';
    if (cc === '91') {
      if (d.length === 11 && d.startsWith('0')) d = d.slice(1); // 09876543210
      if (d.length === 12 && d.startsWith('91')) d = d.slice(2);
      return d.length === 10 ? { value: '+91' + d } : { error: 'The phone number should have 10 digits.' };
    }
    d = d.replace(/^0+/, ''); // a UK 07700 … number
    if (d.startsWith(cc) && d.length > 10) d = d.slice(cc.length);
    if (cc === '1') return d.length === 10 ? { value: '+1' + d } : { error: 'A US or Canada number has 10 digits.' };
    return d.length >= 6 && d.length <= 12 ? { value: '+' + cc + d } : { error: 'Check the phone number.' };
  }

  // Digits with a country code (from a saved bill) → the country and the rest.
  function splitPhone(value) {
    const d = digits(value);
    if (!d) return { cc: '91', phone: '' };
    const cc = ['971', '91', '44', '65', '61', '1'].find((c) => d.startsWith(c)
      && (c !== '91' || d.length === 12) && (c !== '1' || d.length === 11));
    return cc ? { cc, phone: d.slice(cc.length) } : { cc: '91', phone: '+' + d };
  }
  function fmtPhone(value) {
    const d = digits(value);
    if (d.length === 12 && d.startsWith('91')) return `+91 ${d.slice(2, 7)} ${d.slice(7)}`;
    if (d.length === 11 && d.startsWith('1')) return `+1 ${d.slice(1, 4)} ${d.slice(4, 7)} ${d.slice(7)}`;
    return d ? '+' + d : '';
  }

  // One piece in a sale (or taken on an exchange), with its price to change.
  function cartItem(i, n, key, removeAct) {
    const p = S.pieces[i.code] || {};
    return `<div class="cart-item">
        <span class="what"><span><span class="code">${esc(i.code)}</span> ${esc(p.t || '')}</span>
          <span class="row small muted">${p.s ? esc(sizeText(p.s)) : ''}
          ${i.price !== p.p && p.p ? `<span>tag ${inr(p.p)}</span>` : ''}</span></span>
        <label class="price-field"><span class="sr-only">Price of ${esc(i.code)} in rupees</span><span aria-hidden="true">₹</span>
          <input type="number" inputmode="numeric" min="1" value="${rupees(i.price)}" data-bind="${key}.items.${n}.price" data-type="rupees"></label>
        <button class="remove" data-act="${removeAct}" data-code="${esc(i.code)}" aria-label="Remove ${esc(i.code)}">×</button>
      </div>`;
  }

  function todaySales() {
    const t = todayTotals();
    const rows = [];
    const row = (code, title, note, price) => `<div class="item"><span class="what"><span><span class="code">${esc(code)}</span> ${esc(title)}</span>
        <span class="small muted">${note}</span></span><span class="price">${inr(price)}</span></div>`;
    t.pending.forEach((op) => {
      const who = op.customer_name ? `${esc(op.customer_name)} · ` : '';
      (op.back_items || []).forEach((i) => rows.push(row(i.code, i.title, `${who}brought back · waiting to send`, -i.price_paise)));
      op.items.forEach((i) => rows.push(row(i.code, (S.pieces[i.code] || {}).t || '',
        `${who}${op.kind === 'exchange' ? 'exchange' : esc(PAY_LABEL[op.payment] || '')} · waiting to send`, i.price_paise)));
    });
    ((t.home && t.home.sold_today) || []).forEach((i) => rows.push(row(i.code, i.title,
      `${i.customer_name ? `${esc(i.customer_name)} · ` : ''}${i.returned ? 'brought back' : i.exchange ? 'exchange' : esc(i.payment_label)} · ${esc(i.bill_no)}`,
      i.price_paise)));
    return `<section class="stack tight" aria-labelledby="today-h">
      <h2 class="section-title" id="today-h">Today · ${count(t.bills, 'bill')} · ${inr(t.paise)}</h2>
      ${rows.length ? `<div class="list">${rows.join('')}</div>` : '<p class="muted small">No sales yet today.</p>'}</section>`;
  }

  SCREENS.sale = () => {
    const sale = S.sell;
    if (sale.done) return saleDone(sale.done);
    const items = sale.items.map((i, n) => cartItem(i, n, 'sell', 'unsell')).join('');
    const totals = saleTotals(sale.items);
    const pays = [['CARD', 'Card'], ['UPI', 'Google Pay'], ['CASH', 'Cash']];
    return `<section class="screen">
      ${switcher('sale')}
      ${saleTop('sale')}
      ${notesFor('sale')}
      ${placePicker()}
      ${scanBox('Scan a tag, or type its code', true)}
      <section class="stack tight" aria-labelledby="cart-h">
        <h2 class="section-title" id="cart-h">${sale.items.length ? `${count(sale.items.length, 'piece')} in this sale` : 'This sale'}</h2>
        ${items ? `<div class="cart">${items}</div>` : `<div class="empty-cart"><p>Scan the tag on each piece the customer is buying.</p>
          <p class="small muted">The Bluetooth scanner works on any screen. Or tap the camera.</p></div>`}
      </section>
      <label class="field"><span>Customer's name</span>
        <input type="text" autocomplete="off" autocapitalize="words" spellcheck="false" enterkeyhint="next" maxlength="80"
          placeholder="Optional" value="${esc(sale.name || '')}" data-bind="sell.name"></label>
      ${phoneField('sell', sale)}
      <div class="stack tight"><span class="field-label">Paid by</span><div class="segmented" role="group" aria-label="Paid by">
        ${pays.map(([id, label]) => `<button data-act="pay" data-id="${id}" aria-pressed="${sale.payment === id}">${label}</button>`).join('')}
      </div></div>
      ${sale.items.length ? '' : todaySales()}
      <div class="sticky-foot">
        <div class="total"><span class="muted">Total</span><strong id="sell-total">${inr(totals.total)}</strong></div>
        <span class="small muted" id="sell-line">${esc(totals.line)}</span>
        <button class="btn btn-primary btn-block btn-big" data-act="completeSale" id="complete-sale" ${sale.items.length ? '' : 'disabled'}>Complete sale · ${inr(totals.total)}</button>
      </div>
    </section>`;
  };

  // Every bill message ends with the shop's website and Instagram. ?ref=bill
  // lets Master's Website count the people who came from a bill.
  const SHOP_LINKS = ['', 'See our latest pieces: https://www.rangoli-boutique.com/?ref=bill', 'Instagram: https://www.instagram.com/rangoli.poonam/'];

  /**
   * The WhatsApp message: the bill itself (each piece, its size and price, the
   * total and how it was paid), then the website and Instagram. No GST.
   * WhatsApp shows *text* in bold.
   */
  function billMessage(sale) {
    const shop = (S.shop && S.shop.name) || 'Rangoli Boutique';
    const first = String(sale.customer_name || '').split(' ')[0];
    const day = sale.at ? fmtDay(sale.at, { day: 'numeric', month: 'short', year: 'numeric' }) : '';
    const line = (i, n) => `${n + 1}. ${i.title || i.code}${i.size ? ` · ${sizeText(i.size).replace(/^Size /, '')}` : ''} · ${inr(Math.abs(i.price_paise))}`;
    const hello = `${first ? `Hi ${first}, thank you` : 'Thank you'} for shopping at ${shop}!`;
    if (sale.exchange_of) {
      const back = (sale.items || []).filter((i) => i.returned);
      const taken = (sale.items || []).filter((i) => !i.returned);
      return [
        hello, '',
        `*Exchange ${sale.bill_no}*${day ? ` · ${day}` : ''}`, `For bill ${sale.exchange_of}`, '',
        'Brought back', ...back.map(line), '',
        'Taken instead', ...taken.map(line), '',
        moneyLine(sale, true),
        ...SHOP_LINKS,
      ].join('\n');
    }
    return [
      hello, '',
      `*Bill ${sale.bill_no}*${day ? ` · ${day}` : ''}`, '',
      ...(sale.items || []).map(line), '',
      `*Total ${inr(sale.total_paise)}*`,
      `Paid by ${sale.payment_label}`,
      ...SHOP_LINKS,
    ].join('\n');
  }

  // How the difference on an exchange was settled.
  function moneyLine(sale, toCustomer) {
    const total = sale.total_paise;
    const how = sale.payment === 'CASH' ? 'in cash' : `by ${sale.payment_label}`;
    if (!total || sale.payment === 'EVEN') return toCustomer ? '*Even exchange*: nothing to pay.' : 'Even exchange';
    if (total > 0) return toCustomer ? `*You paid ${inr(total)}* ${how}` : `Customer paid ${inr(total)} ${how}`;
    return toCustomer ? `*We gave back ${inr(-total)}* ${how}` : `Given back ${inr(-total)} ${how}`;
  }

  const waLink = (sale) => `https://wa.me/${digits(sale.customer_phone)}?text=${encodeURIComponent(billMessage(sale))}`;
  // A text message has no bold, so the *stars* go. "?&body=" opens with the text on both iPhone and Android.
  const smsLink = (sale) => `sms:+${digits(sale.customer_phone)}?&body=${encodeURIComponent(billMessage(sale).replace(/\*/g, ''))}`;
  const sendButtons = (sale, what) => `<a class="btn btn-primary btn-block btn-big" href="${esc(waLink(sale))}" target="_blank" rel="noopener">Send ${what} on WhatsApp</a>
        <a class="btn btn-block btn-big" href="${esc(smsLink(sale))}">Send ${what} as a text message</a>`;

  function saleDone(done) {
    const saved = S.sales[done.ref];
    const pending = S.outbox.some((op) => op.ref === done.ref);
    const refused = !!(saved && saved.failed);
    let bill;
    if (refused) {
      bill = alertBox('bad', 'The sale was not saved', saved.failed);
    } else if (saved && saved.customer_phone) {
      bill = `<p>Bill <strong>${esc(saved.bill_no)}</strong>${saved.customer_name ? ` for ${esc(saved.customer_name)}` : ''}, paid by ${esc(saved.payment_label)}.</p>
        ${sendButtons(saved, 'the bill')}
        <p class="small muted">Each opens with the bill ready to send. <a href="${esc(saved.bill_url)}" target="_blank" rel="noopener">See the bill</a></p>`;
    } else if (saved) {
      bill = `<p>Bill <strong>${esc(saved.bill_no)}</strong>${saved.customer_name ? ` for ${esc(saved.customer_name)}` : ''}, paid by ${esc(saved.payment_label)}. No phone number was given.</p>
        <p class="small muted"><a href="${esc(saved.bill_url)}" target="_blank" rel="noopener">See the bill</a></p>`;
    } else {
      bill = `<p class="muted">${pending && !S.online ? 'Saved on this phone. The bill number and the buttons to send the bill come as soon as the phone is back online.' : 'Sending…'}</p>`;
    }
    const t = todayTotals();
    // What the server really sold may be less than what the phone sent.
    const total = saved && !refused && saved.total_paise != null ? saved.total_paise : done.total;
    const codes = saved && !refused && Array.isArray(saved.items) ? saved.items.map((i) => i.code) : done.codes;
    return `<section class="screen">
      ${switcher('sale')}
      ${saleTop('sale')}
      ${notesFor('sale')}
      <div class="card stack done-card">
        ${refused ? '' : `<div class="done-mark">${ICON.check}</div>`}
        <h2 class="mid">${refused ? 'Sale not saved' : `Sale saved · ${inr(total)}`}</h2>
        ${bill}
        ${refused || !codes.length ? '' : `<p class="small muted">${esc(codes.join(', '))} ${codes.length === 1 ? 'is' : 'are'} out of the stock list.</p>`}
      </div>
      <button class="btn btn-block btn-big${saved && saved.customer_phone && !saved.failed ? '' : ' btn-primary'}" data-act="nextCustomer">Next customer</button>
      <p class="small muted center">Sold today, all places: ${count(t.bills, 'bill')} · ${inr(t.paise)}</p>
    </section>`;
  }

  function addToSale(code) {
    if (S.sell.done) S.sell.done = null; // a scan on the "sale saved" screen starts the next customer
    const p = S.pieces[code];
    if (!p) return fail(`${code} is not in the stock list on this phone.`);
    if (isGone(p)) return fail(goneNote(code, p));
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

  // ── Exchange ──────────────────────────────────────────────────────────
  // Scan a piece the customer brought back: its bill opens with that piece
  // ticked. Then scan what they take instead; the difference is paid, given
  // back (cash or Google Pay), or nothing when it is even. No time limit.
  function exchTotals() {
    const X = S.exch;
    const back = X.bill ? X.bill.items.filter((i) => X.returns.includes(i.code)).reduce((s, i) => s + i.price_paise, 0) : 0;
    const taken = X.items.reduce((s, i) => s + (i.price || 0), 0);
    const diff = taken - back;
    return {
      back, taken, diff,
      ready: X.returns.length > 0 && X.items.length > 0,
      label: diff > 0 ? 'Customer pays' : diff < 0 ? 'Give back' : 'Even exchange',
      line: `Brought back ${inr(back)} · taken ${inr(taken)}`,
    };
  }
  const exchSign = (t) => `${Math.sign(t.diff)}${t.ready ? 'r' : ''}`; // what the payment choices depend on
  const exchPay = (diff, chosen) => {
    const allowed = diff > 0 ? ['CARD', 'UPI', 'CASH'] : diff < 0 ? ['CASH', 'UPI'] : ['EVEN'];
    return allowed.includes(chosen) ? chosen : allowed[0];
  };
  const billLine = (b) => [
    fmtDay(b.at, { day: 'numeric', month: 'short', year: 'numeric' }),
    b.customer_name || fmtPhone(b.customer_phone) || 'No name',
    count(b.items.length, 'piece'),
    inr(b.total_paise),
  ].join(' · ');

  SCREENS.exchange = () => {
    const X = S.exch;
    if (X.done) return exchangeDone(X.done);
    const head = `${switcher('sale')}${saleTop('exchange')}${notesFor('sale')}${placePicker()}`;
    if (!X.bill) {
      const many = X.results && X.results.length > 1;
      return `<section class="screen">${head}
        ${scanBox('Scan a piece, or type the bill', true)}
        <p class="small muted">Scanning the tag of a piece the customer brought back opens its bill. You can also type the bill number, their phone number or their name.</p>
        ${X.loading ? '<p class="muted">Looking for the bill…</p>' : ''}
        ${X.error ? alertBox('bad', X.error, '') : ''}
        ${many ? `<section class="stack tight" aria-labelledby="found-h">
          <h2 class="section-title" id="found-h">${count(X.results.length, 'bill')} found</h2>
          <div class="list">${X.results.map((b, n) => `<button type="button" class="list-row" data-act="pickBill" data-n="${n}">
            <span class="what"><strong>Bill ${esc(b.bill_no)}</strong><span class="small muted">${esc(billLine(b))}</span></span>${ICON.chevron}</button>`).join('')}</div>
        </section>` : ''}
      </section>`;
    }
    const bill = X.bill;
    const t = exchTotals();
    const pay = exchPay(t.diff, X.pay);
    S.ui.exchSign = exchSign(t);
    const backRows = bill.items.map((i) => {
      const info = `<span class="what"><span><span class="code">${esc(i.code)}</span> ${esc(i.title)}</span>`;
      if (i.exchanged) {
        return `<div class="ret-item gone">${info}<span class="small muted">Exchanged on ${esc(fmtDay(i.exchanged.at, { day: 'numeric', month: 'short' }))} · bill ${esc(i.exchanged.bill_no)}</span></span>
          <span class="price">${inr(i.price_paise)}</span></div>`;
      }
      const on = X.returns.includes(i.code);
      return `<button type="button" class="ret-item" data-act="toggleBack" data-code="${esc(i.code)}" aria-pressed="${on}">
        <span class="box" aria-hidden="true">${on ? ICON.check : ''}</span>${info}<span class="small muted">${esc(sizeText(i.size))}</span></span>
        <span class="price">${inr(i.price_paise)}</span></button>`;
    }).join('');
    const taken = X.items.map((i, n) => cartItem(i, n, 'exch', 'unexch')).join('');
    const options = t.diff > 0 ? [['CARD', 'Card'], ['UPI', 'Google Pay'], ['CASH', 'Cash']] : [['CASH', 'Cash'], ['UPI', 'Google Pay']];
    return `<section class="screen">${head}
      <div class="card tight spread">
        <span class="what"><strong>Bill ${esc(bill.bill_no)}</strong><span class="small muted">${esc(billLine(bill))}</span></span>
        <button type="button" class="link-btn" data-act="changeBill">Change</button>
      </div>
      ${scanBox('Scan a tag', true)}
      <section class="stack tight" aria-labelledby="back-h">
        <h2 class="section-title" id="back-h">Brought back · tap or scan</h2>
        <div class="ret-list">${backRows}</div>
      </section>
      <section class="stack tight" aria-labelledby="taken-h">
        <h2 class="section-title" id="taken-h">Taken instead</h2>
        ${taken ? `<div class="cart">${taken}</div>` : '<div class="empty-cart"><p>Scan each piece the customer takes instead.</p></div>'}
      </section>
      <label class="field"><span>Customer's name</span>
        <input type="text" autocomplete="off" autocapitalize="words" spellcheck="false" enterkeyhint="next" maxlength="80"
          placeholder="Optional" value="${esc(X.name || '')}" data-bind="exch.name"></label>
      ${phoneField('exch', X)}
      ${t.ready && t.diff !== 0 ? `<div class="stack tight"><span class="field-label">${t.diff > 0 ? 'Customer pays by' : 'Give back by'}</span>
        <div class="segmented" role="group" aria-label="${t.diff > 0 ? 'Customer pays by' : 'Give back by'}">
        ${options.map(([id, label]) => `<button data-act="exchPay" data-id="${id}" aria-pressed="${pay === id}">${label}</button>`).join('')}</div></div>` : ''}
      <div class="sticky-foot">
        <div class="total"><span class="muted" id="exch-label">${esc(t.label)}</span><strong id="exch-total">${inr(Math.abs(t.diff))}</strong></div>
        <span class="small muted" id="exch-line">${esc(t.line)}</span>
        <button class="btn btn-primary btn-block btn-big" data-act="completeExchange" ${t.ready ? '' : 'disabled'}>Complete exchange</button>
      </div>
    </section>`;
  };

  function exchangeDone(done) {
    const saved = S.sales[done.ref];
    const pending = S.outbox.some((op) => op.ref === done.ref);
    const refused = !!(saved && saved.failed);
    const total = saved && !refused ? saved.total_paise : done.diff;
    let body;
    if (refused) {
      body = alertBox('bad', 'The exchange was not saved', saved.failed);
    } else if (saved) {
      body = `<p>Bill <strong>${esc(saved.bill_no)}</strong>, for bill ${esc(saved.exchange_of)}${saved.customer_name ? ` · ${esc(saved.customer_name)}` : ''}. ${esc(moneyLine(saved, false))}.</p>
        ${saved.customer_phone ? sendButtons(saved, 'it') : ''}
        <p class="small muted"><a href="${esc(saved.bill_url)}" target="_blank" rel="noopener">See the bill</a></p>`;
    } else {
      body = `<p class="muted">${pending && !S.online ? 'Saved on this phone. The bill number comes as soon as the phone is back online.' : 'Sending…'}</p>`;
    }
    const title = refused ? 'Exchange not saved'
      : total > 0 ? `Collect ${inr(total)}` : total < 0 ? `Give back ${inr(-total)}` : 'Even exchange';
    return `<section class="screen">
      ${switcher('sale')}
      ${saleTop('exchange')}
      ${notesFor('sale')}
      <div class="card stack done-card">
        ${refused ? '' : `<div class="done-mark">${ICON.check}</div>`}
        <h2 class="mid">${esc(title)}</h2>
        ${body}
        ${refused || !done.back.length ? '' : `<p class="small muted">${esc(done.back.join(', '))} ${done.back.length === 1 ? 'is' : 'are'} back in stock${S.sell.where == null ? '' : ` at ${esc(placeName(S.sell.where))}`}.</p>
          <button class="btn btn-block" data-act="retag">Print new tags for ${done.back.length === 1 ? 'it' : 'them'}</button>`}
      </div>
      <button class="btn btn-block btn-big${saved && saved.customer_phone && !refused ? '' : ' btn-primary'}" data-act="nextExchange">Next customer</button>
    </section>`;
  }

  async function findBills(q) {
    const X = S.exch;
    if (!q) return;
    if (!S.online) { fail('Finding a bill needs the internet.'); return; }
    Object.assign(X, { q, loading: true, error: '', results: null });
    render();
    try {
      await flush(); // a sale made on this phone a moment ago must reach the server first
      const { bills } = await api('/team/api/sales/find?q=' + encodeURIComponent(q));
      X.loading = false;
      const code = normCode(q);
      const first = bills[0];
      if (first && first.items.some((i) => i.code === code && !i.exchanged)) { pickBill(first, code); return; }
      if (bills.length === 1) { pickBill(first); return; }
      X.results = bills;
      if (!bills.length) { X.error = `No bill found for “${q}”.`; beep(false); }
    } catch (e) {
      X.loading = false;
      X.error = e.message;
    }
    save('exch');
    render();
  }

  function pickBill(bill, code) {
    const phone = splitPhone(bill.customer_phone);
    Object.assign(S.exch, {
      bill, results: null, error: '', loading: false, returns: code ? [code] : [], items: [],
      name: bill.customer_name || '', cc: phone.cc, phone: phone.phone, pay: '',
    });
    save('exch');
    beep(true);
    render();
  }

  function exchAdd(code) {
    const X = S.exch;
    const p = S.pieces[code];
    if (!p) return fail(`${code} is not in the stock list on this phone.`);
    if (isGone(p)) return fail(goneNote(code, p));
    if (X.items.some((i) => i.code === code)) return fail(`${code} is already in this exchange.`);
    X.items.push({ code, price: p.p });
    save('exch');
    beep(true);
    render();
    return `${code} taken instead`;
  }

  // A scan on the Exchange screen: before a bill is open it finds the bill;
  // after, a piece on the bill is brought back and any other piece is taken.
  function exchScan(raw) {
    if (S.exch.done) S.exch = freshExch(); // a scan on the saved screen starts the next exchange
    const X = S.exch;
    if (!X.bill) { findBills(String(raw).trim()); return 'Looking for the bill…'; }
    const code = normCode(raw);
    const line = X.bill.items.find((i) => i.code === code);
    if (line) {
      if (line.exchanged) return fail(`${code} was already exchanged on bill ${line.exchanged.bill_no}.`);
      if (!X.returns.includes(code)) X.returns.push(code);
      save('exch');
      beep(true);
      render();
      return `${code} brought back`;
    }
    if (!S.pieces[code] && S.online) {
      pull(false).then(() => exchAdd(code)).catch(() => exchAdd(code));
      return 'Looking up…';
    }
    return exchAdd(code);
  }

  // ── Master: the lock ──────────────────────────────────────────────────
  function lockScreen() {
    const setup = S.owner && S.owner.setup;
    let body;
    if (setup === 'missing') {
      body = alertBox('warn', 'Master is not set up yet', 'It needs its own owner password, different from the shop password. Add STOCK_OWNER_PASSWORD on the server (Railway), then come back.');
    } else if (setup === 'same') {
      body = alertBox('bad', 'The owner password is the same as the shop password', 'Workers could open Master with it. Change STOCK_OWNER_PASSWORD on the server to a different password.');
    } else {
      const face = !!(S.owner && S.owner.faceid) && FACE.supported();
      // Face ID leads only on a phone that knows it has it; on the shop's
      // other phones the password stays the main way in.
      const faceFirst = face && FACE.knownHere();
      if (face && S.online) primeFaceId();
      body = `<form class="card stack" data-form="unlock">
        ${face ? `<button class="btn${faceFirst ? ' btn-primary' : ''} btn-block btn-big" type="button" data-act="faceUnlock"${S.online ? '' : ' disabled'}>${ICON.face}Unlock with Face ID</button>
          <p class="small muted center">or type the owner password</p>` : ''}
        <label class="field"><span>Owner password</span><input type="password" name="password" autocomplete="current-password" required></label>
        ${S.ui.ownerError ? `<p class="error" role="alert">${esc(S.ui.ownerError)}</p>` : ''}
        <button class="btn${faceFirst ? '' : ' btn-primary'} btn-block btn-big" type="submit"${S.online ? '' : ' disabled'}>Unlock Master</button>
        ${S.online ? '' : '<p class="small muted">Unlocking needs a connection.</p>'}
      </form>`;
    }
    return `<section class="screen">
      ${switcher('master')}
      <div class="lock-hero"><span class="lock-mark">${ICON.lock}</span>
        <h1 class="screen-title">Master is for the owner</h1>
        <p class="muted">Inventory, suppliers, customers, exhibitions, business stats and the website's visitors.</p></div>
      ${body}
      <p class="small muted center">Master locks again after 10 minutes without use.</p>
      <p class="small center"><a href="/team">Looking for Purchase or Sale?</a></p>
    </section>`;
  }

  // ── Master: home ──────────────────────────────────────────────────────
  SCREENS.master = () => {
    const m = S.master;
    const t = todayTotals();
    const localStock = Object.values(S.pieces).filter((p) => p.st === 'IN_STOCK').length;
    const attention = [];
    ((m && m.attention) || []).forEach((a) => {
      const target = { exhibition: `exhibition-${a.exhibition_id}` }[a.kind];
      const record = a.kind === 'tags' || a.kind === 'photo';
      attention.push(listRow({
        act: a.kind === 'missing' ? 'invMissing' : (target || a.kind === 'old' ? 'go' : null), to: a.kind === 'old' ? 'stats' : target,
        href: { photo: '/team#photos', tags: '/team#tags' }[a.kind] || null,
        title: a.title, detail: a.kind === 'photo' ? `${a.detail} · opens Purchase` : a.detail,
        dot: a.kind === 'missing' ? 'bad' : (record ? 'off' : 'warn'),
      }));
    });
    const tile = (attrs, icon, title, detail) => `<${attrs.href ? `a href="${attrs.href}"` : `button type="button" data-act="go" data-to="${attrs.to}"`} class="tile">
      ${icon}<span><strong>${title}</strong><span>${detail}</span></span></${attrs.href ? 'a' : 'button'}>`;
    return `<section class="screen">
      ${switcher('master')}
      ${topBar('Master', {
        sub: `${esc(fmtDay(Date.now(), { weekday: 'short', day: 'numeric', month: 'short' }))} · unlocked`,
        right: `<button class="btn btn-small" data-act="lockMaster">${ICON.lock}Lock</button>`,
      })}
      ${notesFor('master')}
      <section class="ink-card" aria-label="Today">
        <div><span class="eyebrow">Sold today</span><span class="big">${inr(t.paise)}</span>
          <span class="small">${count(t.pieces, 'piece')}${m ? ` · margin ${inr(m.margin_today_paise)}` : ''}</span></div>
        <div><span class="eyebrow">In stock</span><span class="big">${(m ? m.in_stock : localStock).toLocaleString('en-IN')}</span>
          <span class="small">${m ? `pieces · ${inrShort(m.stock_cost_paise)} at cost` : 'pieces'}</span></div>
      </section>
      <nav class="tiles" aria-label="Master">
        ${tile({ to: 'inventory' }, ICON.list, 'Inventory', 'Find and change a piece')}
        ${tile({ to: 'suppliers' }, ICON.truck, 'Suppliers', 'What each one sells')}
        ${tile({ to: 'customers' }, ICON.people, 'Customers', 'Who bought what')}
        ${tile({ to: 'exhibitions' }, ICON.show, 'Exhibitions', 'Pieces out and back')}
        ${tile({ to: 'stats' }, ICON.chart, 'Business stats', 'Profit, sales and bills')}
        ${tile({ to: 'website' }, ICON.globe, 'Website', 'Visitors, WhatsApp taps')}
        ${tile({ to: 'settings' }, ICON.sliders, 'Settings', 'Bill details and this phone')}
      </nav>
      ${attention.length ? `<section class="stack tight" aria-labelledby="attn"><h2 class="section-title" id="attn">Needs attention</h2><div class="list">${attention.join('')}</div></section>` : (m ? '' : '<p class="muted small">Loading…</p>')}
    </section>`;
  };

  // ── Master: inventory ─────────────────────────────────────────────────
  const STATUS_NAME = { IN_STOCK: 'In stock', SOLD: 'Sold', MISSING: 'Missing', RETURNED: 'Returned' };

  function invSub() {
    const d = S.inv.data;
    if (!d) return 'Search by code, name, size or supplier';
    return `${count(d.total, 'piece')} · ${inrShort(d.price_paise)} at tag price · ${inrShort(d.cost_paise)} at cost`;
  }

  function invResults() {
    const inv = S.inv;
    if (inv.error) return alertBox('bad', 'Could not load the pieces', inv.error);
    const d = inv.data;
    if (!d) return '<p class="muted small">Loading…</p>';
    if (!d.pieces.length) return '<p class="muted">No pieces match.</p>';
    const rows = d.pieces.map((p) => `<button type="button" class="item item-btn" data-act="go" data-to="piece-${esc(p.code)}"><span class="what">
        <span><span class="code">${esc(p.code)}</span> ${esc(p.title)}</span>
        <span class="small muted">${esc([p.size ? `Size ${p.size}` : '', p.status === 'IN_STOCK' ? p.place : STATUS_NAME[p.status], p.supplier, p.website === 'PUBLISHED' || p.website === 'SOLD_OUT' ? 'On website' : ''].filter(Boolean).join(' · '))}</span></span>
      <span class="num-col"><span class="price">${inr(p.price_paise)}</span><span class="small muted">cost ${inr(p.cost_paise)}</span></span>${ICON.chevron}</button>`).join('');
    const more = d.total > d.pieces.length ? `<p class="small muted">Showing the newest ${d.pieces.length}. Search to narrow it down.</p>` : '';
    return `<div class="list">${rows}</div>${more}`;
  }

  let invTimer = null;
  let invSeq = 0;
  async function loadInventory() {
    const seq = ++invSeq;
    S.inv.error = '';
    try {
      const qs = new URLSearchParams({ q: S.inv.q, status: S.inv.status, place: S.inv.place });
      const d = await api('/team/api/reports/pieces?' + qs);
      if (seq === invSeq) S.inv.data = d;
    } catch (e) {
      if (seq === invSeq && e.status !== 403) S.inv.error = e.message;
    }
    if (seq === invSeq) paintInventory();
  }

  function invPlaces() {
    const places = (S.inv.data && S.inv.data.places) || S.inv.places || [];
    if (S.inv.data) S.inv.places = S.inv.data.places;
    return `<option value="">All places</option>${places.map((p) => `<option value="${esc(p.id)}"${String(p.id) === String(S.inv.place) ? ' selected' : ''}>${esc(p.name)}${p.active ? '' : ' (closed)'}</option>`).join('')}`;
  }

  function paintInventory() {
    const place = document.getElementById('inv-place');
    if (place && place.options.length === 1 && S.inv.data && S.inv.data.places.length) place.innerHTML = invPlaces();
    const results = document.getElementById('inv-results');
    if (results) results.innerHTML = invResults();
    const sub = document.getElementById('inv-sub');
    if (sub) sub.textContent = invSub();
  }

  SCREENS.inventory = () => {
    const inv = S.inv;
    const statuses = [['IN_STOCK', 'In stock'], ['SOLD', 'Sold'], ['MISSING', 'Missing'], ['RETURNED', 'Returned'], ['', 'All']];
    return `<section class="screen">
      ${switcher('master')}
      ${topBar('Inventory', { back: 'master', sub: `<span id="inv-sub">${esc(invSub())}</span>` })}
      <form class="scan" data-form="inv" role="search" autocomplete="off">
        <input id="inv-q" type="search" value="${esc(inv.q)}" placeholder="Code, name, size or supplier" aria-label="Search pieces" autocapitalize="off" spellcheck="false" enterkeyhint="search">
        ${cameraButton()}</form>
      <div class="picks" role="group" aria-label="Show">${statuses.map(([id, label]) => `<button class="pick" data-act="invStatus" data-id="${id}" aria-pressed="${inv.status === id}">${label}</button>`).join('')}</div>
      <label class="field"><span>Place</span><select id="inv-place">${invPlaces()}</select></label>
      <div id="inv-results" class="stack tight">${invResults()}</div>
    </section>`;
  };

  // ── Master: one piece, and its place on the website ───────────────────
  S.piece = S.piece || {};

  async function loadPiece(code) {
    const cur = S.piece[code] || (S.piece[code] = {});
    cur.error = '';
    try {
      cur.data = await api(`/team/api/pieces/${encodeURIComponent(code)}`);
    } catch (e) {
      if (e.status !== 403) cur.error = e.message;
    }
    if (route() === `piece-${code}` && !busyTyping()) render();
  }

  function pieceView(code) {
    const cur = S.piece[code] || {};
    const p = cur.data;
    const back = 'inventory';
    if (!p) {
      return `<section class="screen">${switcher('master')}${topBar(code, { back })}
        ${cur.error ? alertBox('bad', 'Could not load this piece', cur.error) : '<p class="muted small">Loading…</p>'}</section>`;
    }
    const w = p.website || {};
    const off = S.online ? '' : ' disabled';
    const busy = S.ui.webBusy ? ' disabled' : '';
    const dress = esc(p.dress_id);
    const pc = esc(p.code);
    const longDay = (d) => fmtDay(d, { day: 'numeric', month: 'short', year: 'numeric' });

    // Change this piece: what is typed stays (cur.draft) if the screen redraws.
    const dr = cur.draft || {};
    const val = (name, fallback) => esc(name in dr ? dr[name] : fallback);
    const sold = p.status === 'SOLD';
    const returned = p.status === 'RETURNED';
    const gone = sold || returned; // not on a rack: no place, status or tag to change
    const places = (p.places || []).slice();
    if (p.location_id && !places.some((x) => String(x.id) === String(p.location_id))) {
      places.unshift({ id: p.location_id, name: `${p.place || 'Where it was'} (closed)` });
    }
    const placeNow = val('location_id', p.location_id);
    const statusNow = 'status' in dr ? dr.status : p.status;
    const bill = p.supplier_bill;
    const saving = S.ui.pieceBusy;
    const went = p.supplier_return;
    const soldLine = sold ? `Sold${p.sold ? ` on ${longDay(p.sold)}` : ''}${p.sale && p.sale.bill_no ? ` · bill ${esc(p.sale.bill_no)}` : ''}`
      : returned ? `Went back to ${esc(went ? went.supplier : 'the supplier')}${went ? ` on ${longDay(went.at)} · return ${esc(went.return_no)}` : ''}` : '';
    const msg = cur.msg ? `<p class="small${cur.msg.bad ? ' error' : ''}" role="status">${esc(cur.msg.text)}</p>` : '';
    const edit = `<form class="card stack" data-form="piece" data-code="${pc}" novalidate aria-label="Change this piece">
      <h2 class="section-title">Change this piece</h2>
      <label class="field"><span>Name</span><input type="text" name="title" value="${val('title', p.title)}" maxlength="255" autocomplete="off">
        ${p.design_pieces > 1 ? `<span class="small muted">Changes the name of all ${count(p.design_pieces, 'piece')} of ${dress}.</span>` : ''}</label>
      <div class="grid-2">
        <label class="field"><span>Selling price (₹)</span><input type="number" name="price_inr" inputmode="numeric" min="1" step="1" value="${val('price_inr', p.price_paise / 100)}"></label>
        <label class="field"><span>Cost (₹)</span><input type="number" name="cost_inr" inputmode="numeric" min="0" step="1" value="${val('cost_inr', p.cost_paise / 100)}"></label>
        <label class="field"><span>Size</span><input type="text" name="size" value="${val('size', p.size || '')}" maxlength="20" autocomplete="off" autocapitalize="characters"></label>
        <label class="field"><span>Came in</span><input type="date" name="received_on" value="${val('received_on', p.received || '')}"></label>
      </div>
      <label class="field"><span>Supplier</span><input type="text" name="supplier" list="piece-suppliers" value="${val('supplier', p.supplier || '')}" autocomplete="off"${bill ? '' : ' disabled'}>
        <datalist id="piece-suppliers">${(p.suppliers || []).map((n) => `<option value="${esc(n)}"></option>`).join('')}</datalist>
        ${bill && bill.pieces > 1 ? `<span class="small muted">Changes the supplier for all ${count(bill.pieces, 'piece')} on bill ${esc(bill.bill_no || '')}.</span>` : ''}</label>
      ${gone ? `<div class="kv"><span class="small muted">Status</span><span>${soldLine}</span></div>` : `<div class="grid-2">
        <label class="field"><span>Where it is</span><select name="location_id">${places.map((x) => `<option value="${esc(x.id)}"${String(x.id) === String(placeNow) ? ' selected' : ''}>${esc(x.name)}</option>`).join('')}</select></label>
        <label class="field"><span>Status</span><select name="status">${[['IN_STOCK', 'In stock'], ['MISSING', 'Missing']].map(([v, label]) => `<option value="${v}"${statusNow === v ? ' selected' : ''}>${label}</option>`).join('')}</select></label>
      </div>`}
      ${msg}
      <button class="btn btn-primary btn-block" type="submit"${S.online && !saving ? '' : ' disabled'}>${saving ? 'Saving…' : 'Save changes'}</button>
      ${S.online ? '' : '<p class="small muted">Saving needs a connection.</p>'}
    </form>`;

    const photo = w.photo_url ? `<img src="${esc(w.photo_url)}" alt="Photo of ${dress}" style="width:100%;max-height:260px;object-fit:contain;border-radius:var(--radius-lg);background:var(--tray)">` : '';
    const stockNote = w.on && !w.in_stock ? ' None are in stock, so it shows as sold out.' : '';
    const note = cur.note ? `<p class="small">${esc(cur.note)}</p>` : '';
    // The camera, or a photo already on the phone (no capture: iPhone offers its Photos).
    const photoDis = S.online && !S.ui.webBusy ? '' : ' disabled';
    const photoInput = (camera) => `<input type="file" accept="image/*"${camera ? ' capture="environment"' : ''} data-file="web" data-dress="${dress}" data-code="${pc}" hidden${off}${busy}>`;
    const photoBtn = `<div class="grid-2 btns">
        <label class="btn${photoDis}">${ICON.camera}Take a photo${photoInput(true)}</label>
        <label class="btn${photoDis}">Choose a photo${photoInput(false)}</label></div>`;
    const toggle = w.on
      ? `<button class="btn btn-block" data-act="webSet" data-dress="${dress}" data-code="${pc}" data-on="0"${off}${busy}>Take off the website</button>`
      : `<button class="btn btn-primary btn-block" data-act="webSet" data-dress="${dress}" data-code="${pc}" data-on="1"${off}${busy}${w.has_photo ? '' : ' disabled'}>Put on the website</button>`;
    const website = `<section class="card stack tight" aria-label="Website">
        <h2 class="section-title">Website · ${dress}</h2>
        <p>${esc(w.label || '')}${stockNote}</p>
        ${note}
        ${photo}
        ${w.has_photo ? '' : '<p class="small muted">Add a photo first.</p>'}
        ${S.online ? '' : '<p class="small muted">Needs a connection.</p>'}
        ${photoBtn}${toggle}
        ${w.on && w.page_url ? `<a class="btn btn-block" href="${esc(w.page_url)}" target="_blank" rel="noopener">See it on the website</a>` : ''}
      </section>`;

    const tag = !gone && p.tag_printed
      ? `<button class="btn btn-block" data-act="pieceReprint" data-code="${pc}"${S.online && !saving ? '' : ' disabled'}>${ICON.printer}Print a new tag</button>` : '';
    const when = (at) => new Date(at).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
    const hist = (p.history || []).length
      ? `<details class="card" data-keep="pieceHist"${S.ui.pieceHist ? ' open' : ''}><summary class="section-title">What was changed · ${p.history.length}</summary>
          <div class="list">${p.history.map((h) => `<div class="item"><span class="what"><span class="small muted">${esc(when(h.at))}</span>${(h.changes || []).map((c) => `<span>${esc(c)}</span>`).join('')}</span></div>`).join('')}</div></details>` : '';
    const remove = !p.can_remove ? (p.why_not_remove && !sold ? `<p class="small muted">${esc(p.why_not_remove)}</p>` : '') : cur.ask
      ? `<div class="confirm" role="alertdialog" aria-label="Remove this piece"><strong>Remove ${pc}?</strong>
          <p class="small">Only for a piece added by mistake. It can't be undone.</p>
          <div class="row"><button class="btn btn-danger btn-small" data-act="pieceRemove" data-code="${pc}"${off}>Remove this piece</button><button class="btn btn-small" data-act="pieceKeep" data-code="${pc}">Keep it</button></div></div>`
      : `<button class="btn btn-quiet btn-block" data-act="pieceAsk" data-code="${pc}">Remove this piece</button>`;

    return `<section class="screen">${switcher('master')}
      ${topBar(p.code, { back, sub: esc(`${p.title}${p.size ? ` · ${sizeText(p.size)}` : ''} · ${p.status_label || STATUS_NAME[p.status] || ''}`) })}
      ${edit}
      ${website}
      ${tag}
      ${hist}
      ${remove}
    </section>`;
  }

  function pieceChanges(form, p) {
    const el = form.elements;
    const out = {};
    const text = (n) => el[n].value.trim().replace(/\s+/g, ' ');
    if (text('title') !== p.title) out.title = text('title');
    if (text('size').toUpperCase() !== (p.size || '').toUpperCase()) out.size = text('size');
    const same = (n, paise) => el[n].value.trim() !== '' && Number(el[n].value) === paise / 100;
    if (!same('price_inr', p.price_paise)) out.price_inr = el.price_inr.value.trim();
    if (!same('cost_inr', p.cost_paise)) out.cost_inr = el.cost_inr.value.trim();
    if (!el.supplier.disabled && text('supplier') !== (p.supplier || '')) out.supplier = text('supplier');
    if (el.received_on.value && el.received_on.value !== (p.received || '')) out.received_on = el.received_on.value;
    if (el.location_id && String(el.location_id.value) !== String(p.location_id)) out.location_id = el.location_id.value;
    if (el.status && el.status.value !== p.status) out.status = el.status.value;
    return out;
  }

  // Sends a change for one piece; the server answers with the piece as it now is.
  async function postPiece(code, body, done) {
    const cur = S.piece[code];
    if (!cur || !cur.data) return false;
    if (!S.online) { toast('This needs a connection.', true); return false; }
    S.ui.pieceBusy = true;
    cur.msg = null;
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    render();
    let ok = false;
    try {
      const r = await api(`/team/api/pieces/${encodeURIComponent(code)}`, { method: 'POST', json: body });
      cur.data = r;
      cur.draft = null;
      cur.msg = { text: r.note || done };
      ok = !r.note;
      syncNow({ home: false }); // the phone's own list gets the new price, size and place
    } catch (e) {
      cur.msg = { text: e.message, bad: true };
    }
    S.ui.pieceBusy = false;
    render();
    return ok;
  }

  function savePiece(form) {
    const code = form.dataset.code;
    const cur = S.piece[code];
    if (!cur || !cur.data || S.ui.pieceBusy) return;
    const changes = pieceChanges(form, cur.data);
    if (!Object.keys(changes).length) { cur.msg = { text: 'Nothing was changed.' }; render(); return; }
    postPiece(code, changes, 'Saved.');
  }

  async function reprintPiece(code) {
    const ok = await postPiece(code, { reprint_tag: true }, 'A new tag is waiting in Purchase, under Print tags.');
    if (!ok || !S.pieces[code]) return;
    if (!S.tags || S.tags.stage === 'done') S.tags = { codes: [], stage: 'list' };
    if (!S.tags.codes.includes(code)) S.tags.codes.push(code);
    S.tags.stage = 'list';
    save('tags');
  }

  async function removePieceHere(code) {
    if (!S.online) { toast('This needs a connection.', true); return; }
    const cur = S.piece[code] || {};
    try {
      await api(`/team/api/pieces/${encodeURIComponent(code)}/remove`, { method: 'POST', json: {} });
      delete S.pieces[code];
      save('pieces');
      delete S.piece[code];
      S.inv.data = null;
      toast(`${code} is removed.`);
      go('inventory');
      syncNow({ home: false });
    } catch (e) {
      cur.ask = false;
      cur.msg = { text: e.message, bad: true };
      render();
    }
  }

  async function webPhoto(dressId, code, file) {
    if (navigator.onLine === false) { toast('Adding a photo needs a connection.', true); return; }
    S.ui.webBusy = true; render();
    toast('Saving the photo…');
    try {
      const photo = await shrinkPhoto(file, 1600, 0.86);
      const form = new FormData();
      form.append('photo', photo, 'photo.jpg');
      const r = await api(`/team/api/products/${encodeURIComponent(dressId)}/photo`, { method: 'POST', form });
      toast(r.status === 'PUBLISHED' ? `${dressId} is on the website now.` : 'Photo saved.');
      S.piece[code] = S.piece[code] || {};
      S.piece[code].note = '';
    } catch (e) {
      toast(e.message, true);
    }
    S.ui.webBusy = false;
    await loadPiece(code);
    render();
  }

  async function webSet(dressId, code, on) {
    if (!S.online) { toast('This needs a connection.', true); return; }
    S.ui.webBusy = true; render();
    try {
      const r = await api(`/team/api/products/${encodeURIComponent(dressId)}/website`, { method: 'POST', json: { on } });
      const cur = S.piece[code] || (S.piece[code] = {});
      if (cur.data && r.website) cur.data.website = r.website;
      cur.note = r.note || (on ? (r.website && r.website.status === 'SOLD_OUT' ? 'On the website, marked sold out because none are in stock.' : 'It is on the website now.') : 'It is off the website.');
      toast(cur.note);
    } catch (e) {
      toast(e.message, true);
    }
    S.ui.webBusy = false;
    render();
  }

  // ── Master: business stats, and the bills inside it ───────────────────
  let statsSeq = 0;
  async function loadStats(quiet) {
    const st = S.stats;
    const seq = ++statsSeq;
    st.error = '';
    try {
      const d = await api('/team/api/reports/month' + (st.month ? '?month=' + encodeURIComponent(st.month) : ''), { background: !!quiet });
      if (seq !== statsSeq) return;
      st.data = d;
      st.month = d.month;
    } catch (e) {
      if (seq === statsSeq && e.status !== 403) st.error = e.message;
    }
    if (seq === statsSeq && route() === 'stats' && !busyTyping()) render();
  }

  let billsTimer = null;
  let billsSeq = 0;
  async function loadBills() {
    const st = S.stats;
    const seq = ++billsSeq;
    st.billsError = '';
    try {
      const q = st.q.trim();
      const d = await api('/team/api/sales' + (q ? '?q=' + encodeURIComponent(q) : ''));
      if (seq === billsSeq) st.bills = d;
    } catch (e) {
      if (seq === billsSeq && e.status !== 403) st.billsError = e.message;
    }
    if (seq === billsSeq) paintBills();
  }

  function paintBills() {
    const out = document.getElementById('bills-out');
    if (out) out.innerHTML = billsList();
  }

  function billsList() {
    const st = S.stats;
    if (st.billsError) return alertBox('bad', 'Could not load the bills', st.billsError);
    const d = st.bills;
    if (!d) return '<p class="muted small">Loading…</p>';
    if (!d.sales.length) return `<p class="muted">${st.q.trim() ? 'No bill matches.' : 'No sales yet.'}</p>`;
    const rows = d.sales.map((s) => `<button type="button" class="item item-btn" data-act="go" data-to="bill-${esc(s.id)}"><span class="what">
        <span><span class="code">${esc(s.bill_no)}</span> ${s.customer_name ? esc(s.customer_name) : '<span class="muted">No name</span>'}</span>
        <span class="small muted">${esc([s.cancelled ? 'Cancelled' : '', fmtDay(s.at, { day: 'numeric', month: 'short' }), count(s.pieces, 'piece'), s.payment_label, s.place, s.exchange_of ? `Exchange for ${s.exchange_of}` : ''].filter(Boolean).join(' · '))}</span></span>
      <span class="num-col"><span class="price${s.cancelled ? ' muted' : ''}">${inr(s.total_paise)}</span></span>${ICON.chevron}</button>`).join('');
    const more = d.sales.length >= d.limit ? `<p class="small muted">The latest ${d.limit}. Search to find an older bill.</p>` : '';
    return `<div class="list">${rows}</div>${more}`;
  }

  SCREENS.stats = () => {
    const st = S.stats;
    const r = st.data;
    if (!r) {
      return `<section class="screen">${topBar('Business stats', { back: 'master' })}
        ${st.error ? alertBox('bad', 'Could not load the figures', st.error) : '<p class="muted small">Loading…</p>'}</section>`;
    }
    const short = r.label.split(' ')[0];
    const missing = Object.entries(r.costs).filter(([, v]) => v === null).map(([k]) => (k === 'staff' ? 'staff' : 'rent'));
    const end = r.stock_end;
    const row = (label, value, strong) => `<div class="spread"><span>${strong ? `<strong>${label}</strong>` : label}</span><span class="price">${strong ? `<strong>${value}</strong>` : value}</span></div>`;
    const cost = (v) => (v === null ? '<span class="muted">not added</span>' : inr(-v));
    const typed = st.costDraft || {};
    const costIn = (name, v) => esc(name in typed ? typed[name] : (v === null ? '' : rupees(v)));

    const months = `<label class="field"><span>Month</span><select id="stats-month">${r.months.map((m) => `<option value="${esc(m.key)}"${m.key === r.month ? ' selected' : ''}>${esc(m.label)}</option>`).join('')}</select></label>`;
    const glance = `<section class="ink-card" aria-label="${esc(r.label)} at a glance">
        <div><span class="eyebrow">Profit${r.costs_complete ? '' : ' so far'}</span><span class="big">${inr(r.profit_paise)}</span>
          <span class="small">${r.costs_complete ? 'after all costs' : `before ${missing.join(' and ')} costs`}</span></div>
        <div><span class="eyebrow">Sales</span><span class="big">${inr(r.sales_paise)}</span>
          <span class="small">${count(r.pieces_sold, 'piece')} on ${count(r.bills, 'bill')}${r.exchanges ? ` · ${count(r.exchanges, 'exchange')}` : ''}</span></div>
      </section>`;
    const costsForm = st.editCosts ? `<form class="stack" data-form="costs" novalidate>
        <div class="grid-2">
          <label class="field"><span>Staff and tailoring (₹)</span><input type="number" name="staff_inr" min="0" step="1" inputmode="numeric" value="${costIn('staff_inr', r.costs.staff)}"></label>
          <label class="field"><span>Rent, electricity, other (₹)</span><input type="number" name="rent_inr" min="0" step="1" inputmode="numeric" value="${costIn('rent_inr', r.costs.rent)}"></label>
        </div>
        ${st.costsError ? `<p class="error small" role="alert">${esc(st.costsError)}</p>` : ''}
        <button class="btn btn-primary btn-block" type="submit"${S.online ? '' : ' disabled'}>Save costs</button>
        <button class="btn btn-quiet" type="button" data-act="statsCosts" data-on="0">Cancel</button></form>`
      : `<button class="btn btn-block" data-act="statsCosts" data-on="1">${r.costs_complete ? 'Change' : 'Add'} ${esc(short)}'s costs</button>`;
    const profit = `<section class="card stack" aria-labelledby="st-pl"><h2 class="section-title" id="st-pl">How the profit adds up</h2>
        <div class="stack tight">
          ${row('Sales', inr(r.sales_paise))}
          ${row(`Cost of the ${count(r.pieces_sold, 'piece')}`, inr(-r.cost_paise))}
          ${row('Left after the pieces', inr(r.sales_paise - r.cost_paise), true)}
          ${row('Exhibition stall fees', inr(-r.stall_fees_paise))}
          ${row('Staff and tailoring', cost(r.costs.staff))}
          ${row('Rent, electricity, other', cost(r.costs.rent))}
          ${row('Profit', inr(r.profit_paise), true)}
        </div>
        ${costsForm}
        <div class="grid-2 btns"><a class="btn btn-small" href="/master/reports/sales-${esc(r.month)}.csv" download>Sales (CSV)</a>
          <a class="btn btn-small" href="/master/reports/purchases-${esc(r.month)}.csv" download>Purchase bills (CSV)</a></div>
        <p class="small muted">The two files are for the accountant.</p>
      </section>`;
    const stock = `<section class="card stack tight" aria-labelledby="st-stock"><h2 class="section-title" id="st-stock">Stock</h2>
        ${row(`At cost, ${r.is_current ? 'now' : esc(fmtBillDate(r.last_day))}`, inr(end.cost_paise))}
        ${row('Pieces', end.pieces.toLocaleString('en-IN'))}
        ${row('Unsold 90+ days', `${count(end.old_pieces, 'piece')} · ${inr(end.old_cost_paise)}`)}
        ${r.returned && r.returned.pieces ? row(`Sent back to suppliers in ${esc(short)}`, `${count(r.returned.pieces, 'piece')} · ${inr(r.returned.cost_paise)}`) : ''}
      </section>`;
    const oldest = r.oldest.length ? `<section class="stack tight" aria-labelledby="st-old"><h2 class="section-title" id="st-old">Oldest unsold pieces</h2>
        <div class="list">${r.oldest.map((p) => `<button type="button" class="item item-btn" data-act="go" data-to="piece-${esc(p.code)}"><span class="what">
            <span><span class="code">${esc(p.code)}</span> ${esc(p.title)}</span>
            <span class="small muted">${esc([p.size ? sizeText(p.size) : '', p.supplier, `cost ${inr(p.cost_paise)}`].filter(Boolean).join(' · '))}</span></span>
          <span class="num-col"><span class="price">${count(p.days, 'day')}</span></span>${ICON.chevron}</button>`).join('')}</div>
        <p class="small muted">Take these to the next exhibition or mark them down.</p></section>` : '';
    const sup = r.suppliers.length ? `<section class="stack tight" aria-labelledby="st-sup"><h2 class="section-title" id="st-sup">Suppliers: what sells</h2>
        <div class="list">${r.suppliers.map((s) => `<div class="item"><span class="what"><strong>${esc(s.name)}</strong>
            <span class="small muted">${esc(`${s.sold} of ${s.bought} sold`)}</span></span>
          <span class="num-col"><span class="price">${s.sold_pct}%</span><span class="small muted">${s.margin_pct === null ? 'no sales yet' : `margin ${Math.round(s.margin_pct)}%`}</span></span></div>`).join('')}</div></section>` : '';
    const where = r.where.length ? `<section class="stack tight" aria-labelledby="st-where"><h2 class="section-title" id="st-where">Where ${esc(short)}'s sales came from</h2>
        <div class="list">${r.where.map((w) => {
          const fee = w.fee_paise ? `stall fee ${inr(w.fee_paise)} · ₹${(w.sales_paise / w.fee_paise).toFixed(2)} of sales per ₹1` : (w.fee_month ? `stall fee counted in ${w.fee_month}` : '');
          return `<div class="item"><span class="what"><strong>${esc(w.name)}</strong><span class="small muted">${esc([count(w.pieces, 'piece'), fee].filter(Boolean).join(' · '))}</span></span>
            <span class="num-col"><span class="price">${inr(w.sales_paise)}</span></span></div>`;
        }).join('')}</div></section>` : '';
    const bills = `<section class="stack tight" aria-labelledby="st-bills"><h2 class="section-title" id="st-bills">Bills</h2>
        <form class="scan" data-form="bills" role="search" autocomplete="off">
          <input id="bills-q" type="search" value="${esc(st.q)}" placeholder="Bill number, tag code, name or phone" aria-label="Find a bill" autocapitalize="off" spellcheck="false" enterkeyhint="search">
          ${cameraButton()}</form>
        <div id="bills-out" class="stack tight">${billsList()}</div>
        <p class="small muted">Open a bill to fix it or cancel it.</p></section>`;
    return `<section class="screen">
      ${topBar('Business stats', { back: 'master', sub: esc(r.is_current ? `${r.label}, so far` : `${fmtBillDate(r.first_day)} to ${fmtBillDate(r.last_day)}`) })}
      ${months}
      ${glance}${profit}${stock}${oldest}${sup}${where}${bills}
    </section>`;
  };

  async function saveCostsHere(form) {
    const st = S.stats;
    if (!st.data) return;
    if (!S.online) { toast('Saving needs a connection.', true); return; }
    st.costDraft = { staff_inr: form.staff_inr.value.trim(), rent_inr: form.rent_inr.value.trim() };
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    statsSeq++; // a refresh on its way must not draw the old costs over the saved ones
    try {
      st.data = await api('/team/api/reports/costs', { method: 'POST', json: { month: st.data.month, ...st.costDraft } });
      statsSeq++;
      st.editCosts = false;
      st.costsError = '';
      st.costDraft = null;
      toast('Costs saved.');
    } catch (e) {
      st.costsError = e.message;
    }
    render();
  }

  // ── Master: one bill, to fix or cancel ────────────────────────────────
  async function loadBill(id) {
    const cur = S.saleFix[id] || (S.saleFix[id] = { adds: 1 });
    cur.error = '';
    try {
      cur.data = await api(`/team/api/sales/${encodeURIComponent(id)}`);
    } catch (e) {
      if (e.status !== 403) cur.error = e.message;
    }
    if (route() === `bill-${id}` && !busyTyping()) render();
  }

  function billView(id) {
    const cur = S.saleFix[id] || {};
    const s = cur.data;
    const back = 'stats';
    if (!s) {
      return `<section class="screen">${topBar('Bill', { back })}
        ${cur.error ? alertBox('bad', 'Could not load this bill', cur.error) : '<p class="muted small">Loading…</p>'}</section>`;
    }
    const dr = cur.draft || {};
    const v = (k, fallback) => (k in dr ? dr[k] : fallback);
    const cancelled = !!s.cancelled;
    const exchange = !!s.exchange_of;
    const editable = !cancelled && !exchange;
    const saving = S.ui.billBusy;
    const sid = esc(s.id);

    const lines = s.items.map((i) => {
      const label = `<span><span class="code">${esc(i.code)}</span> ${esc(i.title)}${i.size ? ` · ${esc(sizeText(i.size))}` : ''}${i.returned ? ' <span class="small muted">brought back</span>' : ''}</span>`;
      if (i.price_paise < 0 || i.locked || !editable) {
        const why = i.exchanged ? `Exchanged later on bill ${i.exchanged.bill_no}, so it can't change.` : '';
        return `<div class="item"><span class="what">${label}${why ? `<span class="small muted">${esc(why)}</span>` : ''}</span>
          <span class="num-col"><span class="price">${inr(i.price_paise)}</span></span></div>`;
      }
      const pk = 'price:' + i.code;
      const rk = 'remove:' + i.code;
      return `<div class="bill-line" data-code="${esc(i.code)}"><span class="what">${label}</span>
        <div class="grid-2">
          <label class="field"><span>Price (₹)</span><input type="number" name="price" min="0" step="1" inputmode="numeric" data-k="${esc(pk)}" data-was="${rupees(i.price_paise)}" value="${esc(v(pk, rupees(i.price_paise)))}" aria-label="Price of ${esc(i.code)}, rupees"></label>
          <label class="check"><input type="checkbox" name="remove" value="${esc(i.code)}" data-k="${esc(rk)}"${v(rk, false) ? ' checked' : ''}>Take off this bill</label>
        </div></div>`;
    }).join('');

    const payNow = v('payment', s.payment);
    const payOpts = (s.payments || []).map((p) => `<option value="${esc(p.id)}"${p.id === payNow ? ' selected' : ''}>${esc(p.name)}</option>`).join('')
      + ((s.payments || []).some((p) => p.id === s.payment) ? '' : `<option value="${esc(s.payment)}"${payNow === s.payment ? ' selected' : ''}>${esc(s.payment_label)}</option>`);
    const placeNow = String(v('location_id', s.location_id));
    const placeOpts = (s.places || []).map((p) => `<option value="${esc(p.id)}"${String(p.id) === placeNow ? ' selected' : ''}>${esc(p.name)}</option>`).join('');
    const adds = Array.from({ length: cur.adds || 1 }, (_, n) => `<input type="text" name="add" data-k="add:${n}" value="${esc(v('add:' + n, ''))}" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="Tag code" aria-label="Piece to add, tag code ${n + 1}">`).join('');
    const msg = cur.msg ? `<p class="small${cur.msg.bad ? ' error' : ''}" role="status">${esc(cur.msg.text)}</p>` : '';

    const form = cancelled
      ? `<section class="stack tight" aria-label="The pieces"><h2 class="section-title">The pieces</h2><div class="list">${lines}</div></section>`
      : `<form class="card stack" data-form="saleFix" data-id="${sid}" novalidate aria-label="Fix this bill">
        <h2 class="section-title">The customer</h2>
        <label class="field"><span>Name</span><input type="text" name="customer_name" data-k="customer_name" value="${esc(v('customer_name', s.customer_name || ''))}" autocomplete="off"></label>
        <label class="field"><span>Phone number</span><input type="tel" name="customer_phone" data-k="customer_phone" value="${esc(v('customer_phone', s.phone_label || s.customer_phone || ''))}" autocomplete="off"></label>
        ${editable ? `<div class="grid-2">
          <label class="field"><span>How they paid</span><select name="payment" data-k="payment">${payOpts}</select></label>
          <label class="field"><span>Where it was sold</span><select name="location_id" data-k="location_id">${placeOpts}</select></label></div>` : ''}
        <h2 class="section-title">The pieces</h2>
        <div class="list">${lines}</div>
        ${editable ? `<p class="small muted">A piece you take off goes back into stock. To undo the whole sale, cancel the bill instead.</p>
          <div class="stack tight"><span class="field-label">Add a piece</span>${adds}
            <button class="btn btn-quiet btn-small" type="button" data-act="billMoreAdd" data-id="${sid}">Add another piece</button></div>` : ''}
        ${msg}
        <button class="btn btn-primary btn-block" type="submit"${S.online && !saving ? '' : ' disabled'}>${saving ? 'Saving…' : 'Save changes'}</button>
        ${S.online ? '' : '<p class="small muted">Saving needs a connection.</p>'}
      </form>`;

    const send = cur.saved && s.customer_phone && !cancelled
      ? `<section class="card stack tight" aria-label="Send the corrected bill"><h2 class="section-title">Send the corrected bill</h2>${sendButtons(s, 'the corrected bill')}</section>` : '';
    const cancel = cancelled ? '' : s.can_cancel ? (cur.ask
      ? `<div class="confirm" role="alertdialog" aria-label="Cancel this bill"><strong>Cancel bill ${esc(s.bill_no)}?</strong>
          <p class="small">It keeps its number and is marked cancelled. Its pieces go back into stock, and it drops out of your sales.</p>
          <div class="row"><button class="btn btn-danger btn-small" data-act="billCancel" data-id="${sid}"${S.online ? '' : ' disabled'}>Cancel this bill</button><button class="btn btn-small" data-act="billKeep" data-id="${sid}">Keep the bill</button></div></div>`
      : `<button class="btn btn-quiet btn-block" data-act="billAsk" data-id="${sid}">Cancel this bill</button>`)
      : (s.why_not_cancel ? `<p class="small muted">${esc(s.why_not_cancel)}</p>` : '');
    const when = (at) => new Date(at).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
    const hist = (s.history || []).length
      ? `<details class="card" data-keep="billHist"${S.ui.billHist ? ' open' : ''}><summary class="section-title">What was changed · ${s.history.length}</summary>
          <div class="list">${s.history.map((h) => `<div class="item"><span class="what"><span class="small muted">${esc(when(h.at))}</span>${(h.changes || []).map((c) => `<span>${esc(c)}</span>`).join('')}</span></div>`).join('')}</div></details>` : '';

    return `<section class="screen">
      ${topBar(s.bill_no, { back, sub: esc([fmtDay(s.at, { day: 'numeric', month: 'short', year: 'numeric' }), inr(s.total_paise), s.place, cancelled ? 'Cancelled' : ''].filter(Boolean).join(' · ')) })}
      ${cancelled ? alertBox('', 'This bill is cancelled', 'Its pieces are back in stock and it no longer counts in your sales. A cancelled bill cannot be changed.') : ''}
      ${exchange && !cancelled ? alertBox('', `Exchange for ${s.exchange_of}`, 'On an exchange bill only the name and phone number can be changed.') : ''}
      ${s.exchanges && s.exchanges.length ? `<div class="list">${s.exchanges.map((x) => listRow({ act: 'go', to: `bill-${x.id}`, title: `Exchanged later on ${x.bill_no}` })).join('')}</div>` : ''}
      ${form}
      ${send}
      ${s.bill_url ? `<a class="btn btn-block" href="${esc(s.bill_url)}" target="_blank" rel="noopener">See the customer's bill</a>` : ''}
      ${cancel}
      ${hist}
    </section>`;
  }

  function billChanges(form, s) {
    const el = form.elements;
    const out = {};
    const val = (n) => el[n].value.trim();
    if (val('customer_name') !== (s.customer_name || '')) out.customer_name = val('customer_name');
    if (val('customer_phone') !== (s.phone_label || s.customer_phone || '')) out.customer_phone = val('customer_phone');
    if (el.payment && el.payment.value !== s.payment) out.payment = el.payment.value;
    if (el.location_id && String(el.location_id.value) !== String(s.location_id || '')) out.location_id = el.location_id.value;
    const remove = Array.from(form.querySelectorAll('input[name="remove"]:checked')).map((c) => c.value);
    const prices = {};
    form.querySelectorAll('input[name="price"]').forEach((inp) => {
      const code = inp.closest('[data-code]').dataset.code;
      if (inp.value.trim() !== inp.dataset.was && !remove.includes(code)) prices[code] = inp.value.trim();
    });
    if (Object.keys(prices).length) out.prices = prices;
    if (remove.length) out.remove = remove;
    const add = Array.from(form.querySelectorAll('input[name="add"]')).map((i) => i.value.trim().toUpperCase()).filter(Boolean);
    if (add.length) out.add = add;
    return out;
  }

  async function saveBill(form) {
    const id = form.dataset.id;
    const cur = S.saleFix[id];
    if (!cur || !cur.data || S.ui.billBusy) return;
    const changes = billChanges(form, cur.data);
    if (!Object.keys(changes).length) { cur.msg = { text: 'Nothing was changed.' }; render(); return; }
    if (!S.online) { toast('Saving needs a connection.', true); return; }
    S.ui.billBusy = true;
    cur.msg = null;
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    render();
    try {
      const r = await api(`/team/api/sales/${encodeURIComponent(id)}/fix`, { method: 'POST', json: changes });
      cur.data = r;
      cur.draft = null;
      cur.adds = 1;
      cur.ask = false;
      cur.saved = !r.note;
      cur.msg = { text: r.note || 'Saved.' };
      S.stats.bills = null; // the list shows the new total next time
      syncNow({ home: false }); // pieces taken off or added change the phone's stock list
    } catch (e) {
      cur.msg = { text: e.message, bad: true };
    }
    S.ui.billBusy = false;
    render();
  }

  async function cancelBill(id) {
    const cur = S.saleFix[id];
    if (!cur || !cur.data) return;
    if (!S.online) { toast('This needs a connection.', true); return; }
    try {
      cur.data = await api(`/team/api/sales/${encodeURIComponent(id)}/cancel`, { method: 'POST', json: {} });
      cur.draft = null;
      cur.saved = false;
      cur.msg = null;
      S.stats.bills = null;
      toast(`Bill ${cur.data.bill_no} is cancelled. Its pieces are back in stock.`);
      syncNow({ home: false });
    } catch (e) {
      cur.msg = { text: e.message, bad: true };
    }
    cur.ask = false;
    render();
    window.scrollTo(0, 0);
  }

  // ── Master: suppliers and customers ───────────────────────────────────
  async function loadSuppliers() {
    try {
      const d = await api('/team/api/reports/suppliers');
      S.sup = { data: d.suppliers, codes: d.codes || [], error: '' };
    } catch (e) {
      if (e.status !== 403) S.sup.error = e.message;
    }
    if (route() === 'suppliers' && !busyTyping()) render();
  }

  // The code on each supplier's tags (M, MF…), which the owner can change.
  function supplierCodes(codes) {
    if (!codes || !codes.length) return '';
    return `<section class="stack" aria-labelledby="sup-codes">
        <h2 class="mid" id="sup-codes">Codes on the tags</h2>
        <p class="small muted">Each tag shows its supplier's code in the top corner. Change one here: tags printed from now on carry the new code.</p>
        <div class="list">${codes.map((c) => `<form class="item code-row" data-form="supCode" data-id="${c.id}">
          <label class="what" for="sup-code-${c.id}"><strong>${esc(c.name)}</strong></label>
          <input id="sup-code-${c.id}" class="code-input" type="text" name="code" value="${esc(c.code)}" maxlength="4" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="—">
          <button class="btn btn-small" type="submit">Save</button></form>`).join('')}</div>
      </section>`;
  }

  async function saveSupplierCode(form) {
    const input = form.querySelector('input[name="code"]');
    const button = form.querySelector('button[type="submit"]');
    if (!S.online) { toast('This needs a connection.', true); return; }
    button.disabled = true;
    try {
      const d = await api(`/team/api/suppliers/${form.dataset.id}/code`, { method: 'POST', json: { code: input.value } });
      S.sup.codes = d.suppliers;
      (S.sup.data || []).forEach((row) => { if (row.name === d.supplier.name) row.code = d.supplier.code; });
      if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
      toast(`${d.supplier.name}: tags now say ${d.supplier.code}.`);
      syncNow({ home: false }); // this phone's pieces get the new code
    } catch (e) {
      toast(e.message, true);
    }
    button.disabled = false;
    if (route() === 'suppliers' && !busyTyping()) render();
  }

  SCREENS.suppliers = () => {
    const { data, error } = S.sup;
    let body;
    if (!data) body = error ? alertBox('bad', 'Could not load the suppliers', error) : '<p class="muted small">Loading…</p>';
    else if (!data.length) body = '<p class="muted">No supplier bills yet. They appear here once stock comes in from a bill in Purchase.</p>';
    else {
      body = `<div class="list">${data.map((s) => `<button type="button" class="item item-btn" data-act="invSearch" data-q="${esc(s.name)}"><span class="what"><strong>${esc(s.name)}${s.code ? ` · ${esc(s.code)}` : ''}</strong>
          <span class="small muted">${esc(`${count(s.bills, 'bill')} · paid ${inr(s.bought_cost_paise)}${s.returned ? ` · sent back ${inr(s.returned_cost_paise)}` : ''}`)}</span>
          <span class="small">${esc(`${s.sold} of ${s.bought} sold (${s.sold_pct}%) · ${s.in_stock} in stock${s.missing ? ` · ${s.missing} missing` : ''}${s.returned ? ` · ${s.returned} returned` : ''}`)}</span></span>
        <span class="num-col"><span class="price">${inr(s.sales_paise)}</span><span class="small muted">${s.margin_pct === null ? 'no sales yet' : `margin ${Math.round(s.margin_pct)}%`}</span></span>${ICON.chevron}</button>`).join('')}</div>
        <p class="small muted">The amount is what their pieces sold for. Margin is that, less what the pieces cost. Sent back is what the pieces returned to them cost. Open a supplier to see their pieces.</p>`;
    }
    return `<section class="screen">${topBar('Suppliers', { back: 'master', sub: data ? esc(count(data.length, 'supplier')) : '' })}${body}${data ? supplierCodes(S.sup.codes) : ''}</section>`;
  };

  async function loadCustomers() {
    try {
      const d = await api('/team/api/reports/customers');
      S.cust = { data: d, error: '' };
    } catch (e) {
      if (e.status !== 403) S.cust.error = e.message;
    }
    if (route() === 'customers' && !busyTyping()) render();
  }

  SCREENS.customers = () => {
    const { data, error } = S.cust;
    let body;
    let sub = '';
    if (!data) body = error ? alertBox('bad', 'Could not load the customers', error) : '<p class="muted small">Loading…</p>';
    else if (!data.customers.length) body = '<p class="muted">No customers yet. Each sale with a WhatsApp number adds one here.</p>';
    else {
      sub = `${count(data.total, 'customer')} with a WhatsApp number${data.no_number.bills ? ` · ${count(data.no_number.bills, 'bill')} without one` : ''}`;
      body = `<div class="list">${data.customers.map((c) => `<div class="item"><span class="what"><strong>${c.name ? esc(c.name) : 'No name'}</strong>
          <span class="small muted">${esc(`${c.phone} · ${count(c.bills, 'bill')} · ${count(c.pieces, 'piece')} · last ${fmtBillDate(c.last)}`)}</span>
          <span class="row tight"><button type="button" class="btn btn-small" data-act="custBills" data-q="${esc(c.phone)}">Their bills</button>
            <a class="btn btn-small" href="https://wa.me/${esc(c.wa)}" target="_blank" rel="noopener">WhatsApp</a></span></span>
        <span class="num-col"><span class="price">${inr(c.spent_paise)}</span><span class="small muted">spent</span></span></div>`).join('')}</div>
        ${data.total > data.limit ? `<p class="small muted">The ${data.limit} who spent the most.</p>` : ''}`;
    }
    return `<section class="screen">${topBar('Customers', { back: 'master', sub: esc(sub) })}${body}</section>`;
  };

  // ── Master: the website's visitors ────────────────────────────────────
  // www.rangoli-boutique.com over the last 7, 30 or 90 India days. Counted on
  // the server without cookies; shop phones signed in to Team are left out.
  const SITE_DAYS = [7, 30, 90];
  const SITE_FOOT = "Counted without cookies. Shop phones signed in to Team aren't counted.";
  const num = (n) => (n || 0).toLocaleString('en-IN');
  const isoDay = (iso, opts = { day: 'numeric', month: 'short' }) => (iso ? fmtDay(iso + 'T12:00:00+05:30', opts) : '');
  const weekDay = (iso) => isoDay(iso, { weekday: 'short', day: 'numeric', month: 'short' });
  const photoSrc = (u) => (/^(\/(?!\/)|https:\/\/)/.test(u || '') ? u : '');

  // "+30 on the 30 days before", "−4 on …", "Same as …"
  function versus(now, before, days) {
    if (before == null) return '';
    const diff = (now || 0) - before;
    const span = `the ${days} days before`;
    if (!diff) return `Same as ${span}`;
    return `${diff > 0 ? '+' : '−'}${num(Math.abs(diff))} on ${span}`;
  }
  const perVisitor = (n, visitors) => (visitors ? `${(n / visitors).toFixed(1).replace(/\.0$/, '')} per visitor` : '');

  let siteSeq = 0;
  async function loadSite(quiet) {
    const st = S.site;
    const days = st.days;
    const seq = ++siteSeq;
    try {
      st.data[days] = await api('/team/api/reports/website?days=' + days, { background: !!quiet });
      if (seq === siteSeq) st.error = '';
    } catch (e) {
      if (seq === siteSeq && e.status !== 403) st.error = e.message;
    }
    if (seq === siteSeq && route() === 'website' && !busyTyping()) render();
  }

  // Visitors per day as thin bars, oldest on the left; a mark under each day
  // with WhatsApp taps. The day-by-day list below is the same in words.
  function siteChart(r) {
    const rows = r.by_day || [];
    const top = rows.reduce((m, d) => Math.max(m, d.visitors || 0), 0);
    const dense = rows.length > 45 ? ' dense' : rows.length <= 14 ? ' sparse' : '';
    const busiest = rows.reduce((b, d) => ((d.visitors || 0) > (b ? b.visitors : 0) ? d : b), null);
    const tapDays = rows.filter((d) => d.whatsapp > 0).length;
    const dayLine = (d) => `${weekDay(d.day)}: ${count(d.visitors, 'visitor')}${d.whatsapp ? `, ${count(d.whatsapp, 'WhatsApp tap')}` : ''}`;
    const summary = [
      busiest ? `Busiest day ${weekDay(busiest.day)}, ${count(busiest.visitors, 'visitor')}.` : '',
      tapDays ? `WhatsApp taps on ${count(tapDays, 'day')}.` : 'No WhatsApp taps.',
    ].filter(Boolean).join(' ');
    const bars = rows.map((d) => {
      const h = top && d.visitors ? `max(2px, ${(d.visitors * 100 / top).toFixed(1)}%)` : '0';
      return `<span title="${esc(dayLine(d))}"><b style="height:${h}"></b></span>`;
    }).join('');
    const marks = rows.map((d) => `<span${d.whatsapp ? ' class="on"' : ''}></span>`).join('');
    const list = rows.slice().reverse().map((d) => `<div class="spread small"><span>${esc(weekDay(d.day))}</span>
      <span class="num">${esc(count(d.visitors, 'visitor'))}${d.whatsapp ? ` · ${esc(count(d.whatsapp, 'WhatsApp tap'))}` : ''}</span></div>`).join('');
    return `<section class="card stack tight" aria-labelledby="w-days"><h2 class="section-title" id="w-days">Visitors each day</h2>
      <figure class="daychart">
        <div role="img" aria-label="${esc(`Visitors each day, ${dateRange({ start: r.first_day, end: r.last_day })}. ${summary}`)}">
          <div class="daychart-top" aria-hidden="true">${esc(count(top, 'visitor'))}</div>
          <div class="daybars${dense}">${bars}</div>
          <div class="daymarks${dense}" aria-hidden="true">${marks}</div>
        </div>
        <div class="daychart-axis" aria-hidden="true"><span>${esc(isoDay(r.first_day))}</span><span>${esc(isoDay(r.last_day))}</span></div>
      </figure>
      <p class="small muted"><span class="wa-key">a day with WhatsApp taps</span> · ${esc(summary)}</p>
      <details class="daylist" data-keep="siteList"${S.ui.siteList ? ' open' : ''}><summary class="small muted">Day by day</summary>
        <div class="rows">${list}</div></details>
    </section>`;
  }

  function siteShares(list, key) {
    const sum = list.reduce((t, x) => t + (x[key] || 0), 0);
    return `<div class="shares">${list.map((x) => {
      const n = x[key] || 0;
      const part = sum ? (n * 100) / sum : 0;
      const pct = n && part < 1 ? '<1%' : `${Math.round(part)}%`;
      return `<div class="share"><span>${esc(x.label)}</span><span class="share-num">${num(n)} <span class="small muted">${pct}</span></span>
        <span class="share-bar" aria-hidden="true"><span style="width:${part.toFixed(1)}%"></span></span></div>`;
    }).join('')}</div>`;
  }

  const siteThumb = (d) => (photoSrc(d.img)
    ? `<img class="thumb" src="${esc(photoSrc(d.img))}" alt="" loading="lazy" decoding="async">`
    : '<span class="thumb" aria-hidden="true"></span>');

  SCREENS.website = () => {
    const st = S.site;
    const r = st.data[st.days];
    const chooser = `<div class="segmented" role="group" aria-label="Days to show">${SITE_DAYS.map((n) => `<button type="button" data-act="siteDays" data-days="${n}" aria-pressed="${n === st.days}">${n} days</button>`).join('')}</div>`;
    const foot = `<p class="small muted">${esc(SITE_FOOT)}</p>`;
    if (!r) {
      return `<section class="screen">${topBar('Website', { back: 'master', sub: 'www.rangoli-boutique.com' })}${chooser}
        ${st.error ? alertBox('bad', 'Could not load the visitors', st.error) : '<p class="muted small">Loading…</p>'}</section>`;
    }
    const top = topBar('Website', { back: 'master', sub: esc(dateRange({ start: r.first_day, end: r.last_day })) });
    if (!r.visitors) {
      return `<section class="screen">${top}${chooser}
        ${alertBox('', 'No visitors counted in these days yet', 'Visits to www.rangoli-boutique.com show here as they come in.')}${foot}</section>`;
    }
    const prev = r.previous || {};
    const glance = `<section class="ink-card" aria-label="These ${r.days} days at a glance">
        <div><span class="eyebrow">Visitors</span><span class="big">${num(r.visitors)}</span><span class="small">${esc(versus(r.visitors, prev.visitors, r.days))}</span></div>
        <div><span class="eyebrow">WhatsApp taps</span><span class="big">${num(r.whatsapp)}</span><span class="small">${esc(versus(r.whatsapp, prev.whatsapp, r.days))}</span></div>
        ${typeof r.from_bill === 'number' ? `<div class="ink-wide"><span class="eyebrow">From the bill message</span><span class="big">${num(r.from_bill)}</span>
          <span class="small">opened the website link in a bill</span><span class="small">${esc(versus(r.from_bill, prev.from_bill, r.days))}</span></div>` : ''}
      </section>
      <section class="card stats" aria-label="What they looked at">
        <div><span class="section-title">Designs looked at</span><span class="mid">${num(r.designs_seen)}</span><span class="small muted">${esc(perVisitor(r.designs_seen, r.visitors))}</span></div>
        <div><span class="section-title">Pages opened</span><span class="mid">${num(r.views)}</span><span class="small muted">${esc(perVisitor(r.views, r.visitors))}</span></div>
      </section>`;
    const part = (id, title, list, key, after = '') => (list && list.length
      ? `<section class="stack tight" aria-labelledby="${id}"><h2 class="section-title" id="${id}">${title}</h2>
          <div class="card">${siteShares(list, key)}</div>${after}</section>` : '');
    const designs = (r.designs || []).length ? `<section class="stack tight" aria-labelledby="w-designs"><h2 class="section-title" id="w-designs">Most looked-at designs</h2>
        <div class="list">${r.designs.map((d) => `<button type="button" class="item item-btn" data-act="invSearch" data-q="${esc(d.dress_id)}">${siteThumb(d)}
            <span class="what"><span><span class="code">${esc(d.dress_id)}</span> ${esc(d.title)}</span>
              <span class="small muted">${d.whatsapp ? esc(count(d.whatsapp, 'WhatsApp tap')) : 'No WhatsApp taps'}</span></span>
            <span class="num-col"><span class="price">${num(d.seen)}</span><span class="small muted">seen</span></span>${ICON.chevron}</button>`).join('')}</div>
        <p class="small muted">Open a design to see its pieces.</p></section>` : '';
    return `<section class="screen">${top}${chooser}${glance}
      ${siteChart(r)}
      ${part('w-from', 'Where people came from', r.sources, 'visitors')}
      ${part('w-dev', 'Phone or laptop', r.devices, 'visitors')}
      ${part('w-picks', 'What shoppers picked first', r.picks, 'count', '<p class="small muted">On the first screen of the website on a phone.</p>')}
      ${designs}
      ${foot}
    </section>`;
  };

  // A design's photo that no longer loads (taken off the website, say) leaves an empty frame.
  document.addEventListener('error', (e) => {
    const img = e.target;
    if (img && img.tagName === 'IMG' && img.classList.contains('thumb')) {
      const blank = document.createElement('span');
      blank.className = 'thumb';
      blank.setAttribute('aria-hidden', 'true');
      img.replaceWith(blank);
    }
  }, true);

  // ── Master: exhibitions ───────────────────────────────────────────────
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
        <label class="field"><span>Stall fee (₹)</span><input type="number" inputmode="numeric" name="stall_fee_inr" min="0"></label>
        <button class="btn btn-primary btn-block" type="submit">Create exhibition</button>
        <button class="btn btn-quiet" type="button" data-act="toggleNewEx">Cancel</button></form>`
      : '<button class="btn btn-primary btn-block" data-act="toggleNewEx">New exhibition</button>';
    return `<section class="screen">${switcher('master')}${topBar('Exhibitions', { back: 'master', sub: 'Each show is its own stock place' })}
      ${open.length ? `<section class="stack tight"><h2 class="section-title">On now</h2>${open.map(card).join('')}</section>` : ''}
      ${form}
      ${closed.length ? `<section class="stack tight"><h2 class="section-title">Earlier exhibitions</h2>${closed.map(card).join('')}</section>` : ''}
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
    if (!base) return `<section class="screen">${switcher('master')}${topBar('Exhibition', { back: 'exhibitions' })}<p class="muted">Loading…</p></section>`;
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
        <p class="small muted">Before staff and travel.</p></div>` : '';
    const confirm = S.ui.confirmClose === id ? `<div class="confirm"><strong>Close ${esc(d.name)}?</strong>
        <p class="small">${stillOut ? `${count(stillOut, 'piece')} not scanned back will be marked missing.` : 'Every piece is back.'} Sales already saved stay counted.</p>
        <div class="row"><button class="btn btn-danger btn-small" data-act="closeEx" data-id="${id}">Close it</button>
        <button class="btn btn-small" data-act="cancelClose">Keep it open</button></div></div>` : '';
    const missing = (d.missing_codes || []).length
      ? alertBox('bad', `${count(d.missing_codes.length, 'piece')} missing after the show`, d.missing_codes.slice(0, 12).join(', ') + (d.missing_codes.length > 12 ? ' …' : '')) : '';
    return `<section class="screen">
      ${switcher('master')}
      ${topBar(d.name, { back: 'exhibitions', sub: `${esc(dateRange(d))}${open ? '' : ' · closed'}` })}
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

  // Scanning pieces out to / back from a show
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
      else if (p.st === 'RETURNED') note = '<span class="error">Went back to the supplier</span>';
      else if (out && p.l === show.location_id) note = 'Already at the show';
      else note = esc(`from ${locName(p.l)}`);
      return `<div class="item"><span class="what"><span><span class="code">${esc(c)}</span> ${esc(p ? p.t : '')}</span><span class="small muted">${note}</span></span>
        <button class="remove" data-act="unscan" data-code="${esc(c)}" aria-label="Remove ${esc(c)}">×</button></div>`;
    }).join('');
    const remaining = out ? 0 : Object.values(S.pieces).filter((p) => p.l === show.location_id && p.st === 'IN_STOCK' && !scan.codes.includes(p.c)).length;
    const places = shelfPlaces();
    return `<section class="screen">
      ${switcher('master')}
      ${topBar(out ? `Taking pieces to ${show.name}` : `Back from ${show.name}`, { back: `exhibition-${scan.exhibition_id}` })}
      ${out ? '' : `<label class="field"><span>Put them on</span><select data-bind="scan.to" data-type="int">
        ${places.map((l) => `<option value="${l.id}" ${l.id === scan.to ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select></label>`}
      ${scanBox('', true)}
      <p><strong>${count(scan.codes.length, 'piece')} scanned</strong>${out ? '' : ` · ${remaining} still to scan back`}</p>
      ${rows ? `<div class="list">${rows}</div>` : ''}
      <div class="sticky-foot"><button class="btn btn-primary btn-block btn-big" data-act="finishScan" ${scan.codes.length ? '' : 'disabled'}>Done · ${count(scan.codes.length, 'piece')}</button>
      <button class="btn btn-quiet" data-act="cancelScan">Cancel</button></div>
    </section>`;
  };

  function scanForShow(code) {
    if (S.scan.codes.includes(code)) return fail(`${code} is already scanned.`);
    const p = S.pieces[code];
    S.scan.codes.push(code);
    save('scan');
    if (!p || isGone(p)) { beep(false); render(); return `${code}: check this one`; }
    beep(true);
    render();
    return `${code} scanned`;
  }

  // ── Master: settings ──────────────────────────────────────────────────
  SCREENS.settings = () => {
    const shop = S.shop || {};
    return `<section class="screen">${switcher('master')}${topBar('Settings', { back: 'master' })}
      <form class="card stack" data-form="shop"><h2 class="section-title">On the customer's bill</h2>
        <label class="field"><span>Shop name</span><input type="text" name="name" value="${esc(shop.name || 'Rangoli Boutique')}"></label>
        <label class="field"><span>Address</span><input type="text" name="address" value="${esc(shop.address || '')}"></label>
        <label class="field"><span>Phone</span><input type="tel" name="phone" value="${esc(shop.phone || '')}"></label>
        <button class="btn btn-primary" type="submit">Save shop details</button></form>
      <section class="card soft stack"><h2 class="section-title">Two addresses</h2>
        <p class="small"><strong>www.rangoli-boutique.com/master</strong> is this Master. On the shop laptop it opens with more room, with the same sections.</p>
        <p class="small"><strong>www.rangoli-boutique.com/team</strong> is Purchase and Sale, for everyone in the shop. It never shows Master.</p>
        <a class="btn" href="/team">Open Purchase and Sale</a></section>
      ${faceIdSection()}
      <section class="stack tight"><h2 class="section-title">This phone</h2>
        <p class="small muted">Stock list updated ${S.since ? esc(fmtDay(S.since, { day: 'numeric', month: 'short' }) + ' ' + fmtTime(S.since)) : 'never'} · ${count(Object.keys(S.pieces).length, 'piece')} known · ${count(S.outbox.length, 'change')} waiting</p>
        <button class="btn" data-act="fullSync">Update the stock list now</button>
        <form method="post" action="/team/logout" data-form="logout"><button class="btn btn-quiet" type="submit">Sign out of this phone</button></form>
      </section></section>`;
  };

  // Face ID: the phones (and laptops) where it opens Master. This phone
  // remembers which one is its own.
  function faceIdSection() {
    const K = S.keys;
    const mine = String(store.get('faceidMine', '')); // a passkey's id, or 'synced' (faceid.js)
    const day = (iso) => fmtDay(iso, { day: 'numeric', month: 'short', year: 'numeric' });
    let list = '<p class="small muted">Loading…</p>';
    if (K.error) list = `<p class="error" role="alert">${esc(K.error)}</p>`;
    else if (K.list && !K.list.length) list = '<p class="small muted">Not set up on any phone yet.</p>';
    else if (K.list) {
      list = `<div class="list">${K.list.map((k) => `<div class="item"><span class="what">
        <strong>${esc(k.name)}${String(k.id) === mine ? ' · this phone' : ''}</strong>
        <span class="small muted">Set up ${esc(day(k.created_at))} · ${k.last_used_at ? `last used ${esc(day(k.last_used_at))}` : 'not used yet'}</span></span>
        <button class="btn btn-small btn-quiet" data-act="faceRemove" data-id="${k.id}">Remove</button></div>`).join('')}</div>`;
    }
    // 'synced': this phone has one of them (from iCloud Keychain, say), not knowing which.
    const synced = mine === 'synced' && K.list && K.list.length > 0;
    const here = synced || (K.list && K.list.some((k) => String(k.id) === mine));
    // Setting up: the owner password again (step 'password'), then a tap that
    // opens Face ID (step 'ready').
    const cancel = '<button class="btn btn-quiet" type="button" data-act="faceCancel">Cancel</button>';
    let setup = synced ? '<p class="small muted">This phone has Face ID for Master already, through iCloud Keychain.</p>' : '';
    if (FACE.supported() && K.list && !here) {
      if (K.step === 'password') {
        setup = `<form class="card stack" data-form="faceStart">
          <label class="field"><span>Owner password, to set up Face ID</span><input type="password" name="password" autocomplete="current-password" required></label>
          ${K.stepError ? `<p class="error" role="alert">${esc(K.stepError)}</p>` : ''}
          <div class="row"><button class="btn btn-primary" type="submit"${S.online ? '' : ' disabled'}>Continue</button>${cancel}</div></form>`;
      } else if (K.step === 'ready') {
        setup = `<div class="card stack"><p class="small">Now tap to turn on Face ID. The phone looks at your face once.</p>
          <div class="row"><button class="btn btn-primary" data-act="faceSetup">${ICON.face}Turn on Face ID</button>${cancel}</div></div>`;
      } else {
        setup = `<button class="btn" data-act="faceAsk"${S.online ? '' : ' disabled'}>${ICON.face}Set up Face ID on this phone</button>
          <p class="small muted">Only on your own phone: anyone who can unlock this phone could then open Master.</p>`;
      }
    }
    return `<section class="stack tight" id="faceid" aria-labelledby="faceid-h"><h2 class="section-title" id="faceid-h">Face ID</h2>
      ${list}${setup}
      <p class="small muted">Face ID only opens Master. Changing the owner password turns Face ID off everywhere.</p></section>`;
  }

  // Redraws only this section, so a half-typed shop detail above stays.
  function paintFaceIds() {
    const box = document.getElementById('faceid');
    if (box) box.outerHTML = faceIdSection();
  }

  function faceStep(step, stepError) {
    S.keys.step = step;
    S.keys.stepError = stepError || '';
    if (step !== 'ready') S.keys.ready = null;
    paintFaceIds();
  }

  function loadFaceIds() {
    api('/team/api/owner/passkeys').then((d) => { S.keys.list = d.passkeys; S.keys.error = ''; paintFaceIds(); })
      .catch((e) => { S.keys.error = e.message; paintFaceIds(); });
  }

  const postJSON = (path, json) => api(path, { method: 'POST', json });

  // The lock screen fetches the Face ID challenge before the tap (faceid.js
  // says why). After a refusal, not again for 30 seconds.
  let facePrimeFailed = 0;
  function primeFaceId() {
    if (Date.now() - facePrimeFailed < 30e3) return;
    FACE.prepareUnlock((path, json) => postJSON(path, json).catch((e) => { facePrimeFailed = Date.now(); throw e; }));
  }

  // ── scanning ──────────────────────────────────────────────────────────
  function fail(message) {
    beep(false);
    toast(message, true);
    return message;
  }

  function onScan(raw) {
    touchOwner(); // camera scans raise no pointer or key event
    const code = normCode(raw);
    if (!code) return '';
    const screen = route();
    if (screen === 'exchange') return exchScan(raw); // may be a bill number or a name
    if (screen === 'return') return retScan(code); // the server knows whose it is
    if (screen === 'photos') return photoLookup(code);
    if (screen === 'inventory') return invLookup(code);
    if (!S.pieces[code] && S.online) {
      // Maybe added on another device since the last update.
      pull(false).then(() => { if (S.pieces[code]) onScan(code); else dispatchScan(screen, code); }).catch(() => dispatchScan(screen, code));
      return 'Looking up…';
    }
    return dispatchScan(screen, code);
  }

  function invLookup(code) {
    S.inv.q = code;
    const input = document.getElementById('inv-q');
    if (input) input.value = code;
    beep(true);
    loadInventory();
    return code;
  }

  function dispatchScan(screen, code) {
    if (screen === 'sale') return addToSale(code);
    if (screen === 'scan' && S.scan) return scanForShow(code);
    if (screen === 'tags') return addTag(code);
    if (screen === 'stats') { S.stats.q = code; loadBills(); render(); return code; }
    if (screen === 'record' && !S.bill && !S.ui.read) { const r = addTag(code); go('tags'); return r; }
    const p = S.pieces[code];
    if (!p) return fail(`${code} is not in the stock list.`);
    toast(`${code} · ${pieceLine(p)} · ${inr(p.p)} · ${p.st === 'SOLD' ? 'sold' : p.st === 'RETURNED' ? 'went back to the supplier' : locName(p.l)}`);
    return code;
  }

  // Bluetooth scanners type the code fast and press Enter. Catch that even
  // when no text box has focus.
  let keyBuffer = '';
  let lastKey = 0;
  // A text box other than the scan box can still have focus (say, a price just
  // changed). A fast burst of keys ending in Enter that looks like a piece code
  // is a scan: undo what it typed into the box and scan it.
  let fieldBuffer = '';
  let fieldLast = 0;
  let fieldEl = null;
  let fieldBefore = '';
  function fieldScan(e, t) {
    const now = performance.now();
    if (t !== fieldEl || now - fieldLast > 80) { fieldBuffer = ''; fieldEl = t; fieldBefore = t.value; }
    fieldLast = now;
    if (e.key === 'Enter') {
      const code = normCode(fieldBuffer);
      const burst = fieldBuffer.length >= 4 && /^[A-Z0-9]+(-[A-Z0-9]+)+$/.test(code) && /\d/.test(code);
      const raw = fieldBuffer;
      fieldBuffer = '';
      if (!burst) return;
      e.preventDefault();
      t.value = fieldBefore;
      t.dispatchEvent(new Event('input', { bubbles: true }));
      t.blur();
      onScan(raw);
    } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      fieldBuffer += e.key;
    }
  }

  document.addEventListener('keydown', (e) => {
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT')) {
      if (t.tagName !== 'SELECT' && t.id !== 'scan-input') fieldScan(e, t);
      return;
    }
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

  /**
   * A function that reads the tag codes in the camera's current picture: the
   * phone's own barcode reader where it has one (Chrome on Android), else
   * scan.js (iPhones). Null when neither is there.
   */
  async function tagReader() {
    if ('BarcodeDetector' in window) {
      try {
        const formats = await window.BarcodeDetector.getSupportedFormats();
        if (formats.includes('code_128')) {
          const detector = new window.BarcodeDetector({ formats: ['code_128'] });
          return async (video) => (await detector.detect(video)).map((b) => b.rawValue);
        }
      } catch (e) { /* use scan.js */ }
    }
    if (!window.RangoliScan) return null;
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    let once = ''; // a code that only one line read waits for the next picture to agree
    return async (video) => {
      const vw = video.videoWidth, vh = video.videoHeight;
      if (!vw || !vh) return [];
      // The middle half of the picture, around the frame on screen, at most 960 wide.
      const scale = Math.min(1, 960 / vw);
      canvas.width = Math.round(vw * scale);
      canvas.height = Math.round((vh / 2) * scale);
      ctx.drawImage(video, 0, vh / 4, vw, vh / 2, 0, 0, canvas.width, canvas.height);
      const found = window.RangoliScan.read(ctx.getImageData(0, 0, canvas.width, canvas.height).data, canvas.width, canvas.height);
      const sure = found.filter((f) => f.lines >= 2 || f.text === once).map((f) => f.text);
      once = (found.find((f) => f.lines === 1) || {}).text || '';
      return sure;
    };
  }

  async function openCamera() {
    if (!hasCamera()) { toast('Use the scanner or type the code on this phone.', true); return; }
    const reader = tagReader();
    const wrap = document.createElement('div');
    wrap.className = 'camera';
    wrap.innerHTML = '<video playsinline muted></video><div class="frame"></div><div class="bar-top"><span>Point at a tag</span><button type="button">Done</button></div><div class="last" aria-live="polite"></div>';
    document.body.appendChild(wrap);
    const video = wrap.querySelector('video');
    let stream = null;
    let stopped = false;
    const stop = () => {
      stopped = true;
      if (stream) stream.getTracks().forEach((t) => t.stop());
      wrap.remove();
    };
    wrap.querySelector('button').addEventListener('click', stop);
    try {
      // 1280 x 720 where the camera offers it: the bars on a small tag need the detail.
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment', width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false,
      });
    } catch (e) {
      stop();
      toast('The camera is not available. Allow camera use for this site, or use the scanner.', true);
      return;
    }
    if (stopped) { stream.getTracks().forEach((t) => t.stop()); return; } // Done while the phone asked
    video.srcObject = stream;
    video.play().catch(() => {});
    const read = await reader;
    if (stopped) return;
    if (!read) { stop(); toast('This phone can\'t read tags with the camera. Use the scanner or type the code.', true); return; }
    // One tag per opening: the first code read goes through, the frame turns
    // green for a moment and the camera closes.
    const tick = async () => {
      if (stopped) return;
      try {
        const code = (await read(video)).map(normCode).find(Boolean);
        if (code && !stopped) {
          stopped = true;
          wrap.querySelector('.frame').classList.add('got');
          wrap.querySelector('.last').textContent = onScan(code) || code;
          setTimeout(stop, 450);
          return;
        }
      } catch (e) { /* frame not ready */ }
      setTimeout(tick, 220);
    };
    tick();
  }

  // A phone photo made small enough to send quickly: a JPEG at most maxSide
  // pixels on its longer side, turned upright. If this phone can't, the photo
  // goes as it is (the server makes it smaller too), unless it is too big to
  // send. Never waits more than 20 s.
  const MAX_SEND = 11.5 * 1024 * 1024; // the server takes 12 MB at most
  async function shrinkPhoto(file, maxSide, quality) {
    const small = await Promise.race([
      drawSmaller(file, maxSide, quality).catch(() => null),
      new Promise((resolve) => setTimeout(() => resolve(null), 20e3)),
    ]);
    if (small) return small;
    if (file.size > MAX_SEND) throw new Error(TOO_BIG);
    return file;
  }

  async function drawSmaller(file, maxSide, quality) {
    let picture = null;
    let url = null;
    try {
      // Safari before 16 refuses imageOrientation 'from-image'; an <img>
      // also turns the photo upright from its EXIF.
      picture = await createImageBitmap(file, { imageOrientation: 'from-image' });
    } catch (e) {
      url = URL.createObjectURL(file);
      picture = new Image();
      await new Promise((resolve, reject) => { picture.onload = resolve; picture.onerror = reject; picture.src = url; });
    }
    const canvas = document.createElement('canvas');
    try {
      const w = picture.naturalWidth || picture.width;
      const h = picture.naturalHeight || picture.height;
      if (!w || !h) return null;
      const scale = Math.min(1, maxSide / Math.max(w, h));
      canvas.width = Math.round(w * scale);
      canvas.height = Math.round(h * scale);
      const g = canvas.getContext('2d');
      if (!g) return null; // out of canvas memory
      g.drawImage(picture, 0, 0, canvas.width, canvas.height);
      return await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
    } finally {
      if (picture && picture.close) picture.close();
      if (url) URL.revokeObjectURL(url);
      canvas.width = 0; // iPhones run out of canvas memory if canvases linger
      canvas.height = 0;
    }
  }

  // ── printing tags ─────────────────────────────────────────────────────
  // After a stop: the tags on the list not printed yet (codes added since count too).
  const tagsLeft = (tags) => (tags && tags.printed ? tags.codes.filter((c) => !tags.printed.includes(c)) : []);

  async function printTags(onlyLeft) {
    const tags = S.tags;
    if (!tags || !tags.codes.length) return;
    const codes = onlyLeft && tagsLeft(tags).length ? tagsLeft(tags) : tags.codes.slice();
    const labels = codes.map((c) => S.pieces[c]).filter(Boolean).map(labelFor);
    if (labels.length < codes.length) {
      toast('Some of these codes are not on this phone yet. Update the stock list, then print.', true);
      return;
    }
    try {
      const sent = await RP.print(labels);
      if (sent < labels.length) {
        tags.printed = (onlyLeft && tags.printed ? tags.printed : []).concat(codes.slice(0, sent));
        toast(`Printing stopped. ${count(sent, 'tag')} printed, ${tagsLeft(tags).length} left.`);
      } else {
        delete tags.printed;
        tags.stage = 'check';
      }
      save('tags');
    } catch (e) {
      toast(e.message, true);
    }
    render();
  }

  // ── actions ───────────────────────────────────────────────────────────
  let savingBill = false;
  const ACT = {
    go: (d) => go(d.to),
    webSet: (d) => webSet(d.dress, d.code, d.on === '1'),
    view: (d) => go(entryFor(d.to)),
    sync: () => syncNow({ home: true }),
    fullSync: () => { toast('Updating…'); syncNow({ full: true }).then(() => { render(); toast('Stock list updated.'); }); },
    camera: () => openCamera(),
    dismiss: (d) => { S.notes = S.notes.filter((n) => n.id !== d.id); save('notes'); render(); },
    lockMaster: () => { lockOwner(true); render(); },
    faceUnlock: async (d, el) => {
      el.disabled = true;
      try {
        const info = await FACE.unlock(postJSON);
        S.ui.ownerError = '';
        setOwner(info);
        render();
        loadMasterData(route());
      } catch (e) {
        if (FACE.cancelled(e)) {
          // Closed the Face ID sheet, or a phone with no Face ID for Master:
          // where that could be the reason, say so.
          S.ui.ownerError = FACE.knownHere() ? '' : "Face ID was closed, or isn't set up on this phone. Use the owner password.";
          render();
          return;
        }
        S.ui.ownerError = e instanceof ApiError ? e.message : "Face ID didn't work. Use the owner password.";
        render();
        // Face ID may have been removed or turned off meanwhile: ask again whether to offer it.
        if (e instanceof ApiError && e.status) api('/team/api/owner').then((info) => { if (!info.unlocked) { setOwner(info); render(); } }).catch(() => {});
      }
    },
    faceAsk: () => {
      faceStep('password');
      const input = document.querySelector('#faceid input[name="password"]');
      if (input) input.focus();
    },
    faceCancel: () => faceStep(''),
    faceSetup: async (d, el) => {
      if (!FACE.fresh(S.keys.ready)) { faceStep('password', 'That took too long. Type the owner password again.'); return; }
      el.disabled = true;
      try {
        const key = await FACE.setup(postJSON, S.keys.ready);
        store.set('faceidMine', key.id);
        S.keys.list = [...(S.keys.list || []), key];
        S.owner.faceid = true;
        save('owner');
        toast('Face ID is set up on this phone.');
      } catch (e) {
        // Closed the Face ID sheet: the button is still there to try again.
        if (FACE.cancelled(e)) { el.disabled = false; return; }
        if (FACE.already(e)) {
          store.set('faceidMine', 'synced'); // it has one of them, not saying which
          toast('Face ID is already set up on this phone.');
        } else {
          toast(e instanceof ApiError ? e.message : 'Face ID could not be set up on this phone.', true);
        }
      }
      faceStep('');
    },
    faceRemove: async (d, el) => {
      el.disabled = true;
      try {
        const res = await api(`/team/api/owner/passkeys/${encodeURIComponent(d.id)}`, { method: 'DELETE' });
        S.keys.list = res.passkeys;
        S.keys.error = '';
        // 'synced' may have been the one removed: forget it, and a setup will find out again.
        if ([d.id, 'synced'].includes(String(store.get('faceidMine', '')))) store.drop('faceidMine');
        S.owner.faceid = res.passkeys.length > 0;
        save('owner');
        toast('Face ID removed.');
      } catch (e) { toast(e.message, true); }
      paintFaceIds();
    },

    where: (d) => { S.sell.where = d.id ? parseInt(d.id, 10) : null; save('sell'); render(); },
    noShow: () => toast('No exhibition is open. The owner opens one in Master, under Exhibitions.'),
    pay: (d) => { S.sell.payment = d.id; save('sell'); render(); },
    unsell: (d) => { S.sell.items = S.sell.items.filter((i) => i.code !== d.code); save('sell'); render(); },
    completeSale: () => {
      const sale = S.sell;
      if (!sale.items.length) return;
      const phone = phoneOut(sale);
      if (phone.error) { toast(phone.error, true); return; }
      if (sale.items.some((i) => !(i.price > 0))) { toast('Every piece needs a price.', true); return; }
      const op = {
        ref: newRef(), kind: 'sale', at: nowIso(), location_id: sale.where,
        items: sale.items.map((i) => ({ code: i.code, price_paise: i.price })),
        customer_name: String(sale.name || '').replace(/\s+/g, ' ').trim().slice(0, 80),
        customer_phone: phone.value, payment: sale.payment,
      };
      const total = saleTotals(sale.items).total;
      S.sell = { ...freshSell(), where: sale.where, done: { ref: op.ref, total, codes: op.items.map((i) => i.code) } };
      save('sell');
      queue(op);
      render();
    },
    nextCustomer: () => { S.sell.done = null; save('sell'); render(); },

    pickBill: (d) => { const b = S.exch.results && S.exch.results[parseInt(d.n, 10)]; if (b) pickBill(b); },
    changeBill: () => { S.exch = freshExch(); save('exch'); render(); },
    toggleBack: (d) => {
      const X = S.exch;
      X.returns = X.returns.includes(d.code) ? X.returns.filter((c) => c !== d.code) : [...X.returns, d.code];
      save('exch'); render();
    },
    unexch: (d) => { S.exch.items = S.exch.items.filter((i) => i.code !== d.code); save('exch'); render(); },
    exchPay: (d) => { S.exch.pay = d.id; save('exch'); render(); },
    completeExchange: () => {
      const X = S.exch;
      const t = exchTotals();
      if (!X.bill || !t.ready) return;
      const phone = phoneOut(X);
      if (phone.error) { toast(phone.error, true); return; }
      if (X.items.some((i) => !(i.price > 0))) { toast('Every piece needs a price.', true); return; }
      const back = X.bill.items.filter((i) => X.returns.includes(i.code));
      const op = {
        ref: newRef(), kind: 'exchange', at: nowIso(), location_id: S.sell.where,
        exchange_of: X.bill.bill_no,
        returns: back.map((i) => i.code),
        back_items: back.map((i) => ({ code: i.code, title: i.title, price_paise: i.price_paise })), // for today's list
        items: X.items.map((i) => ({ code: i.code, price_paise: i.price })),
        customer_name: String(X.name || '').replace(/\s+/g, ' ').trim().slice(0, 80),
        customer_phone: phone.value, payment: exchPay(t.diff, X.pay),
      };
      S.exch = { ...freshExch(), done: { ref: op.ref, diff: t.diff, back: op.returns } };
      save('exch');
      queue(op);
      render();
    },
    nextExchange: () => { S.exch = freshExch(); save('exch'); render(); },
    retag: () => {
      const codes = ((S.exch.done && S.exch.done.back) || []).filter((c) => S.pieces[c]);
      if (!codes.length) return;
      if (!S.tags || S.tags.stage === 'done') S.tags = { codes: [], stage: 'list' };
      codes.forEach((c) => { if (!S.tags.codes.includes(c)) S.tags.codes.push(c); });
      S.tags.preview = codes[0];
      S.tags.stage = 'list';
      save('tags');
      go('tags');
    },

    unret: (d) => { S.ret.items = S.ret.items.filter((i) => i.code !== d.code); S.ret.ref = null; S.ret.confirm = false; save('ret'); render(); },
    retSupplier: (d) => { S.ret.supplier = d.name; save('ret'); render(); },
    retNext: () => {
      const R = S.ret;
      if (!R.items.length) return;
      if (!retTo(R)) { toast('Pick the supplier they are going back to.', true); return; }
      R.confirm = true;
      save('ret');
      if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
      render();
    },
    retEdit: () => { S.ret.confirm = false; save('ret'); render(); },
    saveReturn: (d, el) => saveReturn(el),
    nextReturn: () => { S.ret = freshRet(); S.ui.retUndo = null; save('ret'); render(); loadReturns(); },
    retUndoAsk: (d) => { S.ui.retUndo = parseInt(d.id, 10); render(); },
    retUndoNo: () => { S.ui.retUndo = null; render(); },
    retUndo: (d) => undoReturn(d.id),

    dropReadError: () => { S.ui.readError = ''; render(); },
    manualBill: () => {
      S.ui.readError = '';
      const place = shelfPlaces()[0];
      S.bill = { bill_id: null, supplier: '', bill_no: '', bill_date: todayIST(), total_inr: '', location_id: place ? place.id : null, lines: [blankLine()] };
      S.ui.editBill = true;
      save('bill'); render();
    },
    editBill: () => { S.ui.editBill = !S.ui.editBill; render(); },
    billSupplier: (d) => { S.ui.otherSupplier = false; S.bill.supplier = d.name; save('bill'); render(); },
    billSupplierOther: () => {
      S.ui.otherSupplier = true;
      S.ui.editBill = true;
      S.bill.supplier = '';
      save('bill'); render();
      const input = document.getElementById('bill-supplier');
      if (input) input.focus();
    },
    addLine: () => { S.bill.lines.push(blankLine()); save('bill'); render(); },
    dropLine: (d) => { S.bill.lines.splice(parseInt(d.line, 10), 1); save('bill'); render(); },
    markup: (d) => {
      const line = S.bill.lines[parseInt(d.line, 10)];
      const f = lineFigures(line);
      const pct = parseInt(d.pct, 10);
      if (f.cost && MARKUPS.includes(pct)) { line.price_inr = String(markupPrice(f.cost, pct) / 100); save('bill'); render(); }
    },
    gst: (d) => {
      const line = S.bill && S.bill.lines[parseInt(d.line, 10)];
      const rate = parseInt(d.rate, 10);
      if (line && GST_RATES.includes(rate)) { line.gst_rate = rate; save('bill'); render(); }
    },
    size: (d) => {
      const line = S.bill.lines[parseInt(d.line, 10)];
      line.sizes = line.sizes || {};
      const next = Math.max(0, (line.sizes[d.size] || 0) + parseInt(d.step, 10));
      if (next) line.sizes[d.size] = next; else delete line.sizes[d.size];
      save('bill'); render();
    },
    discardBill: () => {
      if (S.ui.confirmDiscard) { S.bill = null; S.ui.confirmDiscard = false; S.ui.editBill = false; save('bill'); render(); return; }
      S.ui.confirmDiscard = true;
      toast('Tap "Start again" once more to throw this bill away.');
      setTimeout(() => { S.ui.confirmDiscard = false; }, 4000);
    },
    saveBill: async (d, el) => {
      if (savingBill) return;
      const bill = S.bill;
      if (!String(bill.supplier || '').trim()) {
        S.ui.editBill = true;
        if (!S.suppliers.length) S.ui.otherSupplier = true;
        render();
        toast(S.suppliers.length ? 'Pick which supplier this bill is from.' : 'Add the supplier\'s name.', true);
        return;
      }
      for (const [n, line] of bill.lines.entries()) {
        const f = lineFigures(line);
        if (!String(line.title || '').trim()) { toast(`Item ${n + 1}: add the name for the tag.`, true); return; }
        if (!f.price) { toast(`Item ${n + 1}: add the selling price.`, true); return; }
        if (!f.cost) { toast(`Item ${n + 1}: add the cost.`, true); return; }
        if (!f.sized) { toast(`Item ${n + 1}: pick the size of each piece (Free size if it has none).`, true); return; }
        if (f.sized !== f.quantity) { toast(`Item ${n + 1}: the sizes add up to ${f.sized}, not ${f.quantity}.`, true); return; }
      }
      if (!S.online) { toast('Saving stock needs a connection.', true); return; }
      // New stock always starts on the shop's first rack.
      if (!loc(bill.location_id)) { const place = shelfPlaces()[0]; bill.location_id = place ? place.id : null; }
      delete bill.exhibition_location_id;
      if (!bill.ref) { bill.ref = newRef(); save('bill'); } // a retry of this bill carries the same ref
      savingBill = true;
      el.disabled = true;
      el.textContent = 'Saving…';
      let saved;
      try {
        saved = await api('/team/api/bills', { method: 'POST', json: bill });
      } catch (e) {
        toast(e.message, true);
        const button = document.getElementById('save-bill') || el; // the screen may have been redrawn
        button.disabled = false;
        button.textContent = 'Try saving again';
        return;
      } finally {
        savingBill = false;
      }
      S.bill = null;
      S.ui.editBill = false;
      S.ui.otherSupplier = false;
      // Tags still waiting from an earlier bill stay in the list.
      const earlier = tagsWaiting() ? S.tags.codes : [];
      S.tags = { codes: [...earlier, ...saved.codes.filter((c) => !earlier.includes(c))], stage: 'list', preview: saved.codes[0] };
      save('bill', 'tags');
      await syncNow({ home: true });
      toast(`${count(saved.codes.length, 'piece')} saved.`);
      go('tags');
    },

    previewTag: (d) => { S.tags.preview = d.code; save('tags'); render(); },
    clearTags: () => { S.tags = null; save('tags'); render(); },
    tagUntagged: () => {
      const codes = Object.values(S.pieces).filter((p) => p.st === 'IN_STOCK' && !p.tag).map((p) => p.c).slice(0, 500);
      if (!codes.length) { toast('Every piece in stock has a printed tag.'); return; }
      S.tags = { codes, stage: 'list', preview: codes[0] };
      save('tags');
      go('tags');
    },
    printTags: () => printTags(false),
    printLeft: () => printTags(true),
    stopPrint: () => RP.stop(),
    tagsPrinted: () => {
      queue({ ref: newRef(), kind: 'tags', at: nowIso(), codes: S.tags.codes.slice() });
      S.tags.stage = 'done';
      save('tags');
      render();
    },
    tagsDone: () => { S.tags = null; save('tags'); go('record'); },
    tagsToPhotos: () => { S.tags = null; save('tags'); go('photos'); },
    choosePrinter: (d) => {
      RP.choose(d && d.via === 'usb' ? 'usb' : 'bluetooth')
        .then((ok) => { if (ok) toast(`Connected to ${RP.state.name}${RP.state.via === 'usb' ? ' by cable' : ''}.`); })
        .catch((e) => toast(e.message, true));
    },
    forgetPrinter: () => { RP.forget(); toast('Printer forgotten.'); },
    testPrint: () => {
      RP.print([{ code: 'D-1000-1', title: 'Test tag', size: 'M', price_paise: 380000 }])
        .then(() => toast('Test tag sent to the printer.'))
        .catch((e) => toast(e.message, true));
    },

    invStatus: (d) => {
      S.inv.status = d.id;
      document.querySelectorAll('[data-act="invStatus"]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.id === d.id)));
      loadInventory();
    },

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
      const codes = scan.codes.filter((c) => S.pieces[c] && !isGone(S.pieces[c]));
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
        S.exDetail[id] = await api(`/team/api/exhibitions/${id}/close`, { method: 'POST', json: {} });
        S.ui.confirmClose = null;
        await syncNow({ home: true });
      } catch (e) { toast(e.message, true); }
    },

    pieceReprint: (d) => { reprintPiece(d.code); },
    pieceAsk: (d) => { const cur = S.piece[d.code]; if (cur) { cur.ask = true; render(); } },
    pieceKeep: (d) => { const cur = S.piece[d.code]; if (cur) { cur.ask = false; render(); } },
    pieceRemove: (d) => { removePieceHere(d.code); },
    invMissing: () => { S.inv.status = 'MISSING'; S.inv.q = ''; S.inv.place = ''; S.inv.data = null; go('inventory'); },
    invSearch: (d) => { S.inv.status = ''; S.inv.q = d.q; S.inv.place = ''; S.inv.data = null; go('inventory'); },
    custBills: (d) => { S.stats.q = d.q; S.stats.bills = null; S.ui.toBills = true; go('stats'); },
    statsCosts: (d) => { S.stats.editCosts = d.on === '1'; S.stats.costsError = ''; S.stats.costDraft = null; render(); },
    siteDays: (d) => {
      const days = parseInt(d.days, 10);
      // Tapping the chosen one again tries again after a failed load.
      if (!SITE_DAYS.includes(days) || (days === S.site.days && S.site.data[days])) return;
      S.site.days = days;
      S.site.error = '';
      render();
      loadSite();
    },
    billMoreAdd: (d) => {
      const cur = S.saleFix[d.id];
      if (!cur) return;
      cur.adds = (cur.adds || 1) + 1;
      render();
      const inputs = document.querySelectorAll('input[name="add"]');
      if (inputs.length) inputs[inputs.length - 1].focus();
    },
    billAsk: (d) => { const cur = S.saleFix[d.id]; if (cur) { cur.ask = true; render(); } },
    billKeep: (d) => { const cur = S.saleFix[d.id]; if (cur) { cur.ask = false; render(); } },
    billCancel: (d) => cancelBill(d.id),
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
    inv: () => { clearTimeout(invTimer); loadInventory(); },
    bills: () => { clearTimeout(billsTimer); loadBills(); },
    costs: (form) => { saveCostsHere(form); },
    saleFix: (form) => { saveBill(form); },
    piece: (form) => { savePiece(form); },
    supCode: (form) => { saveSupplierCode(form); },
    // Setting up Face ID, step 1: the owner password again.
    faceStart: async (form) => {
      const input = form.querySelector('input[name="password"]');
      form.querySelector('button[type="submit"]').disabled = true;
      try {
        S.keys.ready = await FACE.setupStart(postJSON, input.value);
        faceStep('ready');
      } catch (e) {
        if (S.keys.step) faceStep('password', e.message); // a locked Master has already redrawn
      }
    },
    unlock: async (form) => {
      const input = form.querySelector('input[name="password"]');
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      button.textContent = 'Checking…';
      try {
        const info = await api('/team/api/owner/unlock', { method: 'POST', json: { password: input.value } });
        input.value = '';
        S.ui.ownerError = '';
        setOwner(info);
        if (input === document.activeElement) input.blur();
        render();
        loadMasterData(route());
      } catch (e) {
        S.ui.ownerError = e.message;
        input.value = '';
        input.blur();
        render();
      }
    },
    newEx: async (form) => {
      const data = Object.fromEntries(new FormData(form));
      try {
        const ex = await api('/team/api/exhibitions', { method: 'POST', json: data });
        S.ui.newEx = false;
        S.exDetail[ex.id] = ex;
        await syncNow({ home: false });
        go(`exhibition-${ex.id}`);
      } catch (e) { toast(e.message, true); }
    },
    shop: async (form) => {
      // No gstin field on the phone: the server only changes the keys it is
      // sent, so the shop's GSTIN stays as it is.
      try {
        S.shop = await api('/team/api/shop', { method: 'POST', json: Object.fromEntries(new FormData(form)) });
        save('shop'); toast('Shop details saved.'); render();
      } catch (e) { toast(e.message, true); }
    },
    logout: () => {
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
    if (screen === 'sale' && !S.sell.done) {
      const t = saleTotals(S.sell.items);
      const total = document.getElementById('sell-total');
      if (total) total.textContent = inr(t.total);
      const line = document.getElementById('sell-line');
      if (line) line.textContent = t.line;
      const button = document.getElementById('complete-sale');
      if (button) button.textContent = `Complete sale · ${inr(t.total)}`;
    }
    if (screen === 'exchange' && S.exch.bill && !S.exch.done) {
      const t = exchTotals();
      const set = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
      set('exch-label', t.label);
      set('exch-total', inr(Math.abs(t.diff)));
      set('exch-line', t.line);
    }
    if (screen === 'record' && S.bill) {
      S.bill.lines.forEach((line, n) => {
        const f = lineFigures(line);
        const notes = document.getElementById(`price-notes-${n}`);
        if (notes) { notes.innerHTML = priceNotes(f, n); notes.hidden = !notes.innerHTML; }
        const markups = document.getElementById(`markups-${n}`);
        if (markups) markups.innerHTML = markupButtons(f, n);
        const sum = document.getElementById(`sizesum-${n}`);
        if (sum) sum.innerHTML = sizeLabel(f);
      });
      const button = document.getElementById('save-bill');
      if (button && !savingBill) button.textContent = `Save and print ${count(billPieces(S.bill), 'tag')}`;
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
    if (el.form && el.form.dataset.form === 'piece' && el.name) {
      const cur = S.piece[el.form.dataset.code];
      if (cur) (cur.draft || (cur.draft = {}))[el.name] = el.value;
      return;
    }
    if (el.form && el.form.dataset.form === 'saleFix' && el.dataset.k) {
      const cur = S.saleFix[el.form.dataset.id];
      if (cur) (cur.draft || (cur.draft = {}))[el.dataset.k] = el.type === 'checkbox' ? el.checked : el.value;
      return;
    }
    if (el.id === 'inv-q') {
      S.inv.q = el.value;
      clearTimeout(invTimer);
      invTimer = setTimeout(loadInventory, 250);
      return;
    }
    if (el.id === 'bills-q') {
      S.stats.q = el.value;
      clearTimeout(billsTimer);
      billsTimer = setTimeout(loadBills, 250);
      return;
    }
    if (el.dataset && el.dataset.bind && el.tagName !== 'SELECT') {
      setPath(el.dataset.bind, el.value, el.dataset.type);
      live();
    }
  });
  document.addEventListener('change', (e) => {
    const el = e.target;
    if (el.id === 'stats-month') {
      S.stats.month = el.value;
      S.stats.editCosts = false;
      el.blur();
      render();
      loadStats();
      return;
    }
    if (el.id === 'inv-place') {
      S.inv.place = el.value;
      el.blur();
      loadInventory();
      return;
    }
    if (el.dataset && el.dataset.printer) {
      const key = el.dataset.printer;
      if (el.type === 'checkbox') RP.settings[key] = el.checked;
      else if (key === 'darkness') RP.settings[key] = Math.max(1, Math.min(15, parseInt(el.value, 10) || 8));
      else if (key === 'label' || key === 'lang') RP.settings[key] = el.value;
      else RP.settings[key] = parseInt(el.value, 10) || 203;
      RP.saveSettings();
      el.blur();
      render();
      return;
    }
    if (el.dataset && el.dataset.bind && el.tagName === 'SELECT') {
      setPath(el.dataset.bind, el.value, el.dataset.type);
      render();
    }
    // A changed price can flip who pays on an exchange: redraw the choices then.
    if (el.dataset && el.dataset.bind && el.dataset.bind.startsWith('exch.items.') && exchSign(exchTotals()) !== S.ui.exchSign) render();
    // Photos (data-file inputs) have their own listener: see photoChosen.
  });

  // ── photo pickers ─────────────────────────────────────────────────────
  // On an iPhone the photo picker stays open while someone scrolls through
  // their photos. A redraw meanwhile (the sync every 30 s, or the one after
  // the app opens) used to replace the <input type=file>, so the photo then
  // chosen arrived on an input no longer on the page, out of reach of the
  // listener on document: nothing happened. Now the input whose picker is
  // open is kept (picking), render() puts it back in place of its new copy,
  // and every photo input carries its own listener, so a photo still arrives
  // if the screen changed meanwhile.
  let picking = null;

  function photoChosen(e) {
    const el = e.currentTarget;
    if (picking === el) picking = null;
    const file = el.files && el.files[0];
    el.value = ''; // so the same photo again still counts
    if (!file) return;
    if (el.dataset.file === 'bill') readBillPhoto(file);
    if (el.dataset.file === 'product') uploadProductPhoto(el.dataset.dress, file);
    if (el.dataset.file === 'web') webPhoto(el.dataset.dress, el.dataset.code, file);
  }

  function photoCancelled(e) {
    if (picking === e.currentTarget) picking = null;
  }

  // Tapping the button (a <label>) clicks its hidden input, which opens the picker.
  document.addEventListener('click', (e) => {
    const el = e.target;
    if (el instanceof HTMLInputElement && el.type === 'file' && el.dataset.file) picking = el;
  }, true);

  function photoInputs() {
    $app.querySelectorAll('input[type="file"][data-file]').forEach((el) => {
      el.addEventListener('change', photoChosen); // the same function twice is one listener
      el.addEventListener('cancel', photoCancelled);
    });
    if (!picking) return;
    const twin = Array.from($app.querySelectorAll('input[type="file"]')).find((el) => el !== picking && el.outerHTML === picking.outerHTML);
    if (twin) twin.replaceWith(picking);
  }

  // Keep a <details> open across redraws.
  document.addEventListener('toggle', (e) => {
    const el = e.target;
    if (el.dataset && el.dataset.keep) S.ui[el.dataset.keep] = el.open;
  }, true);
  // Using Master keeps it unlocked.
  ['pointerdown', 'keydown', 'input'].forEach((type) => document.addEventListener(type, () => {
    if (viewOf(route()) === 'master') touchOwner();
  }, true));

  // ── rendering ─────────────────────────────────────────────────────────
  const $app = document.getElementById('app');
  const THEME = { light: '#ffffff', dark: '#131215' };
  let lastRoute = null;

  function render() {
    const name = route();
    const view = viewOf(name);
    if (document.body.dataset.view !== view) {
      document.body.dataset.view = view;
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute('content', matchMedia('(prefers-color-scheme: dark)').matches ? THEME.dark : THEME.light);
    }
    let html;
    if (view === 'master' && !ownerOpen()) {
      html = lockScreen();
    } else {
      const m = /^exhibition-(\d+)$/.exec(name);
      html = m ? exhibitionView(parseInt(m[1], 10)) : name.startsWith('piece-') ? pieceView(name.slice(6)) : name.startsWith('bill-') ? billView(name.slice(5)) : SCREENS[name]();
    }
    const changed = name !== lastRoute;
    const focused = document.activeElement && document.activeElement.id;
    // A redraw under the scan box would lose a half-typed (or half-scanned) code.
    const typed = !changed && focused === 'scan-input'
      ? { value: document.activeElement.value, start: document.activeElement.selectionStart, end: document.activeElement.selectionEnd } : null;
    $app.innerHTML = html;
    photoInputs();
    if (changed) { window.scrollTo(0, 0); lastRoute = name; }
    if (S.ui.toBills && name === 'stats') {
      const bills = document.getElementById('st-bills');
      if (bills) { bills.scrollIntoView(); S.ui.toBills = false; }
    }
    const tag = document.getElementById('tag-canvas');
    if (tag && S.pieces[tag.dataset.code] && RP.draw) {
      try { RP.draw(labelFor(S.pieces[tag.dataset.code]), tag); } catch (e) { /* preview only */ }
    }
    const scan = document.getElementById('scan-input');
    if (scan && (changed || focused === 'scan-input') && !S.ui.read) {
      // Keep the box ready for the Bluetooth scanner without popping the
      // keyboard up on every screen change.
      if (focused === 'scan-input' || window.matchMedia('(pointer: fine)').matches) scan.focus();
    }
    if (typed && scan && typed.value) {
      scan.value = typed.value;
      try { scan.setSelectionRange(typed.start, typed.end); } catch (e) { /* caret only */ }
    }
    if (focused === 'inv-q' || focused === 'bills-q') {
      const q = document.getElementById(focused);
      if (q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); }
    }
  }

  function loadMasterData(name) {
    if (!S.online || !ownerOpen()) return;
    const m = /^exhibition-(\d+)$/.exec(name);
    if (m) {
      const id = parseInt(m[1], 10);
      flush().then(() => api(`/team/api/exhibitions/${id}`)).then((d) => { S.exDetail[id] = d; if (!busyTyping()) render(); }).catch(() => {});
    } else if (name === 'exhibitions') {
      api('/team/api/exhibitions').then((d) => { S.exList = d.exhibitions; if (!busyTyping()) render(); }).catch(() => {});
    } else if (name === 'settings') {
      api('/team/api/shop').then((d) => { S.shop = d; save('shop'); render(); }).catch(() => {});
      loadFaceIds();
    } else if (name === 'inventory') {
      loadInventory();
    } else if (name.startsWith('piece-')) {
      const cur = S.piece[name.slice(6)];
      if (cur) { cur.draft = null; cur.msg = null; cur.ask = false; }
      loadPiece(name.slice(6));
    } else if (name === 'stats') {
      loadStats(!!S.stats.data);
      loadBills();
    } else if (name.startsWith('bill-')) {
      const cur = S.saleFix[name.slice(5)];
      if (cur) { cur.draft = null; cur.msg = null; cur.ask = false; cur.saved = false; cur.adds = 1; }
      loadBill(name.slice(5));
    } else if (name === 'suppliers') {
      loadSuppliers();
    } else if (name === 'customers') {
      loadCustomers();
    } else if (name === 'website') {
      loadSite(!!S.site.data[S.site.days]);
    } else if (name === 'master') {
      syncNow({ home: false });
      api('/team/api/master').then((d) => { S.master = d; if (route() === 'master' && !busyTyping()) render(); }).catch(() => {});
    }
  }

  function onRoute() {
    const away = otherApp();
    if (away) { location.href = away; return; }
    const raw = (location.hash || '').slice(1);
    const name = route();
    if (raw !== name) history.replaceState(null, '', '#' + name);
    const view = viewOf(name);
    if (view !== 'master') store.set('lastView', view);
    S.ui.confirmClose = null;
    render();
    if (!S.online) return;
    if (view === 'master') { loadMasterData(name); return; }
    if (name === 'tags') {
      if (RP.supported && RP.settings.deviceId && RP.state.status === 'idle') RP.reconnect(); // the printer chosen before
    }
    if (name === 'return') loadReturns();
    syncNow({ home: true });
  }

  RP.onChange(() => { if (route() === 'tags' && !busyTyping()) render(); });

  window.addEventListener('hashchange', onRoute);
  window.addEventListener('online', () => { S.online = true; syncNow({ home: true }); });
  window.addEventListener('offline', () => setOnline(false));
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    checkIdle();
    syncNow({ home: true });
  });
  setInterval(checkIdle, 15000);
  setInterval(() => { if (document.visibilityState === 'visible') syncNow({ home: true }); }, 30000);

  const away = laptopDashboard() || otherApp();
  if (away) { location.replace(away); return; }

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register(BASE + '/sw.js', { scope: BASE }).catch(() => {});
    // The app used to live at /stock: drop that old offline copy.
    navigator.serviceWorker.getRegistrations().then((regs) => regs.forEach((r) => {
      if (/\/stock\/?$/.test(new URL(r.scope).pathname)) r.unregister();
    })).catch(() => {});
  }

  checkIdle();
  onRoute();
  if (!S.shop) api('/team/api/shop').then((d) => { S.shop = d; save('shop'); }).catch(() => {});
  // Ask the server whether Master is unlocked here (say, after the dashboard).
  // Team never unlocks it, and doesn't lock it either: the owner may have
  // Master open in another tab.
  api('/team/api/owner').then((info) => {
    const was = ownerOpen();
    setOwner(APP === 'master' ? info : { setup: info.setup, unlocked: false });
    if (ownerOpen() !== was && APP === 'master') { render(); loadMasterData(route()); }
  }).catch(() => {});
  syncNow({ full: true, home: true });
})();
