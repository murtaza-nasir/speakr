/**
 * The main page's server-provided configuration, in one place.
 *
 * templates/index.html carries the values in a single JSON blob
 * (#page-bootstrap), typed (booleans, numbers, the output-languages list).
 * Readers used to pull them out of the #app element's data-* attributes
 * one by one, comparing against the strings those render as ('True').
 * getPageConfig() is now the one read point: it prefers the JSON blob and
 * falls back to the dataset attributes (normalized to the same types), so
 * a page rendered without the blob still yields the same values.
 */

const BOOLEAN_KEYS = new Set([
    'useAsrEndpoint',
    'connectorSupportsDiarization',
    'connectorSupportsSpeakerCount',
    'connectorSupportsExactSpeakerCount',
    'connectorSupportsHotwords',
    'connectorSupportsInitialPrompt',
    'connectorSupportsLanguage',
    'enableAudioRemovedFilter',
    'enableFolders',
    'enableInternalSharing',
    'showTimestampsSimpleView',
    'editorAutosave',
    'showSpeakerStats',
    'serverRecordingChunks',
    'microphoneDisabled',
]);

const NUMBER_KEYS = new Set([
    'recordingMaxHours',
    'rememberCookieDays',
    'recordingChunkSeconds',
    'recordingVideoKbps',
]);

function toBoolean(raw) {
    if (typeof raw === 'boolean') return raw;
    if (typeof raw === 'string') return raw.toLowerCase() === 'true';
    return Boolean(raw);
}

/** Normalize a legacy #app dataset into the typed config shape. */
export function normalizeDatasetConfig(dataset) {
    const config = {};
    for (const [key, raw] of Object.entries(dataset || {})) {
        if (key === 'outputLanguages') {
            try {
                config[key] = JSON.parse(raw || '[]');
            } catch (_) {
                config[key] = [];
            }
        } else if (BOOLEAN_KEYS.has(key)) {
            config[key] = toBoolean(raw);
        } else if (NUMBER_KEYS.has(key)) {
            const value = Number(raw);
            config[key] = Number.isFinite(value) ? value : undefined;
        } else {
            config[key] = raw;
        }
    }
    return config;
}

let cachedDoc = null;
let cachedConfig = null;

/**
 * The page configuration for `doc` (the real document by default): the
 * #page-bootstrap JSON when the page carries it, else the #app dataset,
 * normalized. Parsed once per document; the values never change after the
 * page loads.
 */
export function getPageConfig(doc = document) {
    if (doc === cachedDoc && cachedConfig) return cachedConfig;
    let config = null;
    const blob = doc && typeof doc.getElementById === 'function'
        ? doc.getElementById('page-bootstrap')
        : null;
    if (blob && typeof blob.textContent === 'string' && blob.textContent.trim()) {
        try {
            config = JSON.parse(blob.textContent);
        } catch (_) {
            config = null; // a malformed blob falls back to the dataset
        }
    }
    if (!config || typeof config !== 'object') {
        const app = doc && typeof doc.getElementById === 'function'
            ? doc.getElementById('app')
            : null;
        config = normalizeDatasetConfig(app && app.dataset ? app.dataset : {});
    }
    cachedDoc = doc;
    cachedConfig = config;
    return config;
}

/** One config value by key (undefined when the page does not carry it). */
export function pageConfigValue(key, doc = document) {
    return getPageConfig(doc)[key];
}
