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
    'liveText',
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

let cachedBlobText = null;
let cachedConfig = null;

/**
 * The page configuration for `doc` (the real document by default): the
 * #page-bootstrap JSON when the page carries it, else the #app dataset,
 * normalized. The parsed blob is cached and reused while its text is
 * unchanged, so a blob rewritten after load is picked up on the next read.
 */
export function getPageConfig(doc = document) {
    const blob = doc && typeof doc.getElementById === 'function'
        ? doc.getElementById('page-bootstrap')
        : null;
    const text = blob && typeof blob.textContent === 'string' ? blob.textContent : null;
    if (text && text.trim()) {
        if (text === cachedBlobText && cachedConfig) return cachedConfig;
        try {
            const parsed = JSON.parse(text);
            if (parsed && typeof parsed === 'object') {
                cachedBlobText = text;
                cachedConfig = parsed;
                return parsed;
            }
        } catch (_) {
            // a malformed blob falls back to the dataset below
        }
    }
    const app = doc && typeof doc.getElementById === 'function'
        ? doc.getElementById('app')
        : null;
    return normalizeDatasetConfig(app && app.dataset ? app.dataset : {});
}

/** One config value by key (undefined when the page does not carry it). */
export function pageConfigValue(key, doc = document) {
    return getPageConfig(doc)[key];
}
