/* WorkNote Service Worker — 圏外でも入力画面を開けるようにする */
const BASE = '__BASE__';
const VERSION = '__VERSION__';
const STATIC_PREFIX = 'wn-static:' + BASE + ':';
const STATIC_CACHE = STATIC_PREFIX + VERSION;
const PAGE_CACHE = 'wn-pages:' + BASE;
const STATIC_FILES = [
  '/static/vendor/bootstrap.min.css', '/static/vendor/bootstrap.bundle.min.js', '/static/vendor/alpine.min.js',
  '/static/app.css', '/static/app.js', '/static/form.js', '/static/icon-192.png', '/offline',
].map(p => BASE + p);

self.addEventListener('install', e => {
  e.waitUntil(caches.open(STATIC_CACHE).then(c => c.addAll(STATIC_FILES)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(
    keys.filter(k => k === 'wn-pages' || k.startsWith('wn-static-') || k === PAGE_CACHE || (k.startsWith(STATIC_PREFIX) && k !== STATIC_CACHE)).map(k => caches.delete(k))
  )).then(() => self.clients.claim()));
});

self.addEventListener('message', e => {
  if (e.data && e.data.type === 'precache') {
    e.waitUntil((async () => {
      await caches.delete(PAGE_CACHE);
      const cache = await caches.open(PAGE_CACHE);
      for (const u of e.data.urls) {
        const url = new URL(u, location.origin);
        if (url.origin !== location.origin || ![BASE + '/reports/new', BASE + '/outbox'].includes(url.pathname)) continue;
        try {
          const r = await fetch(u, {credentials: 'same-origin'});
          if (r.ok && !r.redirected) await cache.put(u, r);
        } catch (_) {}
      }
    })());
  }
  if (e.data && e.data.type === 'logout') {
    e.waitUntil(caches.delete(PAGE_CACHE));
  }
});

self.addEventListener('fetch', e => {
  const req = e.request;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  const path = url.pathname;
  if ([BASE + '/login', BASE + '/logout', BASE + '/login/demo', BASE + '/login/2fa'].includes(path)) {
    e.waitUntil(caches.delete(PAGE_CACHE));
    return;
  }
  if (req.method !== 'GET') return;
  if (path.startsWith(BASE + '/static/')) {
    e.respondWith(caches.match(req).then(hit => hit || fetch(req).then(r => {
      if (r.ok) { const cp = r.clone(); caches.open(STATIC_CACHE).then(c => c.put(req, cp)); }
      return r;
    })));
    return;
  }
  if (req.mode === 'navigate') {
    e.respondWith(fetch(req).catch(async () =>
      (await caches.match(req, {cacheName: PAGE_CACHE})) || caches.match(BASE + '/offline', {cacheName: STATIC_CACHE})));
  }
});
