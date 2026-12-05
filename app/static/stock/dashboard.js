/* Rangoli Master on the laptop (/master/dashboard). The same seven sections as
 * Master on the phone, in the same order, with more room: Inventory,
 * Suppliers, Customers, Exhibitions, Business stats (with the bills), Website
 * (who came to www.rangoli-boutique.com) and Settings. The address after # matches the phone's, so a link opens the same
 * thing on either. A narrow screen gets the phone's Master instead. */
(() => {
  'use strict';

  // A phone gets the phone's Master, at the same place.
  if (matchMedia('(max-width: 700px)').matches && !/[?&]wide\b/.test(location.search)) {
    location.replace('/master' + location.hash);
    return;
  }

  const view = document.getElementById('view');
  const nav = document.getElementById('nav');
  const monthSel = document.getElementById('month');
  const monthLabel = document.getElementById('month-label');

  // ── helpers ─────────────────────────────────────────────────────────
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ESC[c]);
  const inr = (paise) => (paise < 0 ? '−₹' : '₹') + Math.abs(Math.round((paise || 0) / 100)).toLocaleString('en-IN');
  const minus = (paise) => (paise ? '−' + inr(paise) : inr(0));
  const num = (n) => (n || 0).toLocaleString('en-IN');
  const count = (n, one, many) => `${num(n)} ${n === 1 ? one : (many || one + 's')}`;
  const asDate = (iso) => { const [y, m, d] = String(iso).split('-').map(Number); return new Date(y, m - 1, d); };
  const day = (iso, opts = { day: 'numeric', month: 'short' }) => (iso ? asDate(iso).toLocaleDateString('en-IN', opts) : '');
  const dayYear = (iso) => day(iso, { day: 'numeric', month: 'short', year: 'numeric' });
  // A moment (ISO with time) as India sees it, so a sale at 1 am IST isn't put on the day before.
  const istDay = (iso) => (iso ? new Date(iso).toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric' }) : '');
  const istWhen = (iso) => (iso ? new Date(iso).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' }) : '');
  const historyList = (rows) => `<ul class="history">${rows.map((h) => `<li><span class="when">${esc(istWhen(h.at))}</span><br>${(h.changes || []).map(esc).join('<br>')}</li>`).join('')}</ul>`;
  const range = (start, end) => {
    if (!start) return '';
    if (!end || end === start) return day(start);
    const a = asDate(start), b = asDate(end);
    if (a.getMonth() === b.getMonth() && a.getFullYear() === b.getFullYear()) return `${a.getDate()}–${day(end)}`;
    return `${day(start)} – ${day(end)}`;
  };
  const clock = () => new Date().toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit' });
  const STATUS = { IN_STOCK: 'In stock', SOLD: 'Sold', MISSING: 'Missing', RETURNED: 'Returned' };
  // Master's lock screen; unlocking comes back to the tab open now.
  const lockScreen = () => '/master/unlock?next=' + encodeURIComponent('/master/dashboard' + location.hash);

  // background: a refresh nobody asked for, which doesn't keep Master unlocked.
  // method: only for DELETE; otherwise a body means POST.
  async function api(path, body, background, method) {
    const form = typeof FormData !== 'undefined' && body instanceof FormData;
    const headers = body ? (form ? { 'X-Stock-App': '1' } : { 'X-Stock-App': '1', 'Content-Type': 'application/json' }) : {};
    if (background) headers['X-Stock-Background'] = '1';
    if (method) headers['X-Stock-App'] = '1';
    const res = await fetch(path, {
      method: method || (body ? 'POST' : 'GET'),
      headers,
      body: body ? (form ? body : JSON.stringify(body)) : undefined,
      credentials: 'same-origin',
      cache: 'no-store',
    });
    if (res.status === 401) {
      location.href = '/team/login?next=' + encodeURIComponent('/master/dashboard' + location.hash);
      throw new Error('Signed out');
    }
    if (res.status === 403) {
      location.href = lockScreen();
      throw new Error('Master is locked');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'The server did not answer. Try again.');
    return data;
  }

  const panel = (id, title, inner, extra = '') =>
    `<section class="panel${extra}" aria-labelledby="${id}"><h2 id="${id}" class="panel-title">${title}</h2>${inner}</section>`;
  const note = (text) => `<p class="small muted">${text}</p>`;
  const bar = (value) => `<span class="meter"><span class="meter-track"><span style="width:${Math.max(0, Math.min(100, value))}%"></span></span>${value}%</span>`;
  const problem = (message, retry) => `<div class="alert bad" role="alert"><span class="bar"></span><span class="what"><strong>Could not load this</strong><span class="small">${esc(message)}</span></span>
    <button class="btn btn-small" data-act="${retry}">Try again</button></div>`;

  // ── overview ────────────────────────────────────────────────────────
  let month = null;
  let report = null;
  let editingCosts = false;

  let overviewSeq = 0;

  async function loadOverview(quiet) {
    const seq = ++overviewSeq;
    const top = document.getElementById('stats-top');
    if (!quiet && top) top.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const fresh = await api('/team/api/reports/month' + (month ? '?month=' + encodeURIComponent(month) : ''), null, quiet);
      if (seq !== overviewSeq) return;
      report = fresh;
      month = report.month;
      if (current === 'stats' && !sale) drawOverview();
    } catch (err) {
      const box = document.getElementById('stats-top');
      if (seq === overviewSeq && !quiet && box) box.innerHTML = problem(err.message, 'reloadOverview');
    }
  }

  function fillMonths(r) {
    monthSel.innerHTML = r.months.map((m) => `<option value="${esc(m.key)}"${m.key === r.month ? ' selected' : ''}>${esc(m.label)}</option>`).join('');
  }

  let toBills = false; // Customers asked to see someone's bills

  function showStats() {
    sale = null;
    view.innerHTML = `<div id="stats-top"><p class="boot">Loading…</p></div>
      <section class="stack" aria-labelledby="bills-h">
        <div class="dash-title"><h2 id="bills-h" class="panel-title">Bills</h2><span class="small muted" id="sales-sum"></span></div>
        <form class="filters" data-form="sales" role="search">
          <label class="field grow"><span>Find a bill</span><input type="search" name="q" placeholder="Bill number, tag code, name or phone" value="${esc(salesQ)}" autocomplete="off"></label>
        </form>
        <div id="sales-out"><p class="boot">Loading…</p></div>
      </section>`;
    loadSales();
    if (report) { drawOverview(); loadOverview(true); } else loadOverview();
    if (toBills) { toBills = false; document.getElementById('bills-h').scrollIntoView(); }
  }

  function drawOverview() {
    const top = document.getElementById('stats-top');
    if (!top) return;
    const r = report;
    fillMonths(r);
    const short = r.label.split(' ')[0];
    const costsMissing = Object.entries(r.costs).filter(([, v]) => v === null).map(([k]) => (k === 'staff' ? 'staff' : 'rent'));
    const shows = r.where.filter((w) => w.exhibition_id && w.pieces).map((w) => w.name);
    const places = ['Home', ...shows];
    const placesText = places.length > 3 ? `Home and ${shows.length} exhibitions` : places.join(', ').replace(/, ([^,]*)$/, ' and $1');
    const end = r.stock_end;
    const change = end.cost_paise - r.stock_start.cost_paise;
    const endLabel = r.is_current ? 'now' : day(r.last_day);
    const empty = !r.pieces_sold && !end.pieces && !r.stock_start.pieces;

    const kpis = `<section class="kpis" aria-label="Month at a glance">
      <div class="kpi kpi-main"><span class="kpi-label">Profit${r.costs_complete ? '' : ' so far'}</span><span class="kpi-value">${inr(r.profit_paise)}</span>
        <span class="kpi-sub">${r.costs_complete
          ? `after what the pieces cost and your other costs${r.sales_paise && r.profit_paise > 0 ? ` · ${(r.profit_paise * 100 / r.sales_paise).toFixed(1)}% of sales` : ''}`
          : `before ${costsMissing.join(' and ')} costs, which are not added yet`}</span></div>
      <div class="kpi"><span class="kpi-label">Sales</span><span class="kpi-value">${inr(r.sales_paise)}</span>
        <span class="kpi-sub">${count(r.pieces_sold, 'piece')} sold on ${count(r.bills, 'bill')}${r.exchanges ? ` · ${count(r.exchanges, 'exchange')}` : ''}</span></div>
      <div class="kpi"><span class="kpi-label">Stock at cost, ${esc(endLabel)}</span><span class="kpi-value">${inr(end.cost_paise)}</span>
        <span class="kpi-sub">${count(end.pieces, 'piece')}${r.stock_start.pieces || change ? ` · ${change >= 0 ? 'up' : 'down'} ${inr(Math.abs(change))} since ${esc(day(r.first_day))}` : ''}${r.returned && r.returned.pieces ? ` · ${count(r.returned.pieces, 'piece')} sent back to suppliers, ${inr(r.returned.cost_paise)}` : ''}</span></div>
      <div class="kpi"><span class="kpi-label">Unsold 90+ days</span><span class="kpi-value">${count(end.old_pieces, 'piece')}</span>
        <span class="kpi-sub">${inr(end.old_cost_paise)} at cost</span></div>
    </section>`;

    const row = (label, value, cls = '') => `<div class="dl-row${cls}"><dt>${label}</dt><dd>${value}</dd></div>`;
    const costValue = (v) => (v === null ? '<span class="muted">not added</span>' : minus(v));
    const costsForm = editingCosts ? `<form class="stack costs-form" data-form="costs">
        <div class="grid-2">
          <label class="field"><span>Staff and tailoring, ₹</span><input type="number" name="staff_inr" min="0" step="1" inputmode="numeric" value="${r.costs.staff === null ? '' : Math.round(r.costs.staff / 100)}"></label>
          <label class="field"><span>Rent, electricity, other, ₹</span><input type="number" name="rent_inr" min="0" step="1" inputmode="numeric" value="${r.costs.rent === null ? '' : Math.round(r.costs.rent / 100)}"></label>
        </div>
        <p class="error small" id="costs-error" hidden></p>
        <div class="row"><button class="btn btn-primary btn-small" type="submit">Save costs</button><button class="btn btn-quiet btn-small" type="button" data-act="cancelCosts">Cancel</button></div>
      </form>`
      : `<button class="btn btn-small" data-act="editCosts">${r.costs_complete ? 'Change' : 'Add'} ${esc(short)}'s costs</button>`;
    const profitPanel = panel('pl', 'How the profit adds up', `<dl class="dl">
        ${row('Sales', inr(r.sales_paise))}
        ${row(`Cost of the ${count(r.pieces_sold, 'piece')}`, minus(r.cost_paise))}
        ${row('Left after the pieces', inr(r.sales_paise - r.cost_paise), ' sub')}
        ${row('Exhibition stall fees', minus(r.stall_fees_paise))}
        ${row('Staff and tailoring', costValue(r.costs.staff))}
        ${row('Rent, electricity, other', costValue(r.costs.rent))}
        ${row('Profit', inr(r.profit_paise), ' total')}
      </dl>${costsForm}
      <div class="row"><a class="btn btn-small" href="/master/reports/sales-${esc(r.month)}.csv" download>Sales for the accountant (CSV)</a>
        <a class="btn btn-small" href="/master/reports/purchases-${esc(r.month)}.csv" download>Purchase bills (CSV)</a></div>`);

    const oldest = r.oldest.length
      ? `<div class="rows">${r.oldest.map((p) => `<div class="spread"><span class="what"><span><button type="button" class="linkbtn code" data-act="openPiece" data-code="${esc(p.code)}" aria-label="Open ${esc(p.code)}">${esc(p.code)}</button> ${esc(p.title)}${p.size ? ` · ${esc(p.size)}` : ''}</span>
          <span class="small muted">${p.supplier ? esc(p.supplier) + ' · ' : ''}cost ${inr(p.cost_paise)}</span></span><span class="price">${count(p.days, 'day')}</span></div>`).join('')}</div>
        ${note('Take these to the next exhibition or mark them down.')}`
      : note('Nothing in stock yet.');
    const oldPanel = panel('slow', 'Oldest unsold pieces', oldest);

    const sup = r.suppliers.length
      ? `<div class="table-wrap"><table><thead><tr><th scope="col">Supplier</th><th scope="col" class="r">Bought</th><th scope="col" class="r">Sold</th><th scope="col">Sold so far</th><th scope="col" class="r">Margin</th></tr></thead>
        <tbody>${r.suppliers.map((s) => `<tr><td>${esc(s.name)}</td><td class="r">${num(s.bought)}</td><td class="r">${num(s.sold)}</td><td>${bar(s.sold_pct)}</td><td class="r">${s.margin_pct === null ? '—' : Math.round(s.margin_pct) + '%'}</td></tr>`).join('')}</tbody></table></div>
        <p class="small muted">Every bill added in the app. Margin is on the pieces sold. <a href="#suppliers">All suppliers</a></p>`
      : note('No supplier bills yet. They appear here once stock is added from a bill on the phone.');
    const supPanel = panel('sup', 'Suppliers: what sells', sup, ' wide');

    const totalFees = r.where.reduce((a, w) => a + (w.fee_paise || 0), 0);
    const whereRows = r.where.map((w) => {
      const fee = w.fee_paise === null ? (w.fee_month ? `<span class="muted small">counted in ${esc(w.fee_month)}</span>` : '—') : inr(w.fee_paise);
      const per = w.fee_paise ? '₹' + (w.sales_paise / w.fee_paise).toFixed(2) : '—';
      const name = w.exhibition_id ? `${esc(w.name)}${w.start ? `, ${esc(range(w.start, w.end))}` : ''}` : esc(w.name);
      return `<tr><td>${name}</td><td class="r">${num(w.pieces)}</td><td class="r">${inr(w.sales_paise)}</td><td class="r">${fee}</td><td class="r">${per}</td></tr>`;
    }).join('');
    const wherePanel = panel('where', `Where ${esc(short)}'s sales came from`, `<div class="table-wrap"><table>
        <thead><tr><th scope="col">Where</th><th scope="col" class="r">Pieces</th><th scope="col" class="r">Sales</th><th scope="col" class="r">Stall fee</th><th scope="col" class="r">Sales per ₹1 of fee</th></tr></thead>
        <tbody>${whereRows}<tr class="tot"><td>Total</td><td class="r">${num(r.pieces_sold)}</td><td class="r">${inr(r.sales_paise)}</td><td class="r">${inr(totalFees)}</td><td></td></tr></tbody></table></div>
      ${note("Each exhibition is its own place in the app, so its sales are counted on their own. A show's stall fee counts in the month it starts.")}`, ' wide');

    top.innerHTML = `
      <div class="dash-title"><h1>${esc(r.label)}</h1>
        <span class="small muted">${esc(placesText)} · ${r.is_current ? `so far this month, updated ${esc(clock())}` : `${esc(day(r.first_day))} to ${esc(day(r.last_day))}`}</span></div>
      ${empty ? '<div class="alert"><span class="bar"></span><span class="what"><strong>Nothing recorded yet</strong><span class="small">Sales, stock and supplier bills from the phone app appear here as soon as they are saved.</span></span></div>' : ''}
      ${kpis}
      <div class="panels two">${profitPanel}${oldPanel}</div>
      <div class="panels two">${supPanel}${wherePanel}</div>`;
    if (editingCosts) {
      const first = view.querySelector('[name="staff_inr"]');
      if (first) first.focus();
    }
  }

  async function saveCosts(form) {
    const errorEl = form.querySelector('#costs-error');
    const button = form.querySelector('[type=submit]');
    button.disabled = true;
    errorEl.hidden = true;
    overviewSeq++; // a refresh already on its way must not draw the old costs over the saved ones
    try {
      report = await api('/team/api/reports/costs', {
        month: report.month,
        staff_inr: form.staff_inr.value.trim(),
        rent_inr: form.rent_inr.value.trim(),
      });
      overviewSeq++;
      month = report.month;
      editingCosts = false;
      drawOverview();
    } catch (err) {
      errorEl.textContent = err.message;
      errorEl.hidden = false;
      button.disabled = false;
    }
  }

  // ── pieces ──────────────────────────────────────────────────────────
  const filters = { q: '', status: 'IN_STOCK', place: '' };
  let piecesTimer = null;
  let piecesSeq = 0;

  function showPieces() {
    view.innerHTML = `<div class="dash-title"><h1>Inventory</h1><span class="small muted" id="pieces-sum"></span></div>
      <form class="filters" data-form="pieces" role="search">
        <label class="field grow"><span>Search</span><input type="search" name="q" placeholder="Code, name, supplier or size" value="${esc(filters.q)}" autocomplete="off"></label>
        <label class="field"><span>Status</span><select name="status">
          ${[['IN_STOCK', 'In stock'], ['SOLD', 'Sold'], ['MISSING', 'Missing'], ['RETURNED', 'Returned'], ['', 'All']].map(([v, l]) => `<option value="${v}"${filters.status === v ? ' selected' : ''}>${l}</option>`).join('')}
        </select></label>
        <label class="field"><span>Place</span><select name="place" id="place"><option value="">All places</option></select></label>
      </form>
      <div id="pieces-out"><p class="boot">Loading…</p></div>`;
    loadPieces();
  }

  async function loadPieces() {
    const seq = ++piecesSeq;
    const out = document.getElementById('pieces-out');
    const qs = new URLSearchParams(filters).toString();
    try {
      const data = await api('/team/api/reports/pieces?' + qs);
      if (seq !== piecesSeq || current !== 'inventory' || piece) return;
      const placeSel = document.getElementById('place');
      if (placeSel && placeSel.options.length === 1) {
        placeSel.insertAdjacentHTML('beforeend', data.places.map((p) => `<option value="${p.id}"${String(p.id) === filters.place ? ' selected' : ''}>${esc(p.name)}${p.active ? '' : ' (closed)'}</option>`).join(''));
      }
      document.getElementById('pieces-sum').textContent = `${count(data.total, 'piece')} · ${inr(data.cost_paise)} at cost · ${inr(data.price_paise)} at price`;
      if (!data.pieces.length) {
        out.innerHTML = note('No pieces match.');
        return;
      }
      const daysHead = filters.status === 'SOLD' ? 'Days to sell' : 'Days';
      out.innerHTML = `<div class="table-wrap panel flush"><table class="dense">
        <thead><tr><th scope="col">Code</th><th scope="col">Design</th><th scope="col">Size</th><th scope="col">Supplier</th><th scope="col" class="r">Cost</th><th scope="col" class="r">Price</th><th scope="col">Status</th><th scope="col">Place</th><th scope="col">Received</th><th scope="col" class="r">${daysHead}</th></tr></thead>
        <tbody>${data.pieces.map((p) => `<tr data-open="${esc(p.code)}"><td class="code"><button type="button" class="linkbtn" data-act="openPiece" data-code="${esc(p.code)}" aria-label="Open ${esc(p.code)}">${esc(p.code)}</button></td><td class="wrap">${esc(p.title)}${p.website === 'PUBLISHED' || p.website === 'SOLD_OUT' ? ' <span class="quiet-tag">On website</span>' : ''}</td><td>${esc(p.size)}</td><td>${esc(p.supplier)}</td>
          <td class="r">${inr(p.cost_paise)}</td><td class="r">${inr(p.price_paise)}</td>
          <td><span class="status s-${esc(p.status.toLowerCase())}">${esc(STATUS[p.status] || p.status)}</span>${p.sold ? ` <span class="small muted">${esc(day(p.sold))}</span>` : ''}</td>
          <td>${esc(p.place)}</td><td>${esc(dayYear(p.received))}</td><td class="r">${p.days == null ? '' : num(p.days)}</td></tr>`).join('')}</tbody></table></div>
        ${note('Click a piece to change it.')}
        ${data.total > data.limit ? note(`Showing the newest ${num(data.limit)} of ${num(data.total)}. Search to narrow the list.`) : ''}`;
    } catch (err) {
      if (seq === piecesSeq) out.innerHTML = problem(err.message, 'reloadPieces');
    }
  }

  // ── one piece: the editor ───────────────────────────────────────────
  let piece = null; // the piece_detail being edited
  let pieceMsg = null; // { text, bad }
  let pieceAsk = false; // "remove this piece" is waiting for a yes
  let pieceSeq = 0;

  const flash = (id, text, bad) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text || '';
    el.className = 'msg small' + (text ? (bad ? ' bad' : ' ok') : '');
  };

  // Opening a piece changes the address, so Back and a shared link both work.
  function openPiece(code) {
    if (location.hash === '#piece-' + code) loadPiece(code);
    else location.hash = '#piece-' + code;
  }

  async function loadPiece(code) {
    const seq = ++pieceSeq;
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const d = await api('/team/api/pieces/' + encodeURIComponent(code));
      if (seq !== pieceSeq || current !== 'inventory') return;
      piece = d; pieceMsg = null; pieceAsk = false;
      drawPiece();
      window.scrollTo(0, 0);
    } catch (err) {
      if (seq === pieceSeq && current === 'inventory') view.innerHTML = `<button class="btn btn-small back" type="button" data-act="closePiece">Back to Inventory</button>${problem(err.message, 'closePiece')}`;
    }
  }

  function drawPiece() {
    const d = piece, w = d.website, sold = d.status === 'SOLD', returned = d.status === 'RETURNED';
    const went = d.supplier_return;
    const msg = pieceMsg ? `<p id="pc-msg" class="msg small ${pieceMsg.bad ? 'bad' : 'ok'}" role="status">${esc(pieceMsg.text)}</p>` : '<p id="pc-msg" class="msg small" role="status"></p>';
    const bill = d.supplier_bill;
    const places = (d.places || []).slice();
    // A piece on a place that is no longer offered (a closed show) keeps it
    // selected, so saving other changes doesn't move it.
    if (d.location_id && !places.some((p) => String(p.id) === String(d.location_id))) {
      places.unshift({ id: d.location_id, name: `${d.place || 'Where it was'} (closed)` });
    }
    const where = sold || returned ? `<div class="field"><span>Where it is</span><p>${sold ? 'Sold' : 'Gone back to the supplier'}, so not on a rack</p></div>`
      : `<label class="field"><span>Where it is</span><select name="location_id">${places.map((p) => `<option value="${esc(p.id)}"${String(p.id) === String(d.location_id) ? ' selected' : ''}>${esc(p.name)}${p.active === false ? ' (closed)' : ''}</option>`).join('')}</select></label>`;
    const status = sold
      ? `<div class="field"><span>Status</span><p>${d.sale ? `Sold on bill <button type="button" class="linkbtn" data-act="openSale" data-id="${esc(d.sale.id)}">${esc(d.sale.bill_no)}</button>` : 'Sold'}${d.sold ? ` · ${esc(dayYear(d.sold))}` : ''}</p></div>`
      : returned
        ? `<div class="field"><span>Status</span><p>Went back to ${esc(went ? went.supplier : 'the supplier')}${went ? ` on return ${esc(went.return_no)} · ${esc(istDay(went.at))}` : ''}</p></div>`
      : `<label class="field"><span>Status</span><select name="status"><option value="IN_STOCK"${d.status === 'IN_STOCK' ? ' selected' : ''}>In stock</option><option value="MISSING"${d.status === 'MISSING' ? ' selected' : ''}>Missing</option></select></label>`;
    const supplierHint = bill && bill.pieces > 1 ? `Changing it changes the supplier for all ${num(bill.pieces)} pieces on this supplier bill.` : '';
    const history = d.history && d.history.length
      ? historyList(d.history)
      : note('Nothing has been changed on this piece yet.');
    const remove = d.can_remove ? (pieceAsk
      ? `<div class="confirm" role="alertdialog" aria-label="Remove this piece"><strong>Remove ${esc(d.code)}?</strong><span class="small">Only for a piece added by mistake. It can't be undone.</span>
          <span class="row"><button class="btn btn-danger btn-small" type="button" data-act="removePiece" id="pc-remove-yes">Remove this piece</button><button class="btn btn-quiet btn-small" type="button" data-act="removeNo">Keep it</button></span></div>`
      : `<div><button class="btn btn-danger btn-small" type="button" data-act="removeAsk">Remove this piece</button></div>`)
      : (d.why_not_remove && !sold ? `<p class="hint">${esc(d.why_not_remove)}</p>` : '');
    const photoBlock = w.photo_url
      ? `<img src="${esc(w.photo_url)}" alt="Photo of ${esc(d.title)}">`
      : '<div class="photo-none">No photo yet</div>';
    const websitePanel = panel('pc-web', 'On the website', `
      <p>${esc(w.label)} <span class="hint">· this is for the whole design, ${esc(d.dress_id)}</span></p>
      <div class="photo-box">${photoBlock}
        <div class="stack">
          <span><label class="btn btn-small file-btn">${w.has_photo ? 'Change the photo' : 'Add a photo'}<input type="file" id="pc-photo" accept="image/*"></label></span>
          <span class="row">
            ${w.on
              ? `<button class="btn btn-small" type="button" data-act="webOff">Take off the website</button><a class="btn btn-small" href="${esc(w.page_url)}" target="_blank" rel="noopener">See it on the website</a>`
              : `<button class="btn btn-primary btn-small" type="button" data-act="webOn"${w.has_photo ? '' : ' disabled'}>Put on the website</button>`}
          </span>
          ${!w.on && !w.has_photo ? '<p class="hint">Add a photo first. A design needs one to go on the website.</p>' : ''}
          <p id="pc-web-msg" class="msg small" role="status"></p>
        </div>
      </div>
      <form class="stack" data-form="words">
        <label class="field"><span>Words on the website</span><textarea name="description" rows="4" maxlength="2000">${esc(w.description)}</textarea></label>
        <span class="row"><button class="btn btn-small" type="submit">Save the words</button><span id="pc-words-msg" class="msg small" role="status"></span></span>
      </form>`);

    view.innerHTML = `<div class="editor stack">
      <button class="btn btn-small back" type="button" data-act="closePiece">Back to Inventory</button>
      <div class="dash-title"><h1>${esc(d.code)}</h1><span class="small muted">${esc(d.title)}${d.size ? ` · ${esc(d.size)}` : ''} · ${esc(d.status_label)}</span></div>
      ${panel('pc-edit', 'Change this piece', `<form class="stack" data-form="piece" novalidate>
        <div class="editor-grid">
          <label class="field wide"><span>Name</span><input type="text" name="title" value="${esc(d.title)}" maxlength="255" autocomplete="off">
            <span class="hint">Changes the name of all ${count(d.design_pieces, 'piece')} of this design.</span></label>
          <label class="field"><span>Size</span><input type="text" name="size" value="${esc(d.size)}" maxlength="20" autocomplete="off"></label>
          <label class="field"><span>Selling price, ₹</span><input type="number" name="price_inr" min="0" step="1" inputmode="numeric" value="${Math.round(d.price_paise / 100)}"></label>
          <label class="field"><span>Cost, ₹</span><input type="number" name="cost_inr" min="0" step="1" inputmode="numeric" value="${Math.round(d.cost_paise / 100)}"></label>
          <label class="field"><span>Supplier</span><input type="text" name="supplier" list="pc-suppliers" value="${esc(d.supplier)}" autocomplete="off"${bill ? '' : ' disabled'}>
            <datalist id="pc-suppliers">${(d.suppliers || []).map((n) => `<option value="${esc(n)}"></option>`).join('')}</datalist>
            ${supplierHint ? `<span class="hint">${esc(supplierHint)}</span>` : ''}</label>
          <label class="field"><span>The day it came in</span><input type="date" name="received_on" value="${esc(d.received || '')}"></label>
          ${where}${status}
        </div>
        <div class="row"><button class="btn btn-primary" type="submit">Save changes</button>${msg}</div>
      </form>`)}
      ${websitePanel}
      ${returned ? '' : panel('pc-tag', 'Tag', d.tag_printed
        ? `<p class="small">A tag has been printed for this piece. If it is lost or wrong, ask for a new one. It then shows under Print tags on the phone.</p>
           <div><button class="btn btn-small" type="button" data-act="reprint">Print a new tag</button> <span id="pc-tag-msg" class="msg small" role="status"></span></div>`
        : '<p class="small muted">No tag has been printed for this piece yet. Print it from the phone.</p>')}
      ${panel('pc-hist', 'What was changed', history)}
      ${remove}
    </div>`;
    if (pieceAsk) { const b = document.getElementById('pc-remove-yes'); if (b) b.focus(); }
  }

  function pieceChanges(form) {
    const d = piece, out = {};
    const text = (name) => form.elements[name].value.trim().replace(/\s+/g, ' ');
    if (text('title') !== d.title) out.title = text('title');
    if (text('size').toUpperCase() !== (d.size || '').toUpperCase()) out.size = text('size');
    const same = (name, paise) => Number(form.elements[name].value) === paise / 100 && form.elements[name].value.trim() !== '';
    if (!same('price_inr', d.price_paise)) out.price_inr = form.elements.price_inr.value.trim();
    if (!same('cost_inr', d.cost_paise)) out.cost_inr = form.elements.cost_inr.value.trim();
    if (!form.elements.supplier.disabled && text('supplier') !== (d.supplier || '')) out.supplier = text('supplier');
    const rec = form.elements.received_on.value;
    if (rec && rec !== d.received) out.received_on = rec;
    if (form.elements.location_id && String(form.elements.location_id.value) !== String(d.location_id)) out.location_id = form.elements.location_id.value;
    if (form.elements.status && form.elements.status.value !== d.status) out.status = form.elements.status.value;
    return out;
  }

  // Sends changes for the open piece and shows the fresh piece it answers with.
  async function postPiece(body, form, msgId) {
    const button = form && form.querySelector('[type=submit]');
    if (button) button.disabled = true;
    flash(msgId, '');
    try {
      const r = await api('/team/api/pieces/' + encodeURIComponent(piece.code), body);
      const nothing = r.note;
      piece = r;
      pieceMsg = { text: nothing || 'Saved', bad: false };
      pieceAsk = false;
      drawPiece();
    } catch (err) {
      if (button) button.disabled = false;
      flash(msgId, err.message, true);
    }
  }

  function savePiece(form) {
    const changes = pieceChanges(form);
    if (!Object.keys(changes).length) { flash('pc-msg', 'Nothing was changed.'); return; }
    postPiece(changes, form, 'pc-msg');
  }

  async function removePiece() {
    try {
      await api('/team/api/pieces/' + encodeURIComponent(piece.code) + '/remove', {});
      piece = null;
      location.hash = '#inventory';
    } catch (err) {
      pieceAsk = false; pieceMsg = { text: err.message, bad: true };
      drawPiece();
    }
  }

  async function setWebsite(on) {
    flash('pc-web-msg', '');
    try {
      const r = await api('/team/api/products/' + encodeURIComponent(piece.dress_id) + '/website', { on });
      piece.website = r.website;
      pieceMsg = null;
      drawPiece();
      flash('pc-web-msg', r.note || (on ? 'It is on the website.' : 'It is off the website.'));
    } catch (err) {
      flash('pc-web-msg', err.message, true);
    }
  }

  async function uploadPhoto(input) {
    const file = input.files && input.files[0];
    if (!file) return;
    flash('pc-web-msg', 'Sending the photo…');
    const data = new FormData();
    data.append('photo', file);
    try {
      const wasOn = piece.website && piece.website.on;
      await api('/team/api/products/' + encodeURIComponent(piece.dress_id) + '/photo', data);
      const fresh = await api('/team/api/pieces/' + encodeURIComponent(piece.code));
      piece = fresh; pieceMsg = null;
      drawPiece();
      // A design whose tag is printed goes on the website by itself once it has a photo.
      flash('pc-web-msg', !wasOn && fresh.website.on ? 'Photo saved. Its tag is printed, so it is on the website now.' : 'Photo saved.');
    } catch (err) {
      input.value = '';
      flash('pc-web-msg', err.message, true);
    }
  }

  // ── sales: every bill, and fixing one ───────────────────────────────
  let salesQ = '';
  let salesTimer = null;
  let salesSeq = 0;
  let sale = null; // the bill being fixed
  let saleMsg = null;
  let saleSaved = false; // show the "send the corrected bill" links
  let saleAsk = false;
  let addSlots = 1;

  const digitsOf = (v) => String(v || '').replace(/\D/g, '');
  const waNumber = (v) => { const d = digitsOf(v); return d.length === 10 ? '91' + d : d; };

  function billMessage(s) {
    const first = String(s.customer_name || '').trim().split(' ')[0];
    const when = s.at ? istDay(s.at) : '';
    const live = s.items.filter((i) => i.price_paise > 0);
    const lines = live.map((i, n) => `${n + 1}. ${i.title || i.code}${i.size ? ` · ${String(i.size).replace(/^Size /, '')}` : ''} · ${inr(i.price_paise)}`);
    return [
      `${first ? `Hi ${first}, thank you` : 'Thank you'} for shopping at Rangoli Boutique!`, '',
      `*Bill ${s.bill_no}*${when ? ` · ${when}` : ''}`, '',
      ...lines, '',
      `*Total ${inr(s.total_paise)}*`,
      `Paid by ${s.payment_label}`, '',
      s.bill_url, '',
      'See our latest pieces: https://www.rangoli-boutique.com/?ref=bill', // ?ref=bill: counted under Website
      'Instagram: https://www.instagram.com/rangoli.poonam/',
    ].join('\n');
  }
  const waLink = (s) => `https://wa.me/${waNumber(s.customer_phone)}?text=${encodeURIComponent(billMessage(s))}`;
  const smsLink = (s) => `sms:+${waNumber(s.customer_phone)}?&body=${encodeURIComponent(billMessage(s).replace(/\*/g, ''))}`;

  async function loadSales() {
    const seq = ++salesSeq;
    const out = document.getElementById('sales-out');
    if (!out) return;
    try {
      const data = await api('/team/api/sales' + (salesQ.trim() ? '?q=' + encodeURIComponent(salesQ.trim()) : ''));
      if (seq !== salesSeq || current !== 'stats' || sale) return;
      const sum = document.getElementById('sales-sum');
      if (sum) sum.textContent = data.sales.length >= data.limit ? `The latest ${num(data.limit)} bills` : count(data.sales.length, 'bill');
      if (!data.sales.length) { out.innerHTML = note(salesQ.trim() ? 'No bill matches.' : 'No sales yet.'); return; }
      out.innerHTML = `<div class="table-wrap panel flush"><table class="dense">
        <thead><tr><th scope="col">Bill</th><th scope="col">Date</th><th scope="col">Customer</th><th scope="col" class="r">Pieces</th><th scope="col" class="r">Total</th><th scope="col">Paid by</th><th scope="col">Place</th></tr></thead>
        <tbody>${data.sales.map((s) => `<tr data-open-sale="${esc(s.id)}"${s.cancelled ? ' class="row-muted"' : ''}>
          <td><button type="button" class="linkbtn" data-act="openSale" data-id="${esc(s.id)}" aria-label="Open bill ${esc(s.bill_no)}">${esc(s.bill_no)}</button>
            ${s.cancelled ? ' <span class="tag-cancelled">Cancelled</span>' : ''}${s.exchange_of ? ` <span class="small muted">Exchange for ${esc(s.exchange_of)}</span>` : ''}</td>
          <td>${esc(istDay(s.at))}</td>
          <td class="wrap">${s.customer_name ? esc(s.customer_name) : '<span class="muted">No name</span>'}${s.customer_phone ? ` <span class="small muted">${esc(s.phone_label || s.customer_phone)}</span>` : ''}</td>
          <td class="r">${num(s.pieces)}</td><td class="r">${inr(s.total_paise)}</td><td>${esc(s.payment_label)}</td><td>${esc(s.place)}</td></tr>`).join('')}</tbody></table></div>
        ${note('Click a bill to fix it or cancel it.')}`;
    } catch (err) {
      if (seq === salesSeq && out.isConnected) out.innerHTML = problem(err.message, 'reloadSales');
    }
  }

  function openSale(id) {
    if (location.hash === '#bill-' + id) loadSale(id);
    else location.hash = '#bill-' + id;
  }

  async function loadSale(id) {
    const seq = ++salesSeq;
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const d = await api('/team/api/sales/' + encodeURIComponent(id));
      if (seq !== salesSeq || current !== 'stats') return;
      sale = d; saleMsg = null; saleSaved = false; saleAsk = false; addSlots = 1;
      drawSale();
      window.scrollTo(0, 0);
    } catch (err) {
      if (seq === salesSeq && current === 'stats') view.innerHTML = `<button class="btn btn-small back" type="button" data-act="closeSale">Back to Business stats</button>${problem(err.message, 'closeSale')}`;
    }
  }

  function drawSale() {
    const s = sale;
    const cancelled = !!s.cancelled;
    const exchange = !!s.exchange_of;
    const readOnly = cancelled;
    const dis = readOnly ? ' disabled' : '';
    const msg = saleMsg ? `<p id="sl-msg" class="msg small ${saleMsg.bad ? 'bad' : 'ok'}" role="status">${esc(saleMsg.text)}</p>` : '<p id="sl-msg" class="msg small" role="status"></p>';
    const lines = s.items.map((i, n) => {
      const reason = i.exchanged ? `Exchanged later on bill ${esc(i.exchanged.bill_no)}, so it can't change.` : (exchange ? "This is an exchange bill, so its pieces can't change." : '');
      const label = `${esc(i.code)} ${esc(i.title)}${i.size ? ` · ${esc(i.size)}` : ''}${i.returned ? ' <span class="small muted">brought back</span>' : ''}`;
      if (i.price_paise < 0) return `<div class="line"><span class="line-name">${label}</span><span class="num">${inr(i.price_paise)}</span><span></span></div>`;
      return `<div class="line" data-code="${esc(i.code)}"><span class="line-name"><span>${label}</span>${reason ? `<span class="hint">${reason}</span>` : ''}</span>
        <label class="field"><span class="hint">Price, ₹</span><input type="number" name="price" min="0" step="1" inputmode="numeric" data-was="${Math.round(i.price_paise / 100)}" value="${Math.round(i.price_paise / 100)}" aria-label="Price of ${esc(i.code)}, rupees"${i.locked || readOnly ? ' readonly' : ''}></label>
        ${i.locked || readOnly ? '<span></span>' : `<label class="check"><input type="checkbox" name="remove" value="${esc(i.code)}"> Take off this bill</label>`}</div>`;
    }).join('');
    const adds = Array.from({ length: addSlots }, (_, n) => `<input type="text" name="add" class="add-code" autocomplete="off" autocapitalize="characters" placeholder="Tag code" aria-label="Piece to add, tag code ${n + 1}">`).join('');
    const editable = !readOnly && !exchange;
    const cancelBlock = cancelled ? ''
      : s.can_cancel ? (saleAsk
        ? `<div class="confirm" role="alertdialog" aria-label="Cancel this bill"><strong>Cancel bill ${esc(s.bill_no)}?</strong>
            <span class="small">It keeps its number and is marked cancelled. Its pieces go back into stock, and it drops out of your sales.</span>
            <span class="row"><button class="btn btn-danger btn-small" type="button" data-act="cancelSale" id="sl-cancel-yes">Cancel this bill</button><button class="btn btn-quiet btn-small" type="button" data-act="cancelNo">Keep the bill</button></span></div>`
        : `<div><button class="btn btn-danger btn-small" type="button" data-act="cancelAsk">Cancel this bill</button></div>`)
      : `<p class="small muted">${esc(s.why_not_cancel)}</p>`;
    const send = saleSaved && s.customer_phone && !cancelled
      ? `<div class="stack tight"><strong>Send the corrected bill</strong><span class="row">
          <a class="btn btn-primary btn-small" href="${esc(waLink(s))}" target="_blank" rel="noopener">Send the corrected bill on WhatsApp</a>
          <a class="btn btn-small" href="${esc(smsLink(s))}">Send it as a text message</a></span></div>` : '';
    const history = s.history && s.history.length
      ? historyList(s.history)
      : note('Nothing has been changed on this bill yet.');
    view.innerHTML = `<div class="editor stack">
      <button class="btn btn-small back" type="button" data-act="closeSale">Back to Business stats</button>
      <div class="dash-title"><h1>${esc(s.bill_no)}${cancelled ? ' <span class="tag-cancelled">Cancelled</span>' : ''}</h1>
        <span class="small muted">${esc(istDay(s.at))} · ${inr(s.total_paise)} · <a href="${esc(s.bill_url)}" target="_blank" rel="noopener">See the customer's bill</a></span></div>
      ${cancelled ? '<div class="alert"><span class="bar"></span><span class="what"><strong>This bill is cancelled</strong><span class="small">Its pieces are back in stock and it no longer counts in your sales. A cancelled bill cannot be changed.</span></span></div>' : ''}
      ${exchange && !cancelled ? `<div class="alert"><span class="bar"></span><span class="what"><strong>Exchange for ${esc(s.exchange_of)}</strong><span class="small">On an exchange bill only the customer's name and phone number can be changed.</span></span></div>` : ''}
      ${s.exchanges && s.exchanges.length ? `<p class="small muted">Exchanged later on ${s.exchanges.map((x) => `<button type="button" class="linkbtn" data-act="openSale" data-id="${esc(x.id)}">${esc(x.bill_no)}</button>`).join(', ')}.</p>` : ''}
      <form class="stack" data-form="sale" novalidate>
        ${panel('sl-who', 'The customer', `<div class="editor-grid">
          <label class="field"><span>Name</span><input type="text" name="customer_name" value="${esc(s.customer_name)}" autocomplete="off"${dis}></label>
          <label class="field"><span>Phone number</span><input type="tel" name="customer_phone" value="${esc(s.phone_label || s.customer_phone)}" autocomplete="off"${dis}></label>
          <label class="field"><span>How they paid</span><select name="payment"${dis}${editable ? '' : ' disabled'}>${(s.payments || []).map((p) => `<option value="${esc(p.id)}"${p.id === s.payment ? ' selected' : ''}>${esc(p.name)}</option>`).join('')}${(s.payments || []).some((p) => p.id === s.payment) ? '' : `<option value="${esc(s.payment)}" selected>${esc(s.payment_label)}</option>`}</select></label>
          <label class="field"><span>Where it was sold</span><select name="location_id"${dis}${editable ? '' : ' disabled'}>${(s.places || []).map((p) => `<option value="${esc(p.id)}"${String(p.id) === String(s.location_id) ? ' selected' : ''}>${esc(p.name)}</option>`).join('')}</select></label>
        </div>`)}
        ${panel('sl-items', 'The pieces', `<div class="lines">${lines}</div>
          ${editable ? `<p class="hint">A piece you take off goes back into stock. A bill needs at least one piece; to undo the whole sale, cancel the bill instead.</p>
          <div class="stack tight"><span class="field-label">Add a piece</span><span class="row" id="sl-adds">${adds}</span>
          <span><button class="btn btn-quiet btn-small" type="button" data-act="moreAdd">Add another piece</button></span></div>` : ''}`)}
        ${readOnly ? '' : `<div class="row"><button class="btn btn-primary" type="submit">Save changes</button>${msg}</div>`}
      </form>
      ${send}
      ${cancelBlock}
      ${panel('sl-hist', 'What was changed', history)}
    </div>`;
    if (saleAsk) { const b = document.getElementById('sl-cancel-yes'); if (b) b.focus(); }
  }

  function saleChanges(form) {
    const s = sale, out = {};
    const val = (n) => form.elements[n].value.trim();
    if (val('customer_name') !== (s.customer_name || '')) out.customer_name = val('customer_name');
    if (val('customer_phone') !== (s.phone_label || s.customer_phone || '')) out.customer_phone = val('customer_phone');
    if (!s.exchange_of) {
      if (form.elements.payment.value !== s.payment) out.payment = form.elements.payment.value;
      if (String(form.elements.location_id.value) !== String(s.location_id || '')) out.location_id = form.elements.location_id.value;
      const prices = {};
      const remove = Array.from(form.querySelectorAll('input[name="remove"]:checked')).map((c) => c.value);
      form.querySelectorAll('input[name="price"]').forEach((inp) => {
        const code = inp.closest('.line').dataset.code;
        if (!inp.readOnly && inp.value.trim() !== inp.dataset.was && !remove.includes(code)) prices[code] = inp.value.trim();
      });
      if (Object.keys(prices).length) out.prices = prices;
      if (remove.length) out.remove = remove;
      const add = Array.from(form.querySelectorAll('input[name="add"]')).map((i) => i.value.trim().toUpperCase()).filter(Boolean);
      if (add.length) out.add = add;
    }
    return out;
  }

  async function saveSale(form) {
    const changes = saleChanges(form);
    if (!Object.keys(changes).length) { flash('sl-msg', 'Nothing was changed.'); return; }
    const button = form.querySelector('[type=submit]');
    button.disabled = true;
    flash('sl-msg', '');
    try {
      const r = await api('/team/api/sales/' + encodeURIComponent(sale.id) + '/fix', changes);
      sale = r; addSlots = 1; saleAsk = false;
      saleSaved = !r.note;
      saleMsg = { text: r.note || 'Saved', bad: false };
      drawSale();
    } catch (err) {
      button.disabled = false;
      flash('sl-msg', err.message, true);
    }
  }

  async function cancelSale() {
    try {
      sale = await api('/team/api/sales/' + encodeURIComponent(sale.id) + '/cancel', {});
      saleMsg = null; saleSaved = false; saleAsk = false;
      drawSale();
      window.scrollTo(0, 0);
    } catch (err) {
      saleAsk = false; saleMsg = { text: err.message, bad: true };
      drawSale();
    }
  }

  // ── suppliers ───────────────────────────────────────────────────────
  async function showSuppliers() {
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const { suppliers, codes } = await api('/team/api/reports/suppliers');
      if (current !== 'suppliers') return;
      const body = suppliers.length ? `<div class="table-wrap panel flush"><table>
        <thead><tr><th scope="col">Supplier</th><th scope="col" class="r">Bills</th><th scope="col" class="r">Bought</th><th scope="col" class="r">Paid</th><th scope="col" class="r">Sent back</th><th scope="col" class="r">Sold</th><th scope="col">Sold so far</th><th scope="col" class="r">In stock</th><th scope="col" class="r">Missing</th><th scope="col" class="r">Sales</th><th scope="col" class="r">Margin</th></tr></thead>
        <tbody>${suppliers.map((s) => `<tr><td><button type="button" class="linkbtn" data-act="supplierPieces" data-name="${esc(s.name)}" aria-label="${esc(s.name)}'s pieces">${esc(s.name)}</button>${s.code ? ` <span class="muted small">${esc(s.code)}</span>` : ''}</td><td class="r">${num(s.bills)}</td><td class="r">${num(s.bought)}</td><td class="r">${inr(s.bought_cost_paise)}</td>
          <td class="r">${s.returned ? `${num(s.returned)} <span class="muted small">${inr(s.returned_cost_paise)}</span>` : '—'}</td>
          <td class="r">${num(s.sold)}</td><td>${bar(s.sold_pct)}</td><td class="r">${num(s.in_stock)}</td><td class="r">${s.missing ? num(s.missing) : '—'}</td>
          <td class="r">${inr(s.sales_paise)}</td><td class="r">${s.margin_pct === null ? '—' : `${inr(s.margin_paise)} <span class="muted small">${Math.round(s.margin_pct)}%</span>`}</td></tr>`).join('')}</tbody></table></div>
        ${note('Every bill added in the app. Sent back is the pieces returned to the supplier and what they cost. Margin is what the sold pieces brought in, less what they cost. Click a supplier to see their pieces.')}`
        : note('No supplier bills yet. They appear here once stock is added from a bill on the phone.');
      const codeRows = (codes || []).map((c) => `<form class="code-row" data-form="supCode" data-id="${c.id}">
          <label for="sup-code-${c.id}">${esc(c.name)}</label>
          <input id="sup-code-${c.id}" class="code-input" type="text" name="code" value="${esc(c.code)}" maxlength="4" autocomplete="off" spellcheck="false" placeholder="—">
          <button class="btn btn-small" type="submit">Save</button></form>`).join('');
      const codePanel = codeRows ? panel('sup-codes', 'Codes on the tags', `${note("Each tag shows its supplier's code in the top corner. Change one here: tags printed from now on carry the new code.")}
        <div class="code-grid">${codeRows}</div><p id="sup-code-msg" class="msg small" role="status"></p>`) : '';
      view.innerHTML = `<div class="dash-title"><h1>Suppliers</h1><span class="small muted">${count(suppliers.length, 'supplier')}</span></div>${body}${codePanel}`;
    } catch (err) {
      if (current === 'suppliers') view.innerHTML = problem(err.message, 'reloadView');
    }
  }

  // ── exhibitions ─────────────────────────────────────────────────────
  async function showExhibitions() {
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const { exhibitions } = await api('/team/api/reports/exhibitions');
      if (current !== 'exhibitions') return;
      const body = exhibitions.length ? `<div class="table-wrap panel flush"><table>
        <thead><tr><th scope="col">Exhibition</th><th scope="col">Dates</th><th scope="col" class="r">Taken</th><th scope="col" class="r">Sold</th><th scope="col" class="r">Still out</th><th scope="col" class="r">Missing</th><th scope="col" class="r">Sales</th><th scope="col" class="r">Cost of pieces</th><th scope="col" class="r">Stall fee</th><th scope="col" class="r">Left after fee</th><th scope="col" class="r">Sales per ₹1 of fee</th></tr></thead>
        <tbody>${exhibitions.map((e) => `<tr><td><a href="/master?phone#exhibition-${esc(e.id)}">${esc(e.name)}</a> <span class="status ${e.status === 'OPEN' ? 's-in_stock' : ''}">${e.status === 'OPEN' ? 'Open' : 'Closed'}</span></td>
          <td>${esc(range(e.start, e.end))}</td><td class="r">${num(e.taken)}</td><td class="r">${num(e.sold)}</td><td class="r">${e.still_out ? num(e.still_out) : '—'}</td>
          <td class="r">${e.missing_codes.length ? `<span class="bad-text" title="${esc(e.missing_codes.join(', '))}">${num(e.missing_codes.length)}</span>` : '—'}</td>
          <td class="r">${inr(e.sales_paise)}</td><td class="r">${minus(e.cost_paise)}</td><td class="r">${minus(e.stall_fee_paise)}</td>
          <td class="r"><strong class="${e.left_paise < 0 ? 'bad-text' : ''}">${inr(e.left_paise)}</strong></td>
          <td class="r">${e.stall_fee_paise ? '₹' + (e.sales_paise / e.stall_fee_paise).toFixed(2) : '—'}</td></tr>`).join('')}</tbody></table></div>
        ${note('Left after fee is sales less the cost of the pieces sold and the stall fee. Open a show to pack pieces, scan them back or close it. The latest 30 shows.')}`
        : note('No exhibitions yet.');
      view.innerHTML = `<div class="dash-title"><h1>Exhibitions</h1><a class="btn btn-small" href="/master?phone#exhibitions">Start an exhibition</a></div>${body}`;
    } catch (err) {
      if (current === 'exhibitions') view.innerHTML = problem(err.message, 'reloadView');
    }
  }

  // ── customers ───────────────────────────────────────────────────────
  async function showCustomers() {
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const data = await api('/team/api/reports/customers');
      if (current !== 'customers') return;
      const walkIn = data.no_number.bills ? ` · ${count(data.no_number.bills, 'bill')} without a number, ${inr(data.no_number.sales_paise)}` : '';
      const body = data.customers.length ? `<div class="table-wrap panel flush"><table>
        <thead><tr><th scope="col">Name</th><th scope="col">WhatsApp</th><th scope="col" class="r">Bills</th><th scope="col" class="r">Pieces</th><th scope="col" class="r">Spent</th><th scope="col">First bill</th><th scope="col">Last bill</th></tr></thead>
        <tbody>${data.customers.map((c) => `<tr><td>${c.name ? esc(c.name) : '<span class="muted">No name</span>'}</td><td><a href="https://wa.me/${esc(c.wa)}" target="_blank" rel="noopener" class="num">${esc(c.phone)}</a></td>
          <td class="r"><button type="button" class="linkbtn" data-act="customerBills" data-phone="${esc(c.phone)}" aria-label="Bills for ${esc(c.name || c.phone)}">${num(c.bills)}</button></td><td class="r">${num(c.pieces)}</td><td class="r">${inr(c.spent_paise)}</td>
          <td>${esc(dayYear(c.first))}</td><td>${esc(dayYear(c.last))}</td></tr>`).join('')}</tbody></table></div>
        ${note(`Click the number of bills to see them.${data.total > data.limit ? ` The ${num(data.limit)} who spent the most.` : ''}`)}`
        : note('No customers yet. Each sale with a WhatsApp number adds one here.');
      view.innerHTML = `<div class="dash-title"><h1>Customers</h1><span class="small muted">${count(data.total, 'customer')} with a WhatsApp number${walkIn}</span></div>${body}`;
    } catch (err) {
      if (current === 'customers') view.innerHTML = problem(err.message, 'reloadView');
    }
  }

  // ── website: who came to www.rangoli-boutique.com ───────────────────
  // Over the last 7, 30 or 90 India days. Counted on the server without
  // cookies; shop phones signed in to Team are left out.
  const SITE_DAYS = [7, 30, 90];
  const SITE_FOOT = "Counted without cookies. Shop phones signed in to Team aren't counted.";
  let siteDays = 30;
  const siteData = {}; // days → report
  let siteError = '';
  let siteSeq = 0;
  let siteListOpen = false; // "Day by day" stays open across redraws
  const weekDay = (iso) => day(iso, { weekday: 'short', day: 'numeric', month: 'short' });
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

  function showWebsite() {
    siteError = '';
    drawWebsite();
    loadWebsite(!!siteData[siteDays]);
  }

  async function loadWebsite(quiet) {
    const seq = ++siteSeq;
    const days = siteDays;
    try {
      siteData[days] = await api('/team/api/reports/website?days=' + days, null, quiet);
      if (seq !== siteSeq || current !== 'website') return;
      siteError = '';
      drawWebsite();
    } catch (err) {
      if (seq !== siteSeq || current !== 'website' || siteData[days]) return;
      siteError = err.message;
      drawWebsite();
    }
  }

  // Visitors per day as bars, oldest on the left; a mark under each day with
  // WhatsApp taps. "Day by day" is the same in words.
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
    const list = rows.slice().reverse().map((d) => `<tr><td>${esc(weekDay(d.day))}</td><td class="r">${num(d.visitors)}</td><td class="r">${d.whatsapp ? num(d.whatsapp) : '—'}</td></tr>`).join('');
    return panel('w-days', 'Visitors each day', `<figure class="daychart">
        <div role="img" aria-label="${esc(`Visitors each day, ${range(r.first_day, r.last_day)}. ${summary}`)}">
          <div class="daychart-top" aria-hidden="true">${esc(count(top, 'visitor'))}</div>
          <div class="daybars${dense}">${bars}</div>
          <div class="daymarks${dense}" aria-hidden="true">${marks}</div>
        </div>
        <div class="daychart-axis" aria-hidden="true"><span>${esc(day(r.first_day))}</span><span>${esc(day(r.last_day))}</span></div>
      </figure>
      <p class="small muted"><span class="wa-key">a day with WhatsApp taps</span> · ${esc(summary)} Point at a bar for its day.</p>
      <details class="daylist"${siteListOpen ? ' open' : ''}><summary class="small muted">Day by day</summary>
        <div class="table-wrap"><table class="dense"><thead><tr><th scope="col">Day</th><th scope="col" class="r">Visitors</th><th scope="col" class="r">WhatsApp taps</th></tr></thead>
        <tbody>${list}</tbody></table></div></details>`, ' wide');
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

  function drawWebsite() {
    const r = siteData[siteDays];
    const refocus = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.act === 'siteDays';
    const chooser = `<div class="segmented" role="group" aria-label="Days to show">${SITE_DAYS.map((n) => `<button type="button" data-act="siteDays" data-days="${n}" aria-pressed="${n === siteDays}">${n} days</button>`).join('')}</div>`;
    const sub = r ? `${esc(range(r.first_day, r.last_day))} · www.rangoli-boutique.com` : 'www.rangoli-boutique.com';
    const head = `<div class="dash-title with-pick"><span class="title-text"><h1>Website</h1><span class="small muted">${sub}</span></span>${chooser}</div>`;
    const foot = note(esc(SITE_FOOT));
    let body;
    if (!r) body = siteError ? problem(siteError, 'reloadSite') : '<p class="boot">Loading…</p>';
    else if (!r.visitors) body = `<div class="alert"><span class="bar"></span><span class="what"><strong>No visitors counted in these days yet</strong><span class="small">Visits to www.rangoli-boutique.com show here as they come in.</span></span></div>${foot}`;
    else {
      const prev = r.previous || {};
      const fromBill = typeof r.from_bill === 'number';
      const kpis = `<section class="kpis${fromBill ? ' five' : ''}" aria-label="These ${r.days} days at a glance">
        <div class="kpi kpi-main"><span class="kpi-label">Visitors</span><span class="kpi-value">${num(r.visitors)}</span><span class="kpi-sub">${esc(versus(r.visitors, prev.visitors, r.days))}</span></div>
        <div class="kpi"><span class="kpi-label">WhatsApp taps</span><span class="kpi-value">${num(r.whatsapp)}</span><span class="kpi-sub">${esc(versus(r.whatsapp, prev.whatsapp, r.days))}</span></div>
        ${fromBill ? `<div class="kpi"><span class="kpi-label">From the bill message</span><span class="kpi-value">${num(r.from_bill)}</span>
          <span class="kpi-sub">opened the website link in a bill</span><span class="kpi-sub">${esc(versus(r.from_bill, prev.from_bill, r.days))}</span></div>` : ''}
        <div class="kpi"><span class="kpi-label">Designs looked at</span><span class="kpi-value">${num(r.designs_seen)}</span><span class="kpi-sub">${esc(perVisitor(r.designs_seen, r.visitors))}</span></div>
        <div class="kpi"><span class="kpi-label">Pages opened</span><span class="kpi-value">${num(r.views)}</span><span class="kpi-sub">${esc(perVisitor(r.views, r.visitors))}</span></div>
      </section>`;
      const part = (id, title, list, key, extra = '') => panel(id, title, list && list.length ? siteShares(list, key) + extra : note('Nothing counted yet.'));
      const designs = (r.designs || []).length ? `<div class="table-wrap"><table class="dense">
          <thead><tr><th scope="col"><span class="sr-only">Photo</span></th><th scope="col">Code</th><th scope="col">Design</th><th scope="col" class="r">Seen</th><th scope="col" class="r">WhatsApp taps</th><th scope="col">On the website</th></tr></thead>
          <tbody>${r.designs.map((d) => `<tr><td class="thumb-cell">${photoSrc(d.img) ? `<img class="thumb" src="${esc(photoSrc(d.img))}" alt="" loading="lazy" decoding="async">` : '<span class="thumb" aria-hidden="true"></span>'}</td>
            <td class="code"><button type="button" class="linkbtn" data-act="designPieces" data-q="${esc(d.dress_id)}" aria-label="${esc(d.dress_id)}: see its pieces">${esc(d.dress_id)}</button></td>
            <td class="wrap">${esc(d.title)}</td><td class="r">${num(d.seen)}</td><td class="r">${d.whatsapp ? num(d.whatsapp) : '—'}</td>
            <td><a href="/d/${encodeURIComponent(d.dress_id)}" target="_blank" rel="noopener">See it<span class="sr-only"> (${esc(d.dress_id)} on the website)</span></a></td></tr>`).join('')}</tbody></table></div>
          ${note('Click a code to see its pieces in Inventory.')}`
        : note('No designs looked at in these days.');
      body = `${kpis}
        ${siteChart(r)}
        <div class="panels three">
          ${part('w-from', 'Where people came from', r.sources, 'visitors')}
          ${part('w-dev', 'Phone or laptop', r.devices, 'visitors')}
          ${part('w-picks', 'What shoppers picked first', r.picks, 'count', note('On the first screen of the website on a phone.'))}
        </div>
        ${panel('w-designs', 'Most looked-at designs', designs, ' wide')}
        ${foot}`;
    }
    view.innerHTML = head + body;
    if (refocus) {
      const b = view.querySelector(`[data-act="siteDays"][data-days="${siteDays}"]`);
      if (b) b.focus();
    }
  }

  // ── settings ────────────────────────────────────────────────────────
  // Face ID or Touch ID: the phones and laptops where it opens Master. The
  // browser remembers which one is its own (the same note as the phone's Master).
  const FACE = window.RangoliFaceID || { supported: () => false };
  const MINE = 'rs1:faceidMine'; // a passkey's id, or 'synced' (faceid.js)
  let faceKeys = [];
  let faceError = ''; // the list didn't load: the rest of Settings still works
  // Setting up: the owner password again ('password'), then a click that opens
  // Touch ID ('ready', with the server's options from faceid.js).
  let faceStep = '';
  let faceReady = null;
  const mineId = () => { try { return String(JSON.parse(localStorage.getItem(MINE))); } catch (e) { return ''; } };
  const facePost = (path, json) => api(path, json);

  function faceSetupBox() {
    const cancel = '<button class="btn btn-quiet btn-small" type="button" data-act="faceCancel">Cancel</button>';
    if (faceStep === 'password') {
      return `<form class="stack" data-form="faceStart">
        <label class="field"><span>Owner password, to set up Face ID or Touch ID</span><input type="password" name="password" autocomplete="current-password" required></label>
        <div class="row"><button class="btn btn-primary btn-small" type="submit">Continue</button>${cancel}</div></form>`;
    }
    if (faceStep === 'ready') {
      return `${note('Now click to turn on Face ID or Touch ID. The laptop asks for your finger or face once.')}
        <div class="row"><button class="btn btn-primary btn-small" data-act="faceSetup">Turn on Face ID or Touch ID</button>${cancel}</div>`;
    }
    return `<div class="row"><button class="btn btn-small" data-act="faceAsk">Set up Face ID or Touch ID on this laptop</button></div>
      ${note('Only on your own laptop: anyone who can unlock this laptop could then open Master.')}`;
  }

  function faceIdPanel() {
    if (faceError) return problem(faceError, 'reloadView');
    const me = mineId();
    const rows = faceKeys.map((k) => `<div class="spread"><span class="what"><strong>${esc(k.name)}${String(k.id) === me ? ' · this laptop' : ''}</strong>
      <span class="small muted">Set up ${esc(istDay(k.created_at))} · ${k.last_used_at ? 'last used ' + esc(istDay(k.last_used_at)) : 'not used yet'}</span></span>
      <button class="btn btn-small btn-quiet" data-act="faceRemove" data-id="${k.id}">Remove</button></div>`).join('');
    // 'synced': this laptop has one of them (from iCloud Keychain, say), not knowing which.
    const synced = me === 'synced' && faceKeys.length > 0;
    const here = synced || faceKeys.some((k) => String(k.id) === me);
    return `${rows ? `<div class="rows">${rows}</div>` : note('Not set up on any phone or laptop yet.')}
      ${synced ? note('This laptop has Face ID or Touch ID for Master already, through iCloud Keychain.') : ''}
      ${FACE.supported() && !here ? faceSetupBox() : ''}
      <p id="faceid-msg" class="msg small" role="status"></p>
      ${note('Face ID only opens Master. Changing the owner password turns Face ID off everywhere.')}`;
  }

  function paintFaceIds(message, bad) {
    const box = document.getElementById('faceid-box');
    if (box) box.innerHTML = faceIdPanel();
    if (message) flash('faceid-msg', message, bad);
  }

  function setFaceStep(step, message, bad) {
    faceStep = step;
    if (step !== 'ready') faceReady = null;
    paintFaceIds(message, bad);
    const input = step === 'password' && document.querySelector('#faceid-box input[name="password"]');
    if (input) input.focus();
  }

  async function startFaceId(form) {
    form.querySelector('button[type="submit"]').disabled = true;
    try {
      faceReady = await FACE.setupStart(facePost, form.password.value);
      setFaceStep('ready');
    } catch (err) {
      setFaceStep('password', err.message, true);
    }
  }

  async function setupFaceId(button) {
    if (!FACE.fresh(faceReady)) { setFaceStep('password', 'That took too long. Type the owner password again.', true); return; }
    button.disabled = true;
    try {
      const key = await FACE.setup(facePost, faceReady);
      try { localStorage.setItem(MINE, JSON.stringify(key.id)); } catch (e) { /* private mode */ }
      faceKeys = faceKeys.concat(key);
      setFaceStep('', 'Set up. Next time, unlock Master with Face ID or Touch ID.');
    } catch (err) {
      if (FACE.cancelled(err)) button.disabled = false; // closed the sheet: click again to retry
      else if (FACE.already(err)) {
        try { localStorage.setItem(MINE, JSON.stringify('synced')); } catch (e) { /* private mode */ }
        setFaceStep('', 'This laptop has it already, perhaps through iCloud Keychain.');
      }
      else setFaceStep('', err instanceof DOMException ? 'Face ID or Touch ID could not be set up on this laptop.' : err.message, true);
    }
  }

  async function removeFaceId(id) {
    try {
      faceKeys = (await api(`/team/api/owner/passkeys/${encodeURIComponent(id)}`, null, false, 'DELETE')).passkeys;
      // 'synced' may have been the one removed: forget it, and a setup will find out again.
      if ([id, 'synced'].includes(mineId())) { try { localStorage.removeItem(MINE); } catch (e) { /* private mode */ } }
      paintFaceIds('Removed.');
    } catch (err) {
      paintFaceIds(err.message, true);
    }
  }

  async function showSettings() {
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      // A Face ID list that won't load shows its own problem, not instead of Settings.
      const [shop, keys] = await Promise.all([
        api('/team/api/shop'), api('/team/api/owner/passkeys').catch((err) => ({ passkeys: [], error: err.message })),
      ]);
      faceKeys = keys.passkeys;
      faceError = keys.error || '';
      faceStep = '';
      faceReady = null;
      if (current !== 'settings') return;
      view.innerHTML = `<div class="dash-title"><h1>Settings</h1></div>
        <div class="panels two">
          ${panel('set-bill', "On the customer's bill", `<form class="stack" data-form="shop">
            <label class="field"><span>Shop name</span><input type="text" name="name" value="${esc(shop.name || 'Rangoli Boutique')}"></label>
            <label class="field"><span>Address</span><input type="text" name="address" value="${esc(shop.address || '')}"></label>
            <label class="field"><span>Phone</span><input type="tel" name="phone" value="${esc(shop.phone || '')}"></label>
            <div class="row"><button class="btn btn-primary btn-small" type="submit">Save shop details</button><p id="shop-msg" class="msg small" role="status"></p></div></form>`)}
          ${panel('set-apps', 'Two addresses', `<p class="small"><strong>www.rangoli-boutique.com/master</strong> is Master: this page on a laptop, the tiles on a phone. Both ask for the owner password.</p>
            <p class="small"><strong>www.rangoli-boutique.com/team</strong> is Purchase and Sale, for everyone in the shop. It never shows Master.</p>
            <div class="row"><a class="btn btn-small" href="/team">Open Purchase and Sale</a>
              <form method="post" action="/team/logout"><button class="btn btn-small btn-quiet" type="submit">Sign out of this laptop</button></form></div>`)}
          ${panel('set-faceid', 'Face ID or Touch ID', `<div id="faceid-box" class="stack">${faceIdPanel()}</div>`)}
        </div>`;
    } catch (err) {
      if (current === 'settings') view.innerHTML = problem(err.message, 'reloadView');
    }
  }

  async function saveSupplierCode(form) {
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const { supplier } = await api(`/team/api/suppliers/${form.dataset.id}/code`, { code: form.elements.code.value });
      form.elements.code.value = supplier.code;
      flash('sup-code-msg', `${supplier.name}: tags now say ${supplier.code}.`);
    } catch (err) {
      flash('sup-code-msg', err.message, true);
    }
    button.disabled = false;
  }

  async function saveShop(form) {
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      await api('/team/api/shop', Object.fromEntries(new FormData(form)));
      flash('shop-msg', 'Saved. New bills show these details.');
    } catch (err) {
      flash('shop-msg', err.message, true);
    }
    button.disabled = false;
  }

  // ── routing ─────────────────────────────────────────────────────────
  // Same names as the phone's Master: #inventory, #piece-D-1001-1, #suppliers,
  // #customers, #exhibitions, #stats, #bill-12, #website, #settings.
  const VIEWS = { inventory: showPieces, suppliers: showSuppliers, customers: showCustomers, exhibitions: showExhibitions, stats: showStats, website: showWebsite, settings: showSettings };
  const TITLES = { inventory: 'Inventory', suppliers: 'Suppliers', customers: 'Customers', exhibitions: 'Exhibitions', stats: 'Business stats', website: 'Website', settings: 'Settings' };
  const OLD = { overview: 'stats', pieces: 'inventory', sales: 'stats', master: 'stats' }; // earlier addresses
  let current = null;

  function route() {
    let raw = location.hash.slice(1);
    if (OLD[raw]) { raw = OLD[raw]; history.replaceState(null, '', '#' + raw); }
    const pieceCode = (/^piece-([A-Za-z0-9-]+)$/.exec(raw) || [])[1];
    const billId = (/^bill-(\d+)$/.exec(raw) || [])[1];
    const name = pieceCode ? 'inventory' : billId ? 'stats' : (VIEWS[raw] ? raw : 'stats');
    current = name;
    nav.querySelectorAll('a').forEach((a) => {
      if (a.dataset.view === name) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
    monthSel.hidden = monthLabel.hidden = name !== 'stats' || !!billId;
    document.title = `${TITLES[name]} · Rangoli Master`;
    piece = null; sale = null;
    if (pieceCode) loadPiece(pieceCode);
    else if (billId) loadSale(billId);
    else VIEWS[name]();
  }

  window.addEventListener('hashchange', () => { route(); window.scrollTo(0, 0); });
  monthSel.addEventListener('change', () => { month = monthSel.value; editingCosts = false; loadOverview(); });

  view.addEventListener('click', (event) => {
    const button = event.target.closest('[data-act]');
    if (!button) return;
    const act = button.dataset.act;
    if (act === 'editCosts') { editingCosts = true; drawOverview(); }
    else if (act === 'cancelCosts') { editingCosts = false; drawOverview(); }
    else if (act === 'reloadOverview') loadOverview();
    else if (act === 'reloadPieces') loadPieces();
    else if (act === 'reloadView') route();
    else if (act === 'faceAsk') setFaceStep('password');
    else if (act === 'faceCancel') setFaceStep('');
    else if (act === 'faceSetup') setupFaceId(button);
    else if (act === 'faceRemove') { button.disabled = true; removeFaceId(button.dataset.id); }
    else if (act === 'openPiece') openPiece(button.dataset.code);
    else if (act === 'closePiece') { piece = null; location.hash = '#inventory'; }
    else if (act === 'removeAsk') { pieceAsk = true; drawPiece(); }
    else if (act === 'removeNo') { pieceAsk = false; drawPiece(); }
    else if (act === 'removePiece') { button.disabled = true; removePiece(); }
    else if (act === 'reprint') { button.disabled = true; postPiece({ reprint_tag: true }, null, 'pc-tag-msg'); }
    else if (act === 'webOn') { button.disabled = true; setWebsite(true); }
    else if (act === 'webOff') { button.disabled = true; setWebsite(false); }
    else if (act === 'openSale') openSale(button.dataset.id);
    else if (act === 'supplierPieces') { Object.assign(filters, { q: button.dataset.name, status: '', place: '' }); location.hash = '#inventory'; }
    else if (act === 'customerBills') { salesQ = button.dataset.phone; toBills = true; location.hash = '#stats'; }
    else if (act === 'closeSale') { sale = null; location.hash = '#stats'; }
    else if (act === 'reloadSales') loadSales();
    else if (act === 'reloadSite') { siteError = ''; drawWebsite(); loadWebsite(); }
    else if (act === 'siteDays') {
      const days = parseInt(button.dataset.days, 10);
      if (!SITE_DAYS.includes(days) || days === siteDays) return;
      siteDays = days; siteError = '';
      drawWebsite();
      loadWebsite();
    }
    else if (act === 'designPieces') { Object.assign(filters, { q: button.dataset.q, status: '', place: '' }); location.hash = '#inventory'; }
    else if (act === 'cancelAsk') { saleAsk = true; drawSale(); }
    else if (act === 'cancelNo') { saleAsk = false; drawSale(); }
    else if (act === 'cancelSale') { button.disabled = true; cancelSale(); }
    else if (act === 'moreAdd') {
      addSlots++;
      const holder = document.getElementById('sl-adds');
      holder.insertAdjacentHTML('beforeend', `<input type="text" name="add" class="add-code" autocomplete="off" autocapitalize="characters" placeholder="Tag code" aria-label="Piece to add, tag code ${addSlots}">`);
      holder.lastElementChild.focus();
    }
  });

  view.addEventListener('submit', (event) => {
    const form = event.target;
    if (!form.dataset.form) return; // signing out is a real form post
    event.preventDefault();
    if (form.dataset.form === 'costs') saveCosts(form);
    else if (form.dataset.form === 'piece') savePiece(form);
    else if (form.dataset.form === 'words') postPiece({ description: form.description.value }, form, 'pc-words-msg');
    else if (form.dataset.form === 'sale') saveSale(form);
    else if (form.dataset.form === 'shop') saveShop(form);
    else if (form.dataset.form === 'supCode') saveSupplierCode(form);
    else if (form.dataset.form === 'faceStart') startFaceId(form);
  });

  // A whole row is clickable; the code button inside it is what the keyboard reaches.
  view.addEventListener('click', (event) => {
    if (event.target.closest('button, a, input, select, label')) return;
    const row = event.target.closest('tr[data-open], tr[data-open-sale]');
    if (!row) return;
    if (row.dataset.open) openPiece(row.dataset.open);
    else openSale(row.dataset.openSale);
  });

  view.addEventListener('change', (event) => {
    if (event.target.id === 'pc-photo') uploadPhoto(event.target);
  });

  // Keep "Day by day" open when the website's figures redraw.
  view.addEventListener('toggle', (event) => {
    if (event.target.classList && event.target.classList.contains('daylist')) siteListOpen = event.target.open;
  }, true);

  // A design's photo that no longer loads (taken off the website, say) leaves an empty frame.
  view.addEventListener('error', (event) => {
    const img = event.target;
    if (img && img.tagName === 'IMG' && img.classList.contains('thumb')) {
      const blank = document.createElement('span');
      blank.className = 'thumb';
      blank.setAttribute('aria-hidden', 'true');
      img.replaceWith(blank);
    }
  }, true);

  view.addEventListener('input', (event) => {
    const sales = event.target.closest('[data-form="sales"]');
    if (sales) {
      salesQ = sales.q.value;
      clearTimeout(salesTimer);
      salesTimer = setTimeout(loadSales, 250);
      return;
    }
    const form = event.target.closest('[data-form="pieces"]');
    if (!form) return;
    filters.q = form.q.value;
    filters.status = form.status.value;
    filters.place = form.place.value;
    clearTimeout(piecesTimer);
    piecesTimer = setTimeout(loadPieces, event.target.name === 'q' ? 250 : 0);
  });

  // Keep this month's figures fresh while the page is open.
  setInterval(() => {
    if (document.visibilityState === 'visible' && current === 'stats' && !sale && !editingCosts && report && report.is_current) loadOverview(true);
  }, 60000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && current === 'stats' && !sale && !editingCosts && report) loadOverview(true);
    if (document.visibilityState === 'visible' && current === 'website' && siteData[siteDays]) loadWebsite(true);
  });

  // Lock stays in Master (Team is the shop's own app).
  document.getElementById('lock').addEventListener('click', async () => {
    try { await api('/team/api/owner/lock', {}); } catch (e) { /* locked either way */ }
    location.href = lockScreen();
  });

  route();
})();
