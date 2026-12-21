/**
 * Shared CSRF helpers for the classic scripts and ES modules of the pages.
 *
 * A classic script: it sets window.SpeakrCsrf. csrf-refresh.js wraps the
 * manager and fetch interceptor around it, and modules/csrf.js imports it for
 * code paths that bypass the fetch interceptor (XMLHttpRequest uploads, for
 * example).
 */
(function (root) {
    'use strict';

    const TOKEN_URL = '/api/csrf-token';

    const globalWindow = () => (typeof window !== 'undefined' ? window : root);

    /** Read the current CSRF token from the page's meta tag (or null). */
    function getCsrfTokenFromMeta() {
        if (typeof document === 'undefined') return null;
        return document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || null;
    }

    /** Build a headers object carrying X-CSRFToken when present, merged with optional extra headers. */
    function csrfHeaders(extra = {}) {
        const token = getCsrfTokenFromMeta();
        return token ? { ...extra, 'X-CSRFToken': token } : { ...extra };
    }

    function updateMetaTag(token) {
        if (typeof document === 'undefined') return;
        const metaTag = document.querySelector('meta[name="csrf-token"]');
        if (metaTag) metaTag.setAttribute('content', token);
    }

    /**
     * Fetch a fresh token directly from the server, update the meta tag and
     * the Vue app's reactive token, and return it. Throws on failure.
     */
    async function requestFreshCsrfToken() {
        try {
            console.log('Refreshing CSRF token...');

            const win = globalWindow();
            const originalFetch = win.originalFetch || fetch;
            const response = await originalFetch(TOKEN_URL, {
                method: 'GET',
                credentials: 'same-origin',
                headers: {
                    'Accept': 'application/json'
                }
            });

            if (!response.ok) {
                throw new Error(`Failed to refresh CSRF token: ${response.status} ${response.statusText}`);
            }

            if (response.headers && typeof response.headers.get === 'function') {
                const contentType = response.headers.get('content-type');
                if (!contentType || !contentType.includes('application/json')) {
                    const text = await response.text();
                    throw new Error(`Expected JSON response but got ${contentType}. Response: ${text.substring(0, 200)}`);
                }
            }

            const data = await response.json();
            if (!data.csrf_token) {
                throw new Error('No CSRF token in response');
            }

            updateMetaTag(data.csrf_token);
            if (win.app && win.app.csrfToken !== undefined) {
                win.app.csrfToken = data.csrf_token;
            }

            console.log('CSRF token refreshed successfully');
            return data.csrf_token;
        } catch (error) {
            console.error('Failed to refresh CSRF token:', error);
            throw error;
        }
    }

    /**
     * Refresh the token through the shared CSRFManager when csrf-refresh.js is
     * loaded (so its cached token stays in sync and concurrent refreshes are
     * deduplicated), else directly from the server.
     */
    async function refreshCsrfToken() {
        const manager = globalWindow().csrfManager;
        if (manager && typeof manager.refreshToken === 'function') {
            return await manager.refreshToken();
        }
        return await requestFreshCsrfToken();
    }

    /**
     * Heuristic for "the server rejected our CSRF token": a 400/403 whose body
     * (JSON error message or HTML error page) mentions csrf/token.
     *
     * The server's CSRF handler says explicitly whether a fresh token can help
     * (`csrf_retryable`). A referrer failure cannot: the proxy strips or
     * rewrites the header on every request, so it is not treated as a token
     * rejection and the server's explanation reaches the user (#388).
     */
    function isCsrfRejection(status, responseText) {
        if (status !== 400 && status !== 403) return false;
        try {
            const data = JSON.parse(responseText || '');
            if (data && typeof data.csrf_retryable === 'boolean') return data.csrf_retryable;
        } catch (e) {
            // Not JSON; fall through to the text heuristic.
        }
        const text = (responseText || '').toLowerCase();
        return text.includes('csrf') || text.includes('token');
    }

    /**
     * Read a response body for the fetch interceptor's retry check.
     * JSON bodies use the server's csrf_retryable flag (or the error text);
     * non-JSON bodies fall back to the page text.
     */
    async function isCsrfResponseRejection(response) {
        if (!response || (response.status !== 400 && response.status !== 403)) return false;
        try {
            const errorData = await response.clone().json();
            if (typeof errorData.csrf_retryable === 'boolean') {
                return errorData.csrf_retryable;
            }
            const errorMessage = errorData.error || '';
            return errorMessage.toLowerCase().includes('csrf') ||
                errorMessage.toLowerCase().includes('token');
        } catch (jsonError) {
            const textResponse = await response.clone().text();
            return textResponse.toLowerCase().includes('csrf') ||
                textResponse.toLowerCase().includes('token');
        }
    }

    root.SpeakrCsrf = {
        TOKEN_URL,
        getCsrfTokenFromMeta,
        csrfHeaders,
        requestFreshCsrfToken,
        refreshCsrfToken,
        isCsrfRejection,
        isCsrfResponseRejection
    };
})(typeof window !== 'undefined' ? window : globalThis);
