/* Notetaker service worker — vanilla JS, no imports, no CDN/external URLs.
 *
 * Offline strategy:
 *   - The app shell is precached on install into a versioned cache.
 *   - Navigations (including the /share PWA share-target route) are
 *     network-first, falling back to the cached /index.html when offline.
 *   - Static shell assets are served cache-first and revalidated in the
 *     background (stale-while-revalidate).
 *   - /api/* and /v1/* are NEVER intercepted or cached: those carry private
 *     notes/reminders behind the web token or device auth. Non-GET, cross-origin
 *     and Range requests also pass straight through to the network.
 *
 * Bump CACHE_VERSION whenever the shell asset list changes.
 */

const CACHE_VERSION = 'v3';
const CACHE_PREFIX = 'notetaker-shell-';
const CACHE_NAME = CACHE_PREFIX + CACHE_VERSION;

const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/device.js',
  '/app.js',
  '/styles.css',
  '/manifest.json',
  '/favicon.svg',
  '/icon-192.png',
  '/icon-512.png',
];

const SHELL_ASSETS = new Set(PRECACHE_URLS);
// App-shell routes that serve index.html. /share is the PWA share target
// (the backend returns the PWA shell for GET /share).
const SHELL_ROUTES = new Set(['/', '/index.html', '/share']);
const OFFLINE_FALLBACK = '/index.html';

function isApiPath(pathname) {
  return (
    pathname === '/api' ||
    pathname.startsWith('/api/') ||
    pathname === '/v1' ||
    pathname.startsWith('/v1/')
  );
}

function isCacheableResponse(response) {
  // Same-origin fetch responses are 'basic'; 'default' only appears for
  // synthetic/mocked responses. Opaque/CORS/error responses are never cached.
  return Boolean(
    response &&
      response.ok &&
      (response.type === 'basic' || response.type === 'default')
  );
}

function offlineResponse() {
  return new Response('You are offline and the app shell has not been cached yet.', {
    status: 503,
    statusText: 'Offline',
    headers: {
      'Content-Type': 'text/plain; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  });
}

/* ── Install: precache the shell, then activate immediately ─────────────── */
self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE_NAME);
      try {
        await cache.addAll(PRECACHE_URLS);
      } catch (err) {
        // One missing/blocked asset must not abort the whole install:
        // fall back to adding each URL independently and keep what succeeds.
        await Promise.all(
          PRECACHE_URLS.map((url) => cache.add(url).catch(() => false))
        );
      }
      await self.skipWaiting();
    })()
  );
});

/* ── Activate: drop old shell caches, take control of open pages ────────── */
self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME)
          .map((key) => caches.delete(key))
      );
      await self.clients.claim();
    })()
  );
});

/* ── Fetch routing ──────────────────────────────────────────────────────── */
self.addEventListener('fetch', (event) => {
  const { request } = event;

  // Non-GET (POST/PATCH/DELETE/...) always goes to the network untouched.
  if (request.method !== 'GET') return;

  let url;
  try {
    url = new URL(request.url);
  } catch (err) {
    return;
  }

  // Same-origin only; third-party requests are not our business.
  if (url.origin !== self.location.origin) return;

  // Never intercept or cache authenticated API/device traffic.
  if (isApiPath(url.pathname)) return;

  // Range requests (e.g. audio streaming) must reach the network untouched.
  if (request.headers.has('range')) return;

  // Navigations: network-first with the cached shell as the offline fallback.
  // Covers /, /index.html and /share (with share-target query params).
  if (request.mode === 'navigate' || request.destination === 'document') {
    event.respondWith(networkFirstNavigation(request, url));
    return;
  }

  // Static shell assets: cache-first, refreshing in the background.
  if (SHELL_ASSETS.has(url.pathname)) {
    const cacheKey = url.pathname;
    const network = refreshShellAsset(request, cacheKey);
    // Called synchronously during dispatch so the worker stays alive for the
    // background refresh even when the cached copy is returned immediately.
    event.waitUntil(network.then(() => undefined));
    event.respondWith(cachedOrNetwork(network, cacheKey));
  }
  // Any other same-origin GET (e.g. /healthz) is left to the network.
});

/* ── Strategies ─────────────────────────────────────────────────────────── */

// Navigations: network-first. A good response refreshes the cached app shell
// for the shell routes; a network failure serves the cached shell (so
// /share?title=... still boots the app offline and can prefill the draft).
async function networkFirstNavigation(request, url) {
  let response;
  try {
    response = await fetch(request);
  } catch (err) {
    const cached =
      (await caches.match(OFFLINE_FALLBACK)) || (await caches.match('/'));
    return cached || offlineResponse();
  }

  if (isCacheableResponse(response) && SHELL_ROUTES.has(url.pathname)) {
    // Keep the offline shell fresh when the network serves a shell route.
    // Cache under both shell keys; /share is served the same app document.
    try {
      const forIndex = response.clone();
      const forRoot = response.clone();
      const cache = await caches.open(CACHE_NAME);
      await Promise.all([
        cache.put(OFFLINE_FALLBACK, forIndex),
        cache.put('/', forRoot),
      ]);
    } catch (err) {
      // A cache write failure must never break a good network navigation.
    }
  }
  return response;
}

// Fetch the freshest copy of a static shell asset and update the cache.
// Resolves to null on network failure so callers can fall back to the cache.
function refreshShellAsset(request, cacheKey) {
  return fetch(request)
    .then((response) => {
      if (!isCacheableResponse(response)) return response;
      return caches
        .open(CACHE_NAME)
        .then((cache) => cache.put(cacheKey, response.clone()))
        .catch(() => undefined)
        .then(() => response);
    })
    .catch(() => null);
}

// Cache-first: return the cached asset immediately, or wait for the network
// copy when it is not cached yet.
async function cachedOrNetwork(network, cacheKey) {
  const cached = await caches.match(cacheKey, { ignoreSearch: true });
  if (cached) return cached;

  const response = await network;
  if (response) return response;

  // Offline and not cached: fall back to the other shell document key if the
  // asset is the app document, otherwise report offline.
  if (cacheKey === '/' || cacheKey === '/index.html') {
    const fallback =
      (await caches.match(OFFLINE_FALLBACK)) || (await caches.match('/'));
    if (fallback) return fallback;
  }
  return offlineResponse();
}
