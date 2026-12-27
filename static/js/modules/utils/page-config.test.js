// The main page's configuration seam: the JSON blob (typed values) is the
// delivery, the #app dataset is the legacy fallback, normalized to the
// same types so readers cannot tell which one served them.
import { describe, it, expect } from 'vitest';
import { getPageConfig, normalizeDatasetConfig, pageConfigValue } from './page-config.js';

function fakeDoc({ blob = null, dataset = {} } = {}) {
    return {
        getElementById: (id) => {
            if (id === 'page-bootstrap') return blob === null ? null : { textContent: blob };
            if (id === 'app') return dataset === null ? null : { dataset };
            return null;
        },
    };
}

describe('getPageConfig', () => {
    it('returns the typed JSON blob when the page carries one', () => {
        const doc = fakeDoc({
            blob: JSON.stringify({
                enableFolders: true,
                connectorSupportsLanguage: false,
                recordingMaxHours: 8.5,
                outputLanguages: [{ name: 'Spanish', code: 'es' }],
                currentUserId: '7',
            }),
            dataset: { enableFolders: 'False', currentUserId: '99' },
        });
        const config = getPageConfig(doc);
        expect(config.enableFolders).toBe(true);
        expect(config.connectorSupportsLanguage).toBe(false);
        expect(config.recordingMaxHours).toBe(8.5);
        expect(config.outputLanguages).toEqual([{ name: 'Spanish', code: 'es' }]);
        expect(config.currentUserId).toBe('7');
        expect(pageConfigValue('enableFolders', doc)).toBe(true);
    });

    it('falls back to the dataset, normalized, when there is no blob', () => {
        const doc = fakeDoc({
            dataset: {
                enableFolders: 'True',
                serverRecordingChunks: 'true',
                microphoneDisabled: 'False',
                recordingChunkSeconds: '5',
                rememberCookieDays: '30',
                outputLanguages: '[{"name":"French"}]',
                currentUserId: '7',
                userLanguage: 'de',
            },
        });
        const config = getPageConfig(doc);
        expect(config.enableFolders).toBe(true);
        expect(config.serverRecordingChunks).toBe(true);
        expect(config.microphoneDisabled).toBe(false);
        expect(config.recordingChunkSeconds).toBe(5);
        expect(config.rememberCookieDays).toBe(30);
        expect(config.outputLanguages).toEqual([{ name: 'French' }]);
        expect(config.currentUserId).toBe('7');
        expect(config.userLanguage).toBe('de');
    });

    it('falls back to the dataset when the blob is malformed or empty', () => {
        const bad = fakeDoc({ blob: '{not json', dataset: { enableFolders: 'True' } });
        expect(getPageConfig(bad).enableFolders).toBe(true);
        const empty = fakeDoc({ blob: '  ', dataset: { enableFolders: 'True' } });
        expect(getPageConfig(empty).enableFolders).toBe(true);
    });

    it('returns an empty config without a blob or an #app element', () => {
        expect(getPageConfig(fakeDoc({ dataset: null }))).toEqual({});
    });
});

describe('normalizeDatasetConfig', () => {
    it('tolerates a broken output-languages value and non-finite numbers', () => {
        const config = normalizeDatasetConfig({
            outputLanguages: 'broken',
            recordingMaxHours: 'soon',
        });
        expect(config.outputLanguages).toEqual([]);
        expect(config.recordingMaxHours).toBeUndefined();
    });
});
