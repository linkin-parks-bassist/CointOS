// Only public artwork is safe to keep across sessions.
const icons = [192, 512].map(size => new URL(`chat-${size}.png`, self.location).href);
const cacheName = 'cointos-chat-icons-v1';
self.addEventListener('install', event => {
  event.waitUntil(caches.open(cacheName).then(cache => cache.addAll(icons)));
});
self.addEventListener('fetch', event => {
  if (event.request.method === 'GET' && icons.includes(event.request.url)) {
    event.respondWith(caches.open(cacheName).then(cache =>
      cache.match(event.request).then(hit => hit || fetch(event.request))));
  }
});
