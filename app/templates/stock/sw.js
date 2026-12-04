// Rangoli Stock service worker: keeps the app opening with no signal.
// The app itself queues sales and scans while offline; this only caches
// the app's own page and files. Version {{ version }}.
const CACHE = 'rangoli-stock-{{ version }}';
// '/stock' is cached separately in install: it may redirect to the sign-in page.
const SHELL = [
  '/static/stock/app.css?v={{ version }}',
  '/static/stock/app.js?v={{ version }}',
  '/static/stock/bt-print.js?v={{ version }}',
  '/static/stock/scan.js?v={{ version }}',
  '/static/stock/icon-192.png',
  '/static/favicon.svg',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then(async (cache) => {
        await cache.addAll(SHELL);
        try {
          const response = await fetch('/stock', { credentials: 'same-origin' });
          if (response.ok && !response.redirected) await cache.put('/stock', response);
        } catch (e) { /* offline or signed out: the app page is saved on the next visit */ }
      })
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('rangoli-stock-') && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);

  // The app page: try the network, fall back to the saved copy.
  if (request.mode === 'navigate' && url.origin === location.origin && (url.pathname === '/stock' || url.pathname === '/stock/')) {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (response.ok && !response.redirected) {
            const copy = response.clone();
            caches.open(CACHE).then((cache) => cache.put('/stock', copy));
          }
          return response;
        })
        .catch(() => caches.match('/stock'))
    );
    return;
  }

  // The app's own files and fonts: saved copy first.
  const isShellFile = url.origin === location.origin && url.pathname.startsWith('/static/');
  const isFont = url.hostname === 'fonts.googleapis.com' || url.hostname === 'fonts.gstatic.com';
  if (isShellFile || isFont) {
    event.respondWith(
      caches.match(request).then((hit) => hit || fetch(request).then((response) => {
        if (response.ok || response.type === 'opaque') {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put(request, copy));
        }
        return response;
      }))
    );
  }
  // Everything else (the API, tags, photos) goes straight to the network.
});
