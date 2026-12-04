/*
 * Website stats for Master: tells the server what a shopper tapped. No
 * cookies and nothing stored on the phone. A link or button says what it is
 * with data-track (whatsapp, insta, pick, grid), plus data-d for a
 * design's code and data-x for a detail; scripts can also call rbTrack().
 */
(function () {
  'use strict';
  function send(kind, dress, detail) {
    var body = JSON.stringify({ k: kind, d: dress || '', x: detail || '' });
    try {
      if (navigator.sendBeacon && navigator.sendBeacon('/e', new Blob([body], { type: 'text/plain' }))) return;
    } catch (e) { /* try fetch instead */ }
    try {
      fetch('/e', { method: 'POST', body: body, keepalive: true, headers: { 'Content-Type': 'text/plain' } }).catch(function () {});
    } catch (e) { /* stats never get in the shopper's way */ }
  }
  window.rbTrack = send;
  document.addEventListener('click', function (event) {
    var el = event.target && event.target.closest ? event.target.closest('[data-track]') : null;
    if (el) send(el.getAttribute('data-track'), el.getAttribute('data-d'), el.getAttribute('data-x'));
  }, true);
})();
