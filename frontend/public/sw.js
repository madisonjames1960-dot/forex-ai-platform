/* Forex AI service worker.
   - App shell and /_next/static files: cache-first (they never change once built).
   - Pages: network-first. If the network is slow (over 3 seconds) or offline, the saved copy is shown,
     and the fresh page is still saved for next time.
   - /api/...: NEVER cached. Prices, positions and account data always come live from the server.
   - Push alerts: shows the notification and opens the right screen when tapped. */
const VERSION = "fxai-v2";
const SHELL = ["/", "/login", "/overview", "/manifest.webmanifest", "/icons/icon-192.png", "/icons/icon-512.png", "/icons/badge-96.png"];

// Keep the cache small: old build files pile up after each update, so drop the oldest beyond a limit.
const MAX_ENTRIES = 250;
function put(req, res) {
  const copy = res.clone();
  caches.open(VERSION).then(async (c) => {
    await c.put(req, copy);
    const keys = await c.keys();
    for (const k of keys.slice(0, Math.max(0, keys.length - MAX_ENTRIES))) await c.delete(k);
  });
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).catch(() => undefined));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return; // live data only, never from cache

  if (url.pathname.startsWith("/_next/static/") || url.pathname.startsWith("/icons/")) {
    event.respondWith(
      caches.match(req).then((hit) => hit || fetch(req).then((res) => {
        if (res.ok) put(req, res);
        return res;
      })),
    );
    return;
  }

  if (req.mode === "navigate") {
    const fresh = fetch(req).then((res) => {
      if (res.ok) put(req, res);
      return res;
    });
    const saved = () => caches.match(req).then((hit) => hit || caches.match("/overview"));
    const slow = new Promise((resolve) => setTimeout(resolve, 3000)).then(() => caches.match(req));
    event.waitUntil(fresh.catch(() => undefined));
    event.respondWith(
      Promise.race([fresh, slow.then((hit) => hit || fresh)]).catch(saved),
    );
  }
});

self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch { data = { body: event.data ? event.data.text() : "" }; }
  const title = data.title || "Forex AI";
  event.waitUntil(self.registration.showNotification(title, {
    body: data.body || "",
    tag: data.tag || undefined,
    renotify: Boolean(data.tag),
    icon: "/icons/icon-192.png",
    badge: "/icons/badge-96.png",
    data: { url: data.url || "/overview" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  let target = new URL((event.notification.data && event.notification.data.url) || "/overview", self.location.origin);
  if (target.origin !== self.location.origin) target = new URL("/overview", self.location.origin); // only open this app
  target = target.href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      for (const w of wins) {
        if (new URL(w.url).origin === self.location.origin) {
          return w.focus().then(() => ("navigate" in w ? w.navigate(target) : undefined));
        }
      }
      return self.clients.openWindow(target);
    }),
  );
});
