/**
 * CSRF token helpers for code paths that bypass the fetch interceptor
 * in csrf-refresh.js.
 *
 * Flask-WTF's default WTF_CSRF_TIME_LIMIT is one hour, so the token in
 * the page's meta tag goes stale during long recordings or laptop
 * sleep (the 45-minute setInterval refresh in csrf-refresh.js does not
 * fire in throttled / suspended background tabs). The fetch interceptor
 * recovers from this transparently, but XMLHttpRequest callers (e.g.
 * the upload path in composables/upload.js, which needs XHR for upload
 * progress events) read the meta tag directly and would send the
 * expired token, getting a 400 back. These helpers give such callers
 * the same refresh-before-send / retry-on-rejection behaviour.
 *
 * The implementation lives in static/js/csrf-core.js so the classic
 * scripts and these modules share one copy.
 */

import '../csrf-core.js';

const csrfCore = () => (typeof window !== 'undefined' && window.SpeakrCsrf) || globalThis.SpeakrCsrf;

/** Read the current CSRF token from the page's meta tag (or null). */
export function getCsrfTokenFromMeta() {
    return csrfCore().getCsrfTokenFromMeta();
}

/** Build a headers object carrying X-CSRFToken when present, merged with optional extra headers. */
export function csrfHeaders(extra = {}) {
    return csrfCore().csrfHeaders(extra);
}

/**
 * Fetch a fresh CSRF token from the server.
 *
 * Prefers the shared CSRFManager from csrf-refresh.js (so its cached
 * token stays in sync and concurrent refreshes are deduplicated), with
 * a direct call to /api/csrf-token as fallback for contexts where
 * csrf-refresh.js is not loaded. Throws on failure.
 */
export async function fetchFreshCsrfToken() {
    return await csrfCore().refreshCsrfToken();
}

/**
 * Best-effort fresh token for an outgoing upload. A refresh failure
 * (offline, server hiccup) must not block the upload attempt itself,
 * so this falls back to whatever the meta tag currently holds.
 */
export async function getUploadCsrfToken() {
    try {
        return await fetchFreshCsrfToken();
    } catch (error) {
        console.warn('[CSRF] Token refresh failed, falling back to meta tag token:', error);
        return getCsrfTokenFromMeta();
    }
}

/**
 * Heuristic for "the server rejected our CSRF token", mirroring the
 * detection in csrf-refresh.js's fetch interceptor: a 400/403 whose
 * body (JSON error message or HTML error page) mentions csrf/token.
 *
 * The server's CSRF handler says explicitly whether a fresh token can
 * help (`csrf_retryable`). A referrer failure cannot: the proxy strips or
 * rewrites the header on every request, so it is not treated as a token
 * rejection and the server's explanation reaches the user (#388).
 */
export function isCsrfRejection(status, responseText) {
    return csrfCore().isCsrfRejection(status, responseText);
}
