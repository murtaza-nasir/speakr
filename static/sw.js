// Speakr service worker.
//
// It is served at /sw.js (src/app.py) and registered with scope / by
// static/js/service-worker-client.js, as /sw.js?v=<app version>.
//
// What it does, and nothing else:
//
//   - Files under /static/ are kept in Cache Storage. A request with this
//     release's ?v= is answered from the cache first; any other static
//     request goes to the network and the cached copy is used only when
//     the network fails. A transient error status (408, 429, 500, 502,
//     503, 504) for such a file is answered with the cached copy only when
//     both the copy and the page are of this worker's release (#712): the
//     server names the release of each static file in X-Speakr-Version,
//     and the worker remembers the release of each page from the ?v= of
//     its versioned files. Otherwise the request is tried again a few
//     times and the last error is passed on, for the page's startup
//     supervisor (includes/loading_overlay.html) to reload the page.
//     The files of the JavaScript bundle (/static/dist/,
//     scripts/build_js.sh, #725) have their content hash in the name and no
//     ?v=; they are answered from the cache first as well, since a name never
//     stands for other content. Only that release's entry file is named in
//     the page of a release, and its chunks are imported by their hashed
//     names, so no page loads files of two builds.
//   - A navigation (a page) always goes to the network. When the network
//     fails, or a reverse proxy answers 502 or 504 because Speakr behind it
//     is down, the offline recorder is answered (static/offline-recorder.html,
//     #650): a page of static files that holds no user data, on which the
//     person can record; the recordings wait in the browser (IndexedDB) and
//     the app uploads them at its next online load. When the recorder's
//     files are not in the cache, a fixed "You are offline" page is answered
//     when the network fails (the proxy's answer is passed through), which
//     is part of this file. Both load the requested page again once
//     the server answers. No page of the server is ever stored: pages embed
//     user data and CSRF tokens.
//     With the system setting firefox_direct_pages (off by default), Firefox
//     loads its pages itself while it has a network connection (see
//     PAGES_LEFT_TO_BROWSER); the offline pages are then answered there only
//     when the browser knows that it is offline.
//   - The recorder's files are stored when the signed-in app asks for them
//     (the PREPARE_OFFLINE_RECORDER message of
//     modules/db/offline-recorder-context.js, sent at each online load):
//     this release's files of the page, its theme stylesheets, and the
//     locale files of English and of the interface language. They are
//     static files like the others, under this release's ?v=. Nothing is
//     fetched at install.
//   - Everything else is left to the browser, as if no worker existed:
//     /api/, /audio/, /recording/, /share/, /admin, sign-in and sign-out,
//     uploads, every request that is not a GET, every cross-origin request,
//     media and Range requests. Nothing of these reaches Cache Storage, so a
//     later user of the same browser cannot be shown an earlier user's lists,
//     transcripts or summaries, and nothing of an incognito request is kept.
//   - At sign-out every cache is deleted (the SIGN_OUT message of
//     service-worker-client.js, and the POST /logout request itself).
//
// No push, notification or background sync feature is implemented: the
// server sends no push messages, and failed uploads, the recordings of the
// offline recorder among them, are uploaded by the page
// (composables/upload.js).
//
// routeRequest() and mayStore() are pure and are tested by
// static/js/sw.test.js, which also runs the handlers against a fake Cache
// Storage.

const VERSION = new URLSearchParams(self.location.search).get('v') || '';
const CACHE_PREFIX = 'speakr-static-';
const CACHE_NAME = `${CACHE_PREFIX}${VERSION || 'unversioned'}`;

// Never stored and never answered from a cache, whatever a later rule says.
const PRIVATE_PREFIXES = [
  '/api/', '/audio/', '/recording/', '/recordings/', '/share/', '/admin', '/upload',
  '/speakers', '/auth/', '/login', '/logout', '/register', '/sso/', '/account',
  '/forgot-password', '/reset-password', '/verify-email', '/resend-verification',
  '/change_password', '/inquire', '/chat', '/search', '/status', '/tags', '/folders',
  '/tokens', '/share-target', '/group-management',
];

// Files and streams: a navigation to one of these (a download link) is left
// to the browser as well, without the offline page. /recordings/<id> is a
// page (the app with that recording open) and is not in this list.
const DOWNLOAD_PREFIXES = ['/api/', '/audio/', '/recording/', '/upload', '/speakers/', '/share/audio/', '/share/attachments/'];

// Static files that must always come from the network: the manifest is read
// again by the browser to register share targets and shortcuts, and the
// worker file itself is fetched by the browser's update check.
const STATIC_NETWORK_ONLY = ['/static/manifest.json', '/static/sw.js'];

// The offline recorder (#650): its page and the files it loads, all under
// /static/ and requested with this release's ?v=. The page names the release
// as __SPEAKR_VERSION__, which is replaced when it is answered.
const RECORDER_PAGE = '/static/offline-recorder.html';
const RECORDER_SCRIPT = '/static/js/offline-recorder.js';
const RECORDER_FILES = [
  RECORDER_PAGE,
  RECORDER_SCRIPT,
  '/static/js/offline-recorder-theme.js',
  '/static/js/modules/db/failed-uploads.js',
  '/static/js/modules/db/recording-persistence.js',
  '/static/js/modules/utils/pending-uploads.js',
  '/static/js/modules/utils/offline-recorder-model.js',
  '/static/js/modules/utils/audio-capture.js',
  '/static/js/modules/utils/silence-monitor.js',
  '/static/css/styles.css',
  '/static/css/offline-recorder.css',
  '/static/css/themes/classic.css',
  '/static/css/themes/workspace.css',
  '/static/css/themes/focus.css',
  '/static/css/themes/desk.css',
  '/static/css/themes/cards.css',
  '/static/img/favicon.ico',
];
const RECORDER_LOCALES = ['en', 'de', 'es', 'fr', 'lv', 'pt-BR', 'ru', 'zh'];
const VERSION_MARK = '__SPEAKR_VERSION__';
// The recorder runs only its own files: no inline script, no other origin.
const RECORDER_CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
  + "font-src 'self' data:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; "
  + "base-uri 'none'; form-action 'none'; frame-ancestors 'self'";

// A file of the JavaScript bundle: static/dist/<name>-<hash>.js, the hash
// of esbuild's [hash] (8 characters, A-Z and 0-9), without a query.
const HASHED_BUNDLE_FILE = /^\/static\/dist\/(?:[\w.-]+\/)*[\w.-]+-[A-Z0-9]{8}\.js$/;

const versioned = (path) => `${path}?v=${encodeURIComponent(VERSION)}`;

/** The files the recorder needs for a language: its own, and the locale files of that language and English. */
function recorderFiles(locale) {
  const files = RECORDER_FILES.slice();
  const languages = ['en'];
  if (RECORDER_LOCALES.includes(locale) && locale !== 'en') languages.push(locale);
  for (const language of languages) files.push(`/static/locales/${language}.json`);
  return files;
}

const startsWithAny = (path, prefixes) => prefixes.some((prefix) => path.startsWith(prefix));

const isPrivatePath = (path) => !path.startsWith('/static/') && startsWithAny(path, PRIVATE_PREFIXES);

/**
 * What the worker does with a request.
 *
 * @param {{method: string, url: string, mode?: string, destination?: string, range?: boolean}} request
 * @param {string} origin - the worker's origin
 * @param {string} version - the worker's release ('' when unknown)
 * @returns {'bypass'|'navigate'|'static-cache-first'|'static-network-first'|'static-network-only'}
 *   bypass: not handled, the browser does what it does without a worker;
 *   navigate: network only, the offline page when the network fails;
 *   static-cache-first: this release's file, or a content-hashed file of the
 *     bundle, from the cache when it is there;
 *   static-network-first: a static file without ?v=, cached copy offline, or
 *     for a transient error when copy and page are of this release;
 *   static-network-only: a static file of another release, never stored.
 */
function routeRequest(request, origin, version) {
  if (!request || request.method !== 'GET') return 'bypass';
  let url;
  try {
    url = new URL(request.url);
  } catch (e) {
    return 'bypass';
  }
  if (url.origin !== origin) return 'bypass';
  if (request.range || request.destination === 'audio' || request.destination === 'video'
      || request.destination === 'track') {
    return 'bypass';
  }
  const path = url.pathname;
  if (path.startsWith('/static/')) {
    if (STATIC_NETWORK_ONLY.includes(path)) return 'bypass';
    if (!url.search && HASHED_BUNDLE_FILE.test(path)) return 'static-cache-first';
    const v = url.searchParams.get('v');
    if (v === null) return 'static-network-first';
    return version && v === version ? 'static-cache-first' : 'static-network-only';
  }
  if (request.mode === 'navigate') {
    return startsWithAny(path, DOWNLOAD_PREFIXES) ? 'bypass' : 'navigate';
  }
  return 'bypass';
}

/**
 * Whether a response may be put into Cache Storage. Only static routes store
 * anything; this is the second lock on the same door.
 *
 * Browsers remove Set-Cookie from every response a worker can read, so the
 * stored copy never holds a cookie; the header is still checked for the
 * environments that expose it.
 *
 * @param {string} route - the result of routeRequest()
 * @param {string} url - the request URL
 * @param {{status: number, type?: string, cacheControl?: string, vary?: string, setCookie?: boolean}} response
 */
function mayStore(route, url, response) {
  if (route !== 'static-cache-first' && route !== 'static-network-first') return false;
  let path;
  try {
    path = new URL(url).pathname;
  } catch (e) {
    return false;
  }
  if (!path.startsWith('/static/') || isPrivatePath(path)) return false;
  if (!response || response.status !== 200) return false;
  if (response.type && response.type !== 'basic') return false;
  if (response.setCookie) return false;
  if (/\b(no-store|private)\b/i.test(response.cacheControl || '')) return false;
  if ((response.vary || '').trim() === '*') return false;
  return true;
}

// A worker from a release before this one was registered at /static/sw.js,
// with scope /static/, where it controlled no page. The browser's update
// check gives such a registration this file. It then removes itself and
// touches nothing; the page removes it as well (service-worker-client.js).
const isLeftoverScope = (scope) => {
  try {
    return new URL(scope).pathname !== '/';
  } catch (e) {
    return false;
  }
};
// Firefox's Local Network Access check blocks requests of a page from the
// public internet to a private address. A page that a worker answered counts
// there as being from wherever the page before it came. So on a Speakr with
// a private address, reached over HTTP/2, a page after a public one (the
// sign-in page of an SSO provider, a link in a web mail) loses many of its
// requests, and so do its reload and every Speakr page after it. A page that
// Firefox loads itself counts as being from the server's own address.
// Neither navigation preload nor a newly built Response changes this. Other
// browsers are not affected.
// The cost is the offline recorder: it is not shown when Firefox is online
// and only the server cannot be reached. So this applies only with the system
// setting firefox_direct_pages: the server then sets the flag in a line before
// this file (service_worker() in src/app.py).
const PAGES_LEFT_TO_BROWSER = self.SPEAKR_FIREFOX_DIRECT_PAGES === true
  && / Firefox\/\d/.test((self.navigator && self.navigator.userAgent) || '');

const LEFTOVER = isLeftoverScope(self.registration ? self.registration.scope : `${self.location.origin}/`);

const OFFLINE_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="robots" content="noindex">
<title>Offline - Speakr</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
         background: #f0f2f5; color: #1c1e21; display: flex; justify-content: center; align-items: center;
         min-height: 100vh; margin: 0; padding: 20px; box-sizing: border-box; text-align: center; }
  main { background: #fff; padding: 40px; border-radius: 8px; max-width: 28rem;
         box-shadow: 0 2px 4px rgba(0,0,0,.1), 0 8px 16px rgba(0,0,0,.1); }
  h1 { font-size: 24px; margin: 0 0 10px; }
  p { font-size: 16px; color: #606770; margin: 0 0 20px; }
  button { font: inherit; padding: 8px 20px; border-radius: 6px; border: 1px solid #8a8d91;
           background: transparent; color: inherit; cursor: pointer; }
  @media (prefers-color-scheme: dark) {
    body { background: #1c1e21; color: #e4e6eb; }
    main { background: #242526; }
    p { color: #b0b3b8; }
  }
</style>
</head>
<body>
<main id="speakr-offline">
  <h1>You are offline</h1>
  <p>Speakr cannot be reached. This page is loaded again when the connection is back.</p>
  <button type="button" onclick="location.reload()">Try again</button>
</main>
<script>
// The page is loaded again once the server answers: asked when the browser
// reports a connection, and every five seconds while the tab is visible (the
// server may have been the part that was away). The question is a HEAD
// request, which the worker leaves to the browser; any answer counts but a
// proxy's 502 or 504 (Speakr behind it is still away).
(function () {
  var asking = false;
  function ask() {
    if (asking) return;
    asking = true;
    fetch('/static/manifest.json', { method: 'HEAD', cache: 'no-store' })
      .then(function (r) { if (r.status === 502 || r.status === 504) asking = false; else location.reload(); })
      .catch(function () { asking = false; });
  }
  window.addEventListener('online', ask);
  setInterval(function () { if (document.visibilityState === 'visible') ask(); }, 5000);
})();
</script>
</body>
</html>`;

const offlineResponse = () => new Response(OFFLINE_HTML, {
  status: 503,
  statusText: 'Offline',
  headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' },
});

const responseFacts = (response) => ({
  status: response.status,
  type: response.type,
  cacheControl: response.headers.get('Cache-Control') || '',
  vary: response.headers.get('Vary') || '',
  setCookie: response.headers.has('Set-Cookie'),
});

// Static responses carry "Vary: Cookie" when the session was read; the file
// is the same for everyone, so Vary is ignored on lookup.
const MATCH = { ignoreVary: true };

const store = async (route, request, response) => {
  if (!mayStore(route, request.url, responseFacts(response))) return;
  try {
    const cache = await caches.open(CACHE_NAME);
    await cache.put(request, response);
  } catch (e) {
    // A full disk or a private window: the file is simply not kept.
  }
};

const cacheFirst = async (event, route) => {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(event.request, MATCH);
  if (cached) return cached;
  const response = await fetch(event.request);
  event.waitUntil(store(route, event.request, response.clone()));
  return response;
};

// #712: statuses of a server or proxy that is briefly away or overloaded.
// A 401, 403 or 404 is final and is passed through as it is.
const TRANSIENT_STATUSES = [408, 429, 500, 502, 503, 504];
// The header in which the server names the release of a static file.
const BUILD_HEADER = 'X-Speakr-Version';
// Waits before the second and the third try of a transient error, and the
// longest Retry-After the worker waits for; a longer one is not waited for.
const RETRY_DELAYS_MS = [500, 1500];
const MAX_RETRY_AFTER_MS = 3000;

// The release of each page (client) that this worker has seen, from the ?v=
// of the versioned static files the page asked for. A page asks for its
// stylesheets, loading.js and app.modular.js with ?v= before the modules
// they import. Held in memory only: a worker that was stopped and started
// again knows no page, and then serves no cached copy for an error status.
const clientReleases = new Map();
const MAX_CLIENTS = 100;

const noteClientRelease = (clientId, url) => {
  if (!clientId) return;
  let v;
  try {
    const parsed = new URL(url);
    if (parsed.origin !== self.location.origin || !parsed.pathname.startsWith('/static/')) return;
    v = parsed.searchParams.get('v');
  } catch (e) {
    return;
  }
  if (v === null) return;
  clientReleases.delete(clientId);
  clientReleases.set(clientId, v);
  if (clientReleases.size > MAX_CLIENTS) clientReleases.delete(clientReleases.keys().next().value);
};

/**
 * The cached copy of a file for a transient error status: only an HTTP 200
 * copy that the server marked as this worker's release, for a page of the
 * same release. A copy of another release, or for a page of another
 * release, would mix files of two builds in one page.
 */
const sameReleaseCopy = async (event) => {
  if (!VERSION || clientReleases.get(event.clientId) !== VERSION) return null;
  try {
    const cache = await caches.open(CACHE_NAME);
    const cached = await cache.match(event.request, MATCH);
    if (!cached || cached.status !== 200) return null;
    if (cached.headers.get(BUILD_HEADER) !== VERSION) return null;
    return cached;
  } catch (e) {
    return null;
  }
};

/** How long to wait before the next try, in ms; null when the response asks for a longer wait. */
const retryDelay = (response, attempt) => {
  const header = (response.headers.get('Retry-After') || '').trim();
  if (header) {
    let ms = /^\d+$/.test(header) ? Number(header) * 1000 : Date.parse(header) - Date.now();
    if (Number.isFinite(ms)) {
      ms = Math.max(0, ms);
      return ms <= MAX_RETRY_AFTER_MS ? ms : null;
    }
  }
  return RETRY_DELAYS_MS[attempt];
};

const sleep = (ms) => new Promise((resolve) => {
  if (typeof setTimeout === 'function') setTimeout(resolve, ms);
  else resolve();
});

const networkFirst = async (event, route) => {
  let response;
  try {
    response = await fetch(event.request);
  } catch (error) {
    // No network: the cached copy, as without the server.
    const cache = await caches.open(CACHE_NAME);
    const cached = await cache.match(event.request, MATCH);
    if (cached) return cached;
    throw error;
  }
  if (!TRANSIENT_STATUSES.includes(response.status)) {
    event.waitUntil(store(route, event.request, response.clone()));
    return response;
  }
  const copy = await sameReleaseCopy(event);
  if (copy) return copy;
  for (let attempt = 0; attempt < RETRY_DELAYS_MS.length; attempt += 1) {
    const delay = retryDelay(response, attempt);
    if (delay === null) break;
    await sleep(delay);
    let next;
    try {
      next = await fetch(event.request);
    } catch (e) {
      break;
    }
    response = next;
    if (!TRANSIENT_STATUSES.includes(response.status)) {
      event.waitUntil(store(route, event.request, response.clone()));
      return response;
    }
  }
  return response;
};

/**
 * The offline recorder, when this release's page and script are in the
 * cache; null otherwise (the "You are offline" page is answered then). Its
 * status is 503, as for the offline page, and it is never stored.
 */
const recorderResponse = async () => {
  if (!VERSION) return null;
  try {
    const cache = await caches.open(CACHE_NAME);
    const page = await cache.match(`${self.location.origin}${versioned(RECORDER_PAGE)}`, MATCH);
    if (!page) return null;
    if (!(await cache.match(`${self.location.origin}${versioned(RECORDER_SCRIPT)}`, MATCH))) return null;
    const html = (await page.text()).split(VERSION_MARK).join(encodeURIComponent(VERSION));
    return new Response(html, {
      status: 503,
      statusText: 'Offline',
      headers: {
        'Content-Type': 'text/html; charset=utf-8',
        'Cache-Control': 'no-store',
        'Content-Security-Policy': RECORDER_CSP,
      },
    });
  } catch (e) {
    return null;
  }
};

// A reverse proxy answers 502 or 504 while Speakr behind it is down; Speakr
// itself never does. Such an answer counts as no connection.
const GATEWAY_DOWN = [502, 504];

const navigate = async (event) => {
  let response;
  try {
    response = await fetch(event.request);
  } catch (error) {
    return (await recorderResponse()) || offlineResponse();
  }
  if (GATEWAY_DOWN.includes(response.status)) {
    const recorder = await recorderResponse();
    if (recorder) return recorder;
  }
  return response;
};

/**
 * Store the recorder's files of this release that the cache lacks. Asked
 * by the signed-in app after it has loaded. Resolves with the number of
 * files stored; a file that cannot be fetched is left out.
 */
const prepareRecorder = async (locale) => {
  if (!VERSION || LEFTOVER) return 0;
  const cache = await caches.open(CACHE_NAME);
  const stored = await Promise.all(recorderFiles(locale).map(async (path) => {
    const url = `${self.location.origin}${versioned(path)}`;
    try {
      if (await cache.match(url, MATCH)) return 0;
      const response = await fetch(url, { credentials: 'same-origin' });
      if (!mayStore('static-cache-first', url, responseFacts(response))) return 0;
      await cache.put(url, response);
      return 1;
    } catch (e) {
      return 0;
    }
  }));
  return stored.reduce((a, b) => a + b, 0);
};

const deleteCaches = async (keep) => {
  const names = await caches.keys();
  await Promise.all(names.filter((name) => name !== keep).map((name) => caches.delete(name)));
};

self.addEventListener('install', () => {
  // Nothing is fetched at install. The new worker takes over at once: static
  // URLs carry the release, so a page of the release before is not answered
  // with this release's files, nor the other way round.
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  if (LEFTOVER) {
    event.waitUntil(self.registration.unregister());
    return;
  }
  // Every cache of another release, and the caches of the workers before
  // this one (Speakr-cache-*), are deleted.
  event.waitUntil(deleteCaches(CACHE_NAME).then(() => self.clients.claim()));
});

self.addEventListener('fetch', (event) => {
  if (LEFTOVER) return;
  const request = event.request;

  // Sign-out: the caches are deleted when the request leaves the browser,
  // also when the page that follows never runs its part.
  if (request.method === 'POST') {
    try {
      const url = new URL(request.url);
      if (url.origin === self.location.origin && url.pathname === '/logout') {
        event.waitUntil(deleteCaches(null));
      }
    } catch (e) { /* not a URL the worker handles */ }
    return;
  }

  // A request the browser may answer from its own cache only (developer
  // tools) cannot be fetched by a worker.
  if (request.cache === 'only-if-cached' && request.mode !== 'same-origin') return;

  noteClientRelease(event.clientId, request.url);

  const route = routeRequest({
    method: request.method,
    url: request.url,
    mode: request.mode,
    destination: request.destination,
    range: request.headers.has('range'),
  }, self.location.origin, VERSION);

  if (route === 'navigate') {
    if (PAGES_LEFT_TO_BROWSER && self.navigator.onLine !== false) return;
    event.respondWith(navigate(event));
  } else if (route === 'static-cache-first') event.respondWith(cacheFirst(event, route));
  else if (route === 'static-network-first') event.respondWith(networkFirst(event, route));
  // bypass and static-network-only: no respondWith, the browser fetches it.
});

self.addEventListener('message', (event) => {
  if (LEFTOVER || !event.data) return;
  if (event.data.type === 'PREPARE_OFFLINE_RECORDER') {
    const locale = typeof event.data.locale === 'string' ? event.data.locale : 'en';
    const done = prepareRecorder(locale).then((stored) => {
      if (event.ports && event.ports[0]) event.ports[0].postMessage({ type: 'OFFLINE_RECORDER_READY', stored });
    }).catch(() => {});
    if (event.waitUntil) event.waitUntil(done);
    return;
  }
  if (event.data.type !== 'SIGN_OUT') return;
  // The worker keeps nothing in memory besides the constants above; the
  // caches are all it holds.
  const done = deleteCaches(null).then(() => {
    if (event.ports && event.ports[0]) event.ports[0].postMessage({ type: 'SIGNED_OUT' });
  });
  if (event.waitUntil) event.waitUntil(done);
});
