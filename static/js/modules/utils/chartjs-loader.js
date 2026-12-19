/**
 * Load the Chart.js bundle the first time the admin Statistics tab opens.
 *
 * The library is only needed for the charts on that tab, so the admin page
 * no longer loads it up front. The script is taken from the vendored static
 * files, with the release version as the query parameter when the page
 * exposes it, so a cached copy is still busted per release and the service
 * worker can answer it like any other static file.
 */

const SCRIPT_PATH = '/static/vendor/js/chart.umd.min.js';

// The single in-flight or finished load. Cleared again when a load fails so a
// later attempt can inject the script from scratch.
let pendingLoad = null;

function versionedUrl(path) {
    const meta = document.querySelector('meta[name="app-version"]');
    const version = meta && meta.getAttribute('content');
    return version ? `${path}?v=${encodeURIComponent(version)}` : path;
}

/**
 * Inject the Chart.js script if it is not loaded yet.
 *
 * Concurrent and repeated calls share one promise. It resolves with
 * `window.Chart` once the script has run. If the script fails to load, or
 * does not define `window.Chart`, the injected element is removed, the
 * shared promise is cleared and the promise rejects, so the next call tries
 * again.
 *
 * @returns {Promise<typeof window.Chart>}
 */
export function loadChartJs() {
    if (window.Chart) return Promise.resolve(window.Chart);
    if (pendingLoad) return pendingLoad;

    pendingLoad = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = versionedUrl(SCRIPT_PATH);
        script.async = true;

        const cleanup = () => {
            script.remove();
            pendingLoad = null;
        };

        script.addEventListener('load', () => {
            if (!window.Chart) {
                cleanup();
                reject(new Error('Chart.js did not define window.Chart'));
                return;
            }
            resolve(window.Chart);
        }, { once: true });

        script.addEventListener('error', () => {
            cleanup();
            reject(new Error(`Failed to load ${SCRIPT_PATH}`));
        }, { once: true });

        document.head.appendChild(script);
    });

    return pendingLoad;
}
