
const CACHE = 'okami-v1';
const STATIC = [
  '/player',
  '/api/library',
  '/api/progress',
  '/api/settings',
];

self.addEventListener('install', e => {
  e.waitUntil(
    caches.open(CACHE).then(c => c.addAll(STATIC)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);

  // Never intercept HLS segments, downloads, or non-GET
  if (e.request.method !== 'GET') return;
  if (url.pathname.startsWith('/api/hls/')) return;
  if (url.pathname.startsWith('/api/download')) return;
  if (url.pathname.startsWith('/api/sub')) return;
  if (url.pathname.startsWith('/api/clip')) return;

  // For API calls: network first, fall back to cache
  if (url.pathname.startsWith('/api/')) {
    e.respondWith(
      fetch(e.request)
        .then(res => {
          const clone = res.clone();
          caches.open(CACHE).then(c => c.put(e.request, clone));
          return res;
        })
        .catch(() => caches.match(e.request))
    );
    return;
  }

  // For HTML/assets: cache first, then network
  e.respondWith(
    caches.match(e.request).then(cached => {
      const net = fetch(e.request).then(res => {
        caches.open(CACHE).then(c => c.put(e.request, res.clone()));
        return res;
      });
      return cached || net;
    })
  );
});
