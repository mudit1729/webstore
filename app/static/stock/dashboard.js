/* Rangoli Stock owner's dashboard: runs on the shop laptop. A month's profit
 * and GST, where the sales came from, suppliers, slow stock and customers,
 * all read from the same database as the phone app. */
(() => {
  'use strict';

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
  const pct = (part, whole) => (whole ? Math.round((part * 100) / whole) : 0);
  const asDate = (iso) => { const [y, m, d] = String(iso).split('-').map(Number); return new Date(y, m - 1, d); };
  const day = (iso, opts = { day: 'numeric', month: 'short' }) => (iso ? asDate(iso).toLocaleDateString('en-IN', opts) : '');
  const dayYear = (iso) => day(iso, { day: 'numeric', month: 'short', year: 'numeric' });
  const range = (start, end) => {
    if (!start) return '';
    if (!end || end === start) return day(start);
    const a = asDate(start), b = asDate(end);
    if (a.getMonth() === b.getMonth() && a.getFullYear() === b.getFullYear()) return `${a.getDate()}–${day(end)}`;
    return `${day(start)} – ${day(end)}`;
  };
  const clock = () => new Date().toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit' });
  const STATUS = { IN_STOCK: 'In stock', SOLD: 'Sold', MISSING: 'Missing' };

  // background: a refresh nobody asked for, which doesn't keep Master unlocked.
  async function api(path, body, background) {
    const headers = body ? { 'X-Stock-App': '1', 'Content-Type': 'application/json' } : {};
    if (background) headers['X-Stock-Background'] = '1';
    const res = await fetch(path, {
      method: body ? 'POST' : 'GET',
      headers,
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
      cache: 'no-store',
    });
    if (res.status === 401) {
      location.href = '/stock/login?next=' + encodeURIComponent('/stock/dashboard' + location.hash);
      throw new Error('Signed out');
    }
    if (res.status === 403) {
      location.href = '/stock/unlock?next=/stock/dashboard';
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
    if (!quiet) view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const fresh = await api('/stock/api/reports/month' + (month ? '?month=' + encodeURIComponent(month) : ''), null, quiet);
      if (seq !== overviewSeq) return;
      report = fresh;
      month = report.month;
      if (current === 'overview') drawOverview();
    } catch (err) {
      if (seq === overviewSeq && !quiet && current === 'overview') view.innerHTML = problem(err.message, 'reloadOverview');
    }
  }

  function fillMonths(r) {
    monthSel.innerHTML = r.months.map((m) => `<option value="${esc(m.key)}"${m.key === r.month ? ' selected' : ''}>${esc(m.label)}</option>`).join('');
  }

  function drawOverview() {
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
          ? `after GST, stock and costs${r.sales_paise && r.profit_paise > 0 ? ` · ${(r.profit_paise * 100 / r.sales_paise).toFixed(1)}% of sales` : ''}`
          : `before ${costsMissing.join(' and ')} costs, which are not added yet`}</span></div>
      <div class="kpi"><span class="kpi-label">Sales, with GST</span><span class="kpi-value">${inr(r.sales_paise)}</span>
        <span class="kpi-sub">${count(r.pieces_sold, 'piece')} sold on ${count(r.bills, 'bill')}${r.exchanges ? ` · ${count(r.exchanges, 'exchange')}` : ''}</span></div>
      <div class="kpi"><span class="kpi-label">Stock at cost, ${esc(endLabel)}</span><span class="kpi-value">${inr(end.cost_paise)}</span>
        <span class="kpi-sub">${count(end.pieces, 'piece')}${r.stock_start.pieces || change ? ` · ${change >= 0 ? 'up' : 'down'} ${inr(Math.abs(change))} since ${esc(day(r.first_day))}` : ''}</span></div>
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
        ${row('Sales, with GST', inr(r.sales_paise))}
        ${row('GST on those sales', minus(r.gst_paise))}
        ${row(`Cost of the ${count(r.pieces_sold, 'piece')}`, minus(r.cost_paise))}
        ${row('Margin on pieces', inr(r.margin_paise), ' sub')}
        ${row('Exhibition stall fees', minus(r.stall_fees_paise))}
        ${row('Staff and tailoring', costValue(r.costs.staff))}
        ${row('Rent, electricity, other', costValue(r.costs.rent))}
        ${row('Profit', inr(r.profit_paise), ' total')}
      </dl>${costsForm}`);

    const low = r.by_rate.find((x) => x.rate === 5) || { sales_paise: 0, gst_paise: 0 };
    const high = r.by_rate.find((x) => x.rate === 18) || { sales_paise: 0, gst_paise: 0 };
    const lowPct = pct(low.sales_paise, r.sales_paise);
    const g = r.gst;
    const csv = (kind) => `/stock/reports/${kind}-${esc(r.month)}.csv`;
    const gstPanel = panel('gst', `GST for ${esc(short)}`, `
      ${r.sales_paise ? `<div class="split" role="img" aria-label="Sales split: ${lowPct}% from pieces at 5% GST, ${100 - lowPct}% from pieces at 18% GST">
        <span class="split-low" style="width:${lowPct}%"></span><span class="split-high" style="width:${100 - lowPct}%"></span></div>` : ''}
      <div class="legend small"><span><i class="key key-low"></i>₹2,500 or less, 5%: ${inr(low.sales_paise)}</span><span><i class="key key-high"></i>Above ₹2,500, 18%: ${inr(high.sales_paise)}</span></div>
      <dl class="dl">
        ${row('GST on sales', inr(g.on_sales_paise))}
        ${row(`Credit from ${count(g.bills, 'supplier bill')}`, minus(g.credit_paise))}
        ${g.net_paise >= 0
          ? row(`To pay by ${esc(day(g.due))}`, inr(g.net_paise), ' total')
          : row('Credit left over', inr(-g.net_paise), ' total')}
      </dl>
      ${note(`Monthly GSTR-3B is due by ${esc(dayYear(g.due))}. If you file quarterly, check the date with your accountant. Credit counts only supplier bills added in the app.`)}
      <div class="row"><a class="btn btn-small" href="${csv('sales')}" download>Sales for the accountant (CSV)</a><a class="btn btn-small" href="${csv('purchases')}" download>Purchase bills (CSV)</a></div>`);

    const oldest = r.oldest.length
      ? `<div class="rows">${r.oldest.map((p) => `<div class="spread"><span class="what"><span><b class="code">${esc(p.code)}</b> ${esc(p.title)}${p.size ? ` · ${esc(p.size)}` : ''}</span>
          <span class="small muted">${p.supplier ? esc(p.supplier) + ' · ' : ''}cost ${inr(p.cost_paise)}</span></span><span class="price">${count(p.days, 'day')}</span></div>`).join('')}</div>
        ${note('Take these to the next exhibition or mark them down.')}`
      : note('Nothing in stock yet.');
    const oldPanel = panel('slow', 'Oldest unsold pieces', oldest);

    const sup = r.suppliers.length
      ? `<div class="table-wrap"><table><thead><tr><th scope="col">Supplier</th><th scope="col" class="r">Bought</th><th scope="col" class="r">Sold</th><th scope="col">Sold so far</th><th scope="col" class="r">Margin</th></tr></thead>
        <tbody>${r.suppliers.map((s) => `<tr><td>${esc(s.name)}</td><td class="r">${num(s.bought)}</td><td class="r">${num(s.sold)}</td><td>${bar(s.sold_pct)}</td><td class="r">${s.margin_pct === null ? '—' : Math.round(s.margin_pct) + '%'}</td></tr>`).join('')}</tbody></table></div>
        <p class="small muted">Every bill added in the app. Margin is after GST, on the pieces sold. <a href="#suppliers">All suppliers</a></p>`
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

    view.innerHTML = `
      <div class="dash-title"><h1>${esc(r.label)}</h1>
        <span class="small muted">${esc(placesText)} · ${r.is_current ? `so far this month, updated ${esc(clock())}` : `${esc(day(r.first_day))} to ${esc(day(r.last_day))}`}</span></div>
      ${empty ? '<div class="alert"><span class="bar"></span><span class="what"><strong>Nothing recorded yet</strong><span class="small">Sales, stock and supplier bills from the phone app appear here as soon as they are saved.</span></span></div>' : ''}
      ${kpis}
      <div class="panels three">${profitPanel}${gstPanel}${oldPanel}</div>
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
      report = await api('/stock/api/reports/costs', {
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
    view.innerHTML = `<div class="dash-title"><h1>Pieces</h1><span class="small muted" id="pieces-sum"></span></div>
      <form class="filters" data-form="pieces" role="search">
        <label class="field grow"><span>Search</span><input type="search" name="q" placeholder="Code, name, supplier or size" value="${esc(filters.q)}" autocomplete="off"></label>
        <label class="field"><span>Status</span><select name="status">
          ${[['IN_STOCK', 'In stock'], ['SOLD', 'Sold'], ['MISSING', 'Missing'], ['', 'All']].map(([v, l]) => `<option value="${v}"${filters.status === v ? ' selected' : ''}>${l}</option>`).join('')}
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
      const data = await api('/stock/api/reports/pieces?' + qs);
      if (seq !== piecesSeq || current !== 'pieces') return;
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
        <tbody>${data.pieces.map((p) => `<tr><td class="code">${esc(p.code)}</td><td class="wrap">${esc(p.title)}</td><td>${esc(p.size)}</td><td>${esc(p.supplier)}</td>
          <td class="r">${inr(p.cost_paise)}</td><td class="r">${inr(p.price_paise)}</td>
          <td><span class="status s-${esc(p.status.toLowerCase())}">${esc(STATUS[p.status] || p.status)}</span>${p.sold ? ` <span class="small muted">${esc(day(p.sold))}</span>` : ''}</td>
          <td>${esc(p.place)}</td><td>${esc(dayYear(p.received))}</td><td class="r">${p.days == null ? '' : num(p.days)}</td></tr>`).join('')}</tbody></table></div>
        ${data.total > data.limit ? note(`Showing the newest ${num(data.limit)} of ${num(data.total)}. Search to narrow the list.`) : ''}`;
    } catch (err) {
      if (seq === piecesSeq) out.innerHTML = problem(err.message, 'reloadPieces');
    }
  }

  // ── suppliers ───────────────────────────────────────────────────────
  async function showSuppliers() {
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const { suppliers } = await api('/stock/api/reports/suppliers');
      if (current !== 'suppliers') return;
      const body = suppliers.length ? `<div class="table-wrap panel flush"><table>
        <thead><tr><th scope="col">Supplier</th><th scope="col" class="r">Bills</th><th scope="col" class="r">Bought</th><th scope="col" class="r">Paid, before GST</th><th scope="col" class="r">Sold</th><th scope="col">Sold so far</th><th scope="col" class="r">In stock</th><th scope="col" class="r">Missing</th><th scope="col" class="r">Sales, with GST</th><th scope="col" class="r">Margin</th></tr></thead>
        <tbody>${suppliers.map((s) => `<tr><td>${esc(s.name)}</td><td class="r">${num(s.bills)}</td><td class="r">${num(s.bought)}</td><td class="r">${inr(s.bought_cost_paise)}</td>
          <td class="r">${num(s.sold)}</td><td>${bar(s.sold_pct)}</td><td class="r">${num(s.in_stock)}</td><td class="r">${s.missing ? num(s.missing) : '—'}</td>
          <td class="r">${inr(s.sales_paise)}</td><td class="r">${s.margin_pct === null ? '—' : `${inr(s.margin_paise)} <span class="muted small">${Math.round(s.margin_pct)}%</span>`}</td></tr>`).join('')}</tbody></table></div>
        ${note('Every bill added in the app. Margin is what the sold pieces brought in after GST, less what they cost.')}`
        : note('No supplier bills yet. They appear here once stock is added from a bill on the phone.');
      view.innerHTML = `<div class="dash-title"><h1>Suppliers</h1><span class="small muted">${count(suppliers.length, 'supplier')}</span></div>${body}`;
    } catch (err) {
      if (current === 'suppliers') view.innerHTML = problem(err.message, 'reloadView');
    }
  }

  // ── exhibitions ─────────────────────────────────────────────────────
  async function showExhibitions() {
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const { exhibitions } = await api('/stock/api/reports/exhibitions');
      if (current !== 'exhibitions') return;
      const body = exhibitions.length ? `<div class="table-wrap panel flush"><table>
        <thead><tr><th scope="col">Exhibition</th><th scope="col">Dates</th><th scope="col" class="r">Taken</th><th scope="col" class="r">Sold</th><th scope="col" class="r">Still out</th><th scope="col" class="r">Missing</th><th scope="col" class="r">Sales</th><th scope="col" class="r">Cost of pieces</th><th scope="col" class="r">Stall fee</th><th scope="col" class="r">Left after fee</th><th scope="col" class="r">Sales per ₹1 of fee</th></tr></thead>
        <tbody>${exhibitions.map((e) => `<tr><td>${esc(e.name)} <span class="status ${e.status === 'OPEN' ? 's-in_stock' : ''}">${e.status === 'OPEN' ? 'Open' : 'Closed'}</span></td>
          <td>${esc(range(e.start, e.end))}</td><td class="r">${num(e.taken)}</td><td class="r">${num(e.sold)}</td><td class="r">${e.still_out ? num(e.still_out) : '—'}</td>
          <td class="r">${e.missing_codes.length ? `<span class="bad-text" title="${esc(e.missing_codes.join(', '))}">${num(e.missing_codes.length)}</span>` : '—'}</td>
          <td class="r">${inr(e.sales_paise)}</td><td class="r">${minus(e.cost_paise)}</td><td class="r">${minus(e.stall_fee_paise)}</td>
          <td class="r"><strong class="${e.left_paise < 0 ? 'bad-text' : ''}">${inr(e.left_paise)}</strong></td>
          <td class="r">${e.stall_fee_paise ? '₹' + (e.sales_paise / e.stall_fee_paise).toFixed(2) : '—'}</td></tr>`).join('')}</tbody></table></div>
        ${note('Left after fee is sales less the cost of the pieces sold and the stall fee, before GST. The latest 30 shows.')}`
        : note('No exhibitions yet. Start one from Exhibition on the phone.');
      view.innerHTML = `<div class="dash-title"><h1>Exhibitions</h1></div>${body}`;
    } catch (err) {
      if (current === 'exhibitions') view.innerHTML = problem(err.message, 'reloadView');
    }
  }

  // ── customers ───────────────────────────────────────────────────────
  async function showCustomers() {
    view.innerHTML = '<p class="boot">Loading…</p>';
    try {
      const data = await api('/stock/api/reports/customers');
      if (current !== 'customers') return;
      const walkIn = data.no_number.bills ? ` · ${count(data.no_number.bills, 'bill')} without a number, ${inr(data.no_number.sales_paise)}` : '';
      const body = data.customers.length ? `<div class="table-wrap panel flush"><table>
        <thead><tr><th scope="col">Name</th><th scope="col">WhatsApp</th><th scope="col" class="r">Bills</th><th scope="col" class="r">Pieces</th><th scope="col" class="r">Spent</th><th scope="col">First bill</th><th scope="col">Last bill</th></tr></thead>
        <tbody>${data.customers.map((c) => `<tr><td>${c.name ? esc(c.name) : '<span class="muted">No name</span>'}</td><td><a href="https://wa.me/${esc(c.wa)}" target="_blank" rel="noopener" class="num">${esc(c.phone)}</a></td>
          <td class="r">${num(c.bills)}</td><td class="r">${num(c.pieces)}</td><td class="r">${inr(c.spent_paise)}</td>
          <td>${esc(dayYear(c.first))}</td><td>${esc(dayYear(c.last))}</td></tr>`).join('')}</tbody></table></div>
        ${data.total > data.limit ? note(`The ${num(data.limit)} who spent the most.`) : ''}`
        : note('No customers yet. Each sale with a WhatsApp number adds one here.');
      view.innerHTML = `<div class="dash-title"><h1>Customers</h1><span class="small muted">${count(data.total, 'customer')} with a WhatsApp number${walkIn}</span></div>${body}`;
    } catch (err) {
      if (current === 'customers') view.innerHTML = problem(err.message, 'reloadView');
    }
  }

  // ── routing ─────────────────────────────────────────────────────────
  const VIEWS = { overview: () => (report ? (drawOverview(), loadOverview(true)) : loadOverview()), pieces: showPieces, suppliers: showSuppliers, exhibitions: showExhibitions, customers: showCustomers };
  const TITLES = { overview: 'Overview', pieces: 'Pieces', suppliers: 'Suppliers', exhibitions: 'Exhibitions', customers: 'Customers' };
  let current = null;

  function route() {
    const name = VIEWS[location.hash.slice(1)] ? location.hash.slice(1) : 'overview';
    current = name;
    nav.querySelectorAll('a').forEach((a) => {
      if (a.dataset.view === name) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
    monthSel.hidden = monthLabel.hidden = name !== 'overview';
    document.title = `${TITLES[name]} · Rangoli Stock`;
    VIEWS[name]();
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
  });

  view.addEventListener('submit', (event) => {
    const form = event.target;
    event.preventDefault();
    if (form.dataset.form === 'costs') saveCosts(form);
  });

  view.addEventListener('input', (event) => {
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
    if (document.visibilityState === 'visible' && current === 'overview' && !editingCosts && report && report.is_current) loadOverview(true);
  }, 60000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && current === 'overview' && !editingCosts && report) loadOverview(true);
  });

  document.getElementById('lock').addEventListener('click', async () => {
    try { await api('/stock/api/owner/lock', {}); } catch (e) { /* locked either way */ }
    location.href = '/stock';
  });

  route();
})();
