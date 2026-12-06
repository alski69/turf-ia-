const SHELL = "turf-shell-v2", DATA = "turf-data-v1";
const FILES = ["./", "index.html", "style.css", "app.js", "icon.svg", "manifest.webmanifest"];
self.addEventListener("install", e => { e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES))); self.skipWaiting(); });
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith("turf-shell-") && k !== SHELL).map(k => caches.delete(k)))).then(() => clients.claim())));
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (u.origin !== location.origin) return;
  if (u.pathname.includes("/data/")) {             // données : réseau d'abord, repli hors-ligne
    e.respondWith(fetch(e.request).then(r => { caches.open(DATA).then(c => c.put(e.request, r.clone())); return r; })
      .catch(() => caches.match(e.request)));
  } else {                                          // coque : cache d'abord, mise à jour en arrière-plan
    e.respondWith(caches.match(e.request).then(m => { const n = fetch(e.request).then(r => { caches.open(SHELL).then(c => c.put(e.request, r.clone())); return r; }).catch(() => m); return m || n; }));
  }
});
