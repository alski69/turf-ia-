// Version injectée au déploiement (sed __V__ -> SHA du commit) : chaque déploiement = nouveau cache = nouvelle appli.
const V = "__V__";
const SHELL = "turf-shell-" + V, DATA = "turf-data-v1";
const FILES = ["./", "index.html", "style.css", "app.js", "icon.svg", "manifest.webmanifest"];

self.addEventListener("install", e => {
  // cache:"reload" contourne le cache HTTP de GitHub Pages (10 min) : on ne mémorise jamais une version périmée
  e.waitUntil(caches.open(SHELL).then(c => Promise.all(FILES.map(f =>
    fetch(new Request(f, {cache: "reload"})).then(r => r.ok ? c.put(f, r) : null).catch(() => null)))));
  self.skipWaiting();
});

self.addEventListener("activate", e => e.waitUntil((async () => {
  const old = (await caches.keys()).filter(k => k.startsWith("turf-shell-") && k !== SHELL);
  await Promise.all(old.map(k => caches.delete(k)));
  await clients.claim();
  // une ancienne version était en place : on recharge les pages ouvertes pour qu'elles passent sur le nouveau code
  if (old.length) for (const c of await clients.matchAll({type: "window"})) c.navigate(c.url).catch(() => {});
})()));

// Réseau d'abord (toujours la version fraîche), cache uniquement en secours hors-ligne.
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;
  e.respondWith(fetch(u.href, {cache: "no-cache"}).then(r => {
    if (r.ok) { const copy = r.clone(); caches.open(u.pathname.includes("/data/") ? DATA : SHELL).then(c => c.put(e.request, copy)); }
    return r;
  }).catch(() => caches.match(e.request, {ignoreSearch: true})));
});
