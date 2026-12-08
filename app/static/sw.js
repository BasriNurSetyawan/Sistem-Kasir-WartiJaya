const CACHE_NAME = 'warti-jaya-static-v2';

self.addEventListener('install', (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(names
      .filter((name) => name.startsWith('warti-jaya-static-') && name !== CACHE_NAME)
      .map((name) => caches.delete(name)));
    await self.clients.claim();
  })());
});

self.addEventListener('sync', (event) => {
  if (event.tag !== 'warti-jaya-pending-sales') return;
  event.waitUntil((async () => {
    const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    clients.forEach(client => client.postMessage({ type: 'SYNC_PENDING_SALES' }));
  })());
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET' || new URL(request.url).origin !== self.location.origin) return;

  event.respondWith((async () => {
    const isStaticAsset = new URL(request.url).pathname.startsWith('/static/');
    try {
      const response = await fetch(request, { cache: 'no-store' });
      if (isStaticAsset && response.ok) {
        try {
          const cache = await caches.open(CACHE_NAME);
          await cache.put(request, response.clone());
        } catch (error) {
          // Keep the network response usable when storage is unavailable.
        }
      }
      return response;
    } catch (error) {
      if (isStaticAsset) {
        const cached = await caches.match(request);
        if (cached) return cached;
      }
      return new Response('Koneksi tidak tersedia.', {
        status: 503,
        headers: { 'Content-Type': 'text/plain; charset=utf-8' },
      });
    }
  })());
});
