// SMK-37 Firmware Hub — Lightweight Offline PWA Service Worker
const CACHE_NAME = "smk37-hub-v12";
const CORE_ASSETS = [
  "./",
  "./index.html",
  "./manifest.json",
  "./catalog.json",
  "./feed.json",
  "./tools.json",
  "./updates.json",
  "./pulse.json",
  "./js/fm1pkg.js",
  "./js/fm1ota.js",
  "./js/hwcheck.js",
  "./img/logo-smk37.svg",
  "./img/icon-192.png",
  "./img/icon-512.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) =>
      Promise.allSettled(CORE_ASSETS.map((url) => cache.add(url)))
    ).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.includes("/sim/")) return;

  // Network-first for HTML & JSON so catalog/radar updates show immediately when online
  const isFreshData = url.pathname.endsWith("/") ||
    url.pathname.endsWith(".html") ||
    url.pathname.endsWith(".json");

  if (isFreshData) {
    event.respondWith(
      fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE_NAME).then((c) => c.put(req, copy));
        }
        return res;
      }).catch(() => caches.match(req))
    );
    return;
  }

  // Cache-first (with background update) for images, audio, JS, and any previously fetched .fwsc packages
  event.respondWith(
    caches.match(req).then((cached) => {
      const netFetch = fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE_NAME).then((c) => c.put(req, copy));
        }
        return res;
      }).catch(() => cached);
      return cached || netFetch;
    })
  );
});
