// Service Worker placeholder - prevents 404 in browser devtools
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', () => clients.claim());
