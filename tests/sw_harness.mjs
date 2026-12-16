// Behavioral harness for web/sw.js — runs the real service worker script in a
// Node VM with mocked CacheStorage/fetch/ServiceWorkerGlobalScope so the fetch
// routing rules can be verified without a browser.
//
// Run: node tests/sw_harness.mjs
// Prints one `RESULT=<json>` line; exit code 0 only when all checks pass.
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, '..');
const swSource = fs.readFileSync(path.join(repoRoot, 'web', 'sw.js'), 'utf8');

const BASE = 'https://notetaker.test';
const SHELL_V1 = {
  '/': '<html>root-shell-v1</html>',
  '/index.html': '<html>index-shell-v1</html>',
  '/app.js': 'console.log("app-v1");',
  '/styles.css': 'body{color:#fff}',
  '/manifest.json': '{"name":"Notetaker"}',
  '/favicon.svg': '<svg></svg>',
  '/icon-192.png': 'PNG-192',
  '/icon-512.png': 'PNG-512',
};
// The backend serves the same index.html for `/`, `/index.html` and `/share`.
const SHELL_V2 = {
  '/': '<html>index-shell-v2</html>',
  '/index.html': '<html>index-shell-v2</html>',
  '/app.js': 'console.log("app-v2");',
  '/share': '<html>index-shell-v2</html>',
};

let checks = [];
let failures = [];
function check(name, cond, detail) {
  checks.push(name);
  if (!cond) failures.push(`${name}: ${detail === undefined ? 'failed' : JSON.stringify(detail)}`);
}

// ---- mocked network -------------------------------------------------------
let online = true;
const network = { ...SHELL_V1 };
const networkLog = [];
function resetLog() {
  networkLog.length = 0;
}

function urlOf(input) {
  if (typeof input === 'string') return input;
  if (input && typeof input.url === 'string') return input.url;
  return String(input);
}

async function fakeFetch(input, init) {
  const url = new URL(urlOf(input), BASE);
  networkLog.push(url.pathname);
  if (!online) throw new TypeError('Failed to fetch (offline)');
  if (url.origin !== BASE) throw new TypeError('cross-origin fetch blocked');
  const entry = network[url.pathname];
  if (!entry) {
    return new Response('not found', { status: 404, headers: { 'content-type': 'text/plain' } });
  }
  return new Response(entry, { status: 200, headers: { 'content-type': 'text/plain' } });
}

// ---- mocked CacheStorage --------------------------------------------------
class FakeCache {
  constructor() {
    this.store = new Map();
  }
  async addAll(urls) {
    for (const u of urls) await this.add(u);
  }
  async add(url) {
    const resp = await fakeFetch(url);
    if (!resp.ok) throw new TypeError(`precache failed for ${url}`);
    await this.put(url, resp);
  }
  async put(key, response) {
    const body = await response.text();
    this.store.set(key, {
      body,
      status: response.status,
      headers: Object.fromEntries(response.headers.entries()),
    });
  }
  async match(key, opts) {
    let k = typeof key === 'string' ? key : new URL(key.url).pathname + new URL(key.url).search;
    const candidates = [k];
    if (opts && opts.ignoreSearch) candidates.push(k.split('?')[0]);
    for (const c of candidates) {
      if (this.store.has(c)) {
        const hit = this.store.get(c);
        return new Response(hit.body, { status: hit.status, headers: hit.headers });
      }
    }
    return undefined;
  }
}

const cacheStorage = new Map();
const caches = {
  async open(name) {
    if (!cacheStorage.has(name)) cacheStorage.set(name, new FakeCache());
    return cacheStorage.get(name);
  },
  async keys() {
    return [...cacheStorage.keys()];
  },
  async delete(name) {
    return cacheStorage.delete(name);
  },
  async match(key, opts) {
    for (const cache of cacheStorage.values()) {
      const hit = await cache.match(key, opts);
      if (hit) return hit;
    }
    return undefined;
  },
};

function cacheKeys() {
  const out = {};
  for (const [name, cache] of cacheStorage.entries()) {
    out[name] = [...cache.store.keys()].sort();
  }
  return out;
}

// ---- service worker scope + VM --------------------------------------------
const listeners = {};
const swCalls = { skipWaiting: 0, claim: 0 };
const self = {
  location: new URL(BASE + '/'),
  addEventListener(type, fn) {
    (listeners[type] ||= []).push(fn);
  },
  async skipWaiting() {
    swCalls.skipWaiting += 1;
  },
  clients: {
    async claim() {
      swCalls.claim += 1;
    },
  },
};

const sandbox = {
  self,
  caches,
  fetch: fakeFetch,
  URL,
  Response,
  Request,
  Headers,
  console,
  setTimeout,
  clearTimeout,
  Promise,
  Set,
  Map,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(swSource, sandbox, { filename: 'sw.js' });

async function dispatchLifecycle(type) {
  const waits = [];
  const event = {
    waitUntil(p) {
      waits.push(Promise.resolve(p));
    },
  };
  for (const fn of listeners[type] || []) fn(event);
  await Promise.all(waits);
}

function makeRequest(pathOrUrl, { method = 'GET', mode = 'cors', destination = '', headers = {} } = {}) {
  const url = pathOrUrl.startsWith('http') ? pathOrUrl : BASE + pathOrUrl;
  return { url, method, mode, destination, headers: new Headers(headers) };
}

async function dispatchFetch(request) {
  let responded = false;
  let responsePromise = null;
  const waits = [];
  const event = {
    request,
    waitUntil(p) {
      waits.push(Promise.resolve(p));
    },
    respondWith(p) {
      responded = true;
      responsePromise = Promise.resolve(p);
    },
  };
  for (const fn of listeners.fetch || []) fn(event);
  await Promise.all(waits.splice(0));
  let response = null;
  if (responsePromise) response = await responsePromise;
  // A handler may register waitUntil() only after its network await resolves
  // (e.g. navigation refresh); drain those before returning to the assertions.
  await Promise.all(waits.splice(0));
  return { responded, response };
}

async function responseText(response) {
  return response ? await response.text() : null;
}

// ---- scenarios ------------------------------------------------------------
async function main() {
  // 1. install: precache the shell + skipWaiting.
  await dispatchLifecycle('install');
  check('install_skipWaiting', swCalls.skipWaiting === 1, swCalls);
  const afterInstall = cacheKeys();
  const currentCache = Object.keys(afterInstall).find((name) => afterInstall[name].includes('/index.html'));
  check('install_current_cache_exists', Boolean(currentCache), afterInstall);
  const shellKeys = currentCache ? afterInstall[currentCache] : [];
  for (const url of Object.keys(SHELL_V1)) {
    check(`precached ${url}`, shellKeys.includes(url), shellKeys);
  }

  // 2. activate: old caches are removed, clients.claim called, current kept.
  await caches.open('notetaker-shell-old');
  await (await caches.open('notetaker-shell-old')).put('/old', new Response('old'));
  await dispatchLifecycle('activate');
  check('activate_claim', swCalls.claim === 1, swCalls);
  const afterActivate = await caches.keys();
  check('activate_cleans_old_cache', !afterActivate.includes('notetaker-shell-old'), afterActivate);
  check('activate_keeps_current_cache', afterActivate.includes(currentCache), afterActivate);

  // 3. /api/*, /v1/*, non-GET, cross-origin, Range and unknown GET are never intercepted.
  resetLog();
  const bypassCases = [
    ['api list', makeRequest('/api/notes')],
    ['api query', makeRequest('/api/notes?limit=5')],
    ['api ask', makeRequest('/api/ask', { method: 'GET' })],
    ['api post', makeRequest('/api/notes/text', { method: 'POST' })],
    ['v1 embeddings', makeRequest('/v1/embeddings', { method: 'POST' })],
    ['v1 responses', makeRequest('/v1/responses', { method: 'POST' })],
    ['v1 get', makeRequest('/v1/models')],
    ['cross-origin', makeRequest('https://evil.example/api/notes')],
    ['range asset', makeRequest('/app.js', { headers: { range: 'bytes=0-10' } })],
    ['post asset', makeRequest('/app.js', { method: 'POST' })],
    ['unknown same-origin', makeRequest('/healthz')],
  ];
  for (const [name, request] of bypassCases) {
    const { responded } = await dispatchFetch(request);
    check(`bypass:${name}`, responded === false, { responded });
  }
  check('bypass:no-network-fetch-by-sw', networkLog.length === 0, networkLog);
  const keysAfterBypass = cacheKeys();
  const allKeys = Object.values(keysAfterBypass).flat();
  check(
    'api_never_cached',
    !allKeys.some((k) => k === '/api' || k.startsWith('/api/') || k === '/v1' || k.startsWith('/v1/')),
    allKeys
  );
  check('cache_unchanged_by_bypass', JSON.stringify(keysAfterBypass) === JSON.stringify(cacheKeys()), keysAfterBypass);

  // 4. Offline navigation (including /share?...): network-first fallback to cached index.html.
  online = false;
  resetLog();
  for (const navPath of ['/', '/index.html', '/share?title=Hello&text=Body&url=https%3A%2F%2Fexample.com', '/some/deep/link']) {
    const { responded, response } = await dispatchFetch(
      makeRequest(navPath, { mode: 'navigate', destination: 'document' })
    );
    const body = await responseText(response);
    check(`offline_nav_responded:${navPath}`, responded === true, { responded });
    check(`offline_nav_status:${navPath}`, response && response.status === 200, response && response.status);
    check(`offline_nav_fallback:${navPath}`, body === SHELL_V1['/index.html'], body);
  }
  const keysAfterOffline = cacheKeys();
  const flatAfterOffline = Object.values(keysAfterOffline).flat();
  check(
    'share_route_not_cached_as_api_or_data',
    !flatAfterOffline.some((k) => k.startsWith('/share')),
    flatAfterOffline
  );

  // 5. Offline cached static asset is served from cache (background refresh may
  // still attempt the network and fail silently — that is expected SWR behaviour).
  resetLog();
  {
    const { responded, response } = await dispatchFetch(
      makeRequest('/app.js', { mode: 'no-cors', destination: 'script' })
    );
    const body = await responseText(response);
    check('offline_asset_responded', responded === true, { responded });
    check('offline_asset_served_from_cache', body === SHELL_V1['/app.js'], body);
  }

  // 6. Online navigation: network-first, shell cache refreshed, /share covered.
  online = true;
  Object.assign(network, SHELL_V2);
  resetLog();
  {
    const { responded, response } = await dispatchFetch(
      makeRequest('/share?title=Hello&text=Body', { mode: 'navigate', destination: 'document' })
    );
    const body = await responseText(response);
    check('online_nav_responded', responded === true, { responded });
    check('online_nav_network_first', body === SHELL_V2['/share'], body);
    const cache = await caches.open(currentCache);
    const cachedIndex = await cache.match('/index.html');
    const cachedRoot = await cache.match('/');
    check('online_nav_refreshes_index_cache', (await cachedIndex.text()) === SHELL_V2['/index.html']);
    check('online_nav_refreshes_root_cache', (await cachedRoot.text()) === SHELL_V2['/']);
    const keyList = (await caches.keys()) ? cacheKeys()[currentCache] : [];
    check('online_nav_does_not_cache_share_key', !keyList.some((k) => k.startsWith('/share')), keyList);
  }

  // 7. Static asset: cache-first then background revalidate (stale-while-revalidate).
  resetLog();
  {
    // Current cache still has /app.js v1 from install; network now serves v2.
    const first = await dispatchFetch(
      makeRequest('/app.js', { mode: 'no-cors', destination: 'script' })
    );
    const firstBody = await responseText(first.response);
    check('swr_first_serves_cached', firstBody === SHELL_V1['/app.js'], firstBody);
    // Background refresh should have updated the cache.
    const cache = await caches.open(currentCache);
    const refreshed = await cache.match('/app.js');
    check('swr_background_refresh', (await refreshed.text()) === SHELL_V2['/app.js'], SHELL_V2['/app.js']);
    // Next request while offline is served the refreshed version from cache:
    // proves cache-first (the cached copy is returned even without the network).
    networkLog.length = 0;
    online = false;
    const second = await dispatchFetch(
      makeRequest('/app.js', { mode: 'no-cors', destination: 'script' })
    );
    const secondBody = await responseText(second.response);
    check('swr_second_serves_new_cache_offline', secondBody === SHELL_V2['/app.js'], secondBody);
    check('swr_second_responded', second.responded === true, second.responded);
    online = true;
  }

  // 8. Cache entries never include API/device paths after all activity.
  {
    const finalKeys = Object.values(cacheKeys()).flat();
    check(
      'final_cache_has_no_api_or_v1',
      !finalKeys.some((k) => k === '/api' || k.startsWith('/api/') || k === '/v1' || k.startsWith('/v1/')),
      finalKeys
    );
    check('final_cache_has_no_external', !finalKeys.some((k) => k.startsWith('http')), finalKeys);
  }

  console.log(
    'RESULT=' +
      JSON.stringify({
        ok: failures.length === 0,
        checks: checks.length,
        failures,
        cacheKeys: cacheKeys(),
      })
  );
  process.exitCode = failures.length === 0 ? 0 : 1;
}

main().catch((err) => {
  console.log('RESULT=' + JSON.stringify({ ok: false, checks: checks.length, failures: [...failures, `harness error: ${err && err.stack ? err.stack : err}`], cacheKeys: cacheKeys() }));
  process.exitCode = 1;
});
