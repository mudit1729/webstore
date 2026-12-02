/* Rangoli Stock print station: runs on the shop laptop next to the label
 * printer. It checks for tags sent from the phone and prints them on
 * 50 × 25 mm labels through the browser's print window. */
(() => {
  'use strict';

  const queueEl = document.getElementById('queue');
  const statusEl = document.getElementById('status');
  const sheet = document.getElementById('sheet');
  const auto = document.getElementById('auto');
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ESC[c]);
  const time = (d) => new Date(d).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit' });

  try { auto.checked = localStorage.getItem('rs1:autoPrint') === '1'; } catch (e) { /* no storage */ }
  auto.addEventListener('change', () => {
    try { localStorage.setItem('rs1:autoPrint', auto.checked ? '1' : '0'); } catch (e) { /* no storage */ }
    if (auto.checked) poll();
  });

  let jobs = [];
  let printing = false;
  let askDone = null; // job id waiting for "did it print?"
  const sent = new Set(); // jobs this page has already sent to the printer: never print them again by themselves
  const drawFailed = new Set(); // jobs whose tags could not be drawn: left for a person to press Print

  async function api(path, method = 'GET') {
    const res = await fetch(path, { method, headers: { 'X-Stock-App': '1', 'Content-Type': 'application/json' }, body: method === 'POST' ? '{}' : undefined, credentials: 'same-origin', cache: 'no-store' });
    if (res.status === 401) { location.href = '/stock/login?next=/stock/print'; throw new Error('signed out'); }
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    return res.json();
  }

  function setStatus(ok, text) {
    statusEl.className = 'chip' + (ok ? '' : ' error');
    statusEl.innerHTML = `<span class="dot"></span>${esc(text)}`;
  }

  function draw() {
    if (!jobs.length) {
      queueEl.innerHTML = '<p class="muted">Nothing waiting. Tags sent from the phone show up here within a few seconds.</p>';
      return;
    }
    queueEl.innerHTML = jobs.map((job) => {
      const labels = job.labels.slice(0, 12).map((l) => `<img src="/stock/tag/${encodeURIComponent(l.code)}.svg" alt="${esc(l.code)}" loading="lazy">`).join('');
      const more = job.labels.length > 12 ? `<span class="muted small">and ${job.labels.length - 12} more</span>` : '';
      const ask = askDone === job.id
        ? `<div class="confirm"><strong>Did all ${job.labels.length} tags print?</strong>
            <div class="row"><button class="btn btn-primary btn-small" data-done="${job.id}">Yes, all printed</button>
            <button class="btn btn-small" data-print="${job.id}">Print again</button></div></div>`
        : `<div class="row"><button class="btn btn-primary" data-print="${job.id}">Print ${job.labels.length} tags</button>
            <button class="btn btn-quiet" data-done="${job.id}">Mark as printed</button></div>`;
      return `<article class="card job"><div class="spread"><strong>${job.labels.length} tags</strong><span class="muted small">sent ${esc(time(job.created_at))}</span></div>
        <div class="job-tags">${labels}${more}</div>${ask}</article>`;
    }).join('');
  }

  async function printJob(job) {
    if (printing) return;
    printing = true;
    try {
      const svgs = await Promise.all(job.labels.map((l) => fetch(`/stock/tag/${encodeURIComponent(l.code)}.svg`, { credentials: 'same-origin' }).then((r) => {
        if (!r.ok) throw new Error(`Tag ${l.code} could not be drawn.`);
        return r.text();
      })));
      sheet.innerHTML = svgs.map((svg) => `<div class="tag">${svg}</div>`).join('');
      await new Promise((resolve) => setTimeout(resolve, 50)); // a timer, not requestAnimationFrame: that never runs in a hidden tab
      window.print(); // blocks until the print window closes
      sent.add(job.id);
      if (auto.checked) {
        await markDone(job.id);
      } else {
        askDone = job.id;
        draw();
      }
    } catch (e) {
      if (!sent.has(job.id)) drawFailed.add(job.id);
      setStatus(false, e.message);
    } finally {
      sheet.innerHTML = '';
      printing = false;
    }
  }

  async function markDone(id) {
    await api(`/stock/api/print-jobs/${id}/done`, 'POST');
    askDone = null;
    jobs = jobs.filter((j) => j.id !== id);
    draw();
  }

  async function poll() {
    if (printing) return;
    try {
      const data = await api('/stock/api/print-jobs');
      jobs = data.jobs;
      setStatus(true, `Ready · checked ${time(Date.now())}`);
      draw();
      const next = auto.checked && askDone == null ? jobs.find((j) => !drawFailed.has(j.id)) : null;
      if (next) {
        if (sent.has(next.id)) markDone(next.id).catch((err) => setStatus(false, err.message)); // printed already: only tell the server
        else printJob(next);
      }
    } catch (e) {
      setStatus(false, 'Not connected · retrying');
    }
  }

  queueEl.addEventListener('click', (e) => {
    const printBtn = e.target.closest('[data-print]');
    const doneBtn = e.target.closest('[data-done]');
    if (printBtn) {
      const job = jobs.find((j) => j.id === Number(printBtn.dataset.print));
      if (job) printJob(job);
    } else if (doneBtn) {
      markDone(Number(doneBtn.dataset.done)).catch((err) => setStatus(false, err.message));
    }
  });

  poll();
  setInterval(poll, 10000);
})();
