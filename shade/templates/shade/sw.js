{% load static %}/*
 * Sun Trap service worker.
 *
 * A service worker is a script the browser keeps running in the background for this
 * site. It sits between the page and the network, so it can answer requests from a
 * cache. Having one (plus the manifest) is what lets phones install Sun Trap as an app.
 *
 * It's served at /sw.js (not under /static/) so it is allowed to look after the whole
 * site. It's a Django template so the file names below get the same versions as the
 * page uses (map.3f2a9c.js and so on in production).
 *
 * What it does with each kind of request:
 *   pages (/)              network first; if offline, the "You're offline" page
 *   our static files       versioned names never change, so from the cache
 *   Leaflet, Bootstrap,    from the cache straight away, refreshed in the background
 *   fonts (other sites)
 *   everything else        straight to the network: the API (sun and shadows change
 *                          with the time, so old answers would be wrong), map tiles,
 *                          logging in and saving
 */
"use strict";

const OFFLINE_URL = "{% url 'offline' %}";

// Saved when the service worker is installed. Our own files must all be saved or the
// install fails and is tried again later; the libraries are saved if their sites answer.
// main.js imports the other modules by their plain names ("./config.js"), so they're
// listed by plain name: Django can't put versioned names in import lines when modules
// import each other, as some of these do.
const OWN_FILES = [
  OFFLINE_URL,
  "{% static 'shade/css/map.css' %}",
  "{% get_static_prefix %}shade/js/account.js",
  "{% get_static_prefix %}shade/js/api.js",
  "{% get_static_prefix %}shade/js/config.js",
  "{% get_static_prefix %}shade/js/day.js",
  "{% get_static_prefix %}shade/js/helpers.js",
  "{% static 'shade/js/main.js' %}",
  "{% get_static_prefix %}shade/js/mapview.js",
  "{% get_static_prefix %}shade/js/nearby.js",
  "{% get_static_prefix %}shade/js/pwa.js",
  "{% get_static_prefix %}shade/js/refresh.js",
  "{% get_static_prefix %}shade/js/reminders.js",
  "{% get_static_prefix %}shade/js/spot-editor.js",
  "{% get_static_prefix %}shade/js/spots.js",
  "{% get_static_prefix %}shade/js/strolls.js",
  "{% get_static_prefix %}shade/js/ui.js",
  "{% get_static_prefix %}shade/js/weather.js",
  "{% static 'shade/icons/favicon-32.png' %}",
  "{% static 'shade/icons/icon-192.png' %}",
];
const LIBRARIES = [
  "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css",
  "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css",
  "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
];
const PRECACHE = OWN_FILES.concat(LIBRARIES);

// Other sites whose files are safe to keep (fixed library versions and fonts)
const LIBRARY_HOSTS = ["cdn.jsdelivr.net", "unpkg.com", "fonts.googleapis.com", "fonts.gstatic.com"];

// The cache's name comes from the list above, so a new version of any module or map.css
// (a new file name) means a new cache, and the old one is deleted on "activate".
const CACHE = "suntrap-" + shortHash(PRECACHE.join("|"));

// Versioned static file, e.g. /static/shade/js/main.3f2a9c1b7d4e.js
const VERSIONED = /\.[0-9a-f]{12}\.\w+$/;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(OWN_FILES)
        .then(() => Promise.allSettled(LIBRARIES.map((url) => cache.add(url)))))
      .then(() => self.skipWaiting())          // take over without waiting for old tabs to close
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(
        names.filter((name) => name.startsWith("suntrap-") && name !== CACHE)
             .map((name) => caches.delete(name))
      ))
      .then(() => self.clients.claim())         // look after pages that are already open
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;         // saving, logging in: network only
  const url = new URL(request.url);

  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match(OFFLINE_URL)));
    return;
  }

  if (url.origin === self.location.origin && url.pathname.startsWith("/static/")) {
    event.respondWith(VERSIONED.test(url.pathname) ? cacheFirst(request) : networkFirst(request));
    return;
  }

  if (LIBRARY_HOSTS.includes(url.hostname)) {
    event.respondWith(staleWhileRevalidate(event, request));
  }
  // Anything else isn't touched, so the browser fetches it as normal.
});

// Tapping a sun reminder brings Sun Trap to the front (or opens it if it was closed)
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      const open = windows.find((w) => "focus" in w);
      return open ? open.focus() : self.clients.openWindow("/");
    })
  );
});

async function cacheFirst(request) {
  const cached = await caches.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response.ok) (await caches.open(CACHE)).put(request, response.clone());
  return response;
}

// Unversioned static files (only when running locally with DEBUG on): always the
// newest copy, so edits show up straight away, with the cache as a fallback.
async function networkFirst(request) {
  try {
    const response = await fetch(request);
    if (response.ok) (await caches.open(CACHE)).put(request, response.clone());
    return response;
  } catch (error) {
    const cached = await caches.match(request);
    if (cached) return cached;
    throw error;
  }
}

async function staleWhileRevalidate(event, request) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(request);
  const refresh = fetch(request)
    .then((response) => {
      // ok, or "opaque" (type 0) for fonts fetched without CORS
      if (response.ok || response.type === "opaque") cache.put(request, response.clone());
      return response;
    });
  if (cached) {
    event.waitUntil(refresh.catch(() => {}));   // update quietly for next time
    return cached;
  }
  return refresh;
}

function shortHash(text) {
  let hash = 0;
  for (let i = 0; i < text.length; i++) hash = (hash * 31 + text.charCodeAt(i)) | 0;
  return (hash >>> 0).toString(36);
}
