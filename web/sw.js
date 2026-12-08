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
  // on ne recharge PAS les pages ouvertes : l'utilisateur garde son écran ; le nouveau code est pris au prochain lancement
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
