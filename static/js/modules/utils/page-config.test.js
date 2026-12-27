// The main page's configuration: one JSON blob with typed values.
import { describe, it, expect, vi, afterEach } from 'vitest';
import { getPageConfig, pageConfigValue } from './page-config.js';

const fakeDoc = (blob = null) => ({
    getElementById: (id) => (id === 'page-bootstrap' && blob !== null ? { textContent: blob } : null),
});

describe('getPageConfig', () => {
    afterEach(() => { vi.restoreAllMocks(); });

    it('returns the typed values of the blob', () => {
        const values = {
            enableFolders: true,
            connectorSupportsLanguage: false,
            recordingMaxHours: 8.5,
            outputLanguages: [{ name: 'Spanish', code: 'es' }],
            currentUserId: '7',
        };
        const doc = fakeDoc(JSON.stringify(values));
        expect(getPageConfig(doc)).toEqual(values);
        expect(pageConfigValue('enableFolders', doc)).toBe(true);
    });

    it('reads a blob again when its text has changed', () => {
        expect(pageConfigValue('userLanguage', fakeDoc('{"userLanguage":"en"}'))).toBe('en');
        expect(pageConfigValue('userLanguage', fakeDoc('{"userLanguage":"de"}'))).toBe('de');
    });

    it('is empty without a blob, and names a blob that cannot be parsed in the console', () => {
        const error = vi.spyOn(console, 'error').mockImplementation(() => {});
        expect(getPageConfig(fakeDoc())).toEqual({});
        expect(getPageConfig(fakeDoc('  '))).toEqual({});
        expect(error).not.toHaveBeenCalled();
        expect(getPageConfig(fakeDoc('{"recordingMaxHours": Infinity}'))).toEqual({});
        expect(error).toHaveBeenCalledTimes(1);
    });
});
