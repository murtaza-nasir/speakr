/**
 * Load the EasyMDE stylesheet and bundle the first time an editor opens.
 *
 * The library is only needed once someone edits a summary, notes or the
 * recording notes, so the page no longer loads its assets up front. The
 * stylesheet and the script are taken from the vendored static files, with
 * the release version as the query parameter when the page exposes it, so a
 * cached copy is still busted per release and the service worker can answer
 * it like any other static file.
 */

const STYLESHEET_PATH = '/static/vendor/css/easymde.min.css';
const SCRIPT_PATH = '/static/vendor/js/easymde.min.js';

// The single in-flight or finished load. Cleared again when a load fails so a
// later attempt can inject the assets from scratch.
let pendingLoad = null;

function versionedUrl(path) {
    const meta = document.querySelector('meta[name="app-version"]');
    const version = meta && meta.getAttribute('content');
    return version ? `${path}?v=${encodeURIComponent(version)}` : path;
}

/**
 * Inject the EasyMDE stylesheet and script if they are not loaded yet.
 *
 * Concurrent and repeated calls share one promise. It resolves with
 * `window.EasyMDE` once the script has run. If the script fails to load, or
 * does not define `window.EasyMDE`, the injected elements are removed, the
 * shared promise is cleared and the promise rejects, so the next call tries
 * again.
 *
 * @returns {Promise<typeof window.EasyMDE>}
 */
export function loadEasyMDE() {
    if (window.EasyMDE) return Promise.resolve(window.EasyMDE);
    if (pendingLoad) return pendingLoad;

    const injected = [];

    pendingLoad = new Promise((resolve, reject) => {
        const stylesheet = document.createElement('link');
        stylesheet.rel = 'stylesheet';
        stylesheet.href = versionedUrl(STYLESHEET_PATH);
        injected.push(stylesheet);
        document.head.appendChild(stylesheet);

        const script = document.createElement('script');
        script.src = versionedUrl(SCRIPT_PATH);
        script.async = true;
        injected.push(script);

        const cleanup = () => {
            injected.forEach((element) => element.remove());
            pendingLoad = null;
        };

        script.addEventListener('load', () => {
            if (!window.EasyMDE) {
                cleanup();
                reject(new Error('EasyMDE did not define window.EasyMDE'));
                return;
            }
            resolve(window.EasyMDE);
        }, { once: true });

        script.addEventListener('error', () => {
            cleanup();
            reject(new Error(`Failed to load ${SCRIPT_PATH}`));
        }, { once: true });

        document.head.appendChild(script);
    });

    return pendingLoad;
}
