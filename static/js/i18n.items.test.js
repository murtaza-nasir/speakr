import { describe, it, expect, vi } from 'vitest';

// i18n.js is a classic script that sets window.i18n (see i18n.test.js).
async function load(translations, locale) {
    vi.resetModules();
    globalThis.window = globalThis;
    globalThis.dispatchEvent = () => true;
    if (typeof globalThis.CustomEvent === 'undefined') {
        globalThis.CustomEvent = class CustomEvent {
            constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
        };
    }
    globalThis.__I18N_BOOTSTRAP = { locale, translations };
    delete globalThis.__I18N_ASSET_VERSION;
    delete globalThis.i18n;
    delete globalThis.Vue;
    globalThis.fetch = async () => ({ ok: false, json: async () => ({}) });
    globalThis.localStorage = { getItem: () => null, setItem() {} };
    Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US' }, configurable: true, writable: true });
    globalThis.document = { querySelectorAll: () => [] };
    await import('./i18n.js');
    return globalThis.i18n;
}

const EN = { whatsNew: { releases: { '0_10_20': { 1: 'First', 2: 'Second' }, '0_10_21': { 1: 'Only English' } } } };
const DE = { whatsNew: { releases: { '0_10_20': { 1: 'Erstens', 2: 'Zweitens' } } } };

describe('i18n.items', () => {
    it('returns the strings of an object key in order', async () => {
        expect((await load({ en: EN, de: DE }, 'de')).items('whatsNew.releases.0_10_20')).toEqual(['Erstens', 'Zweitens']);
    });

    it('falls back to English when the language has no entry', async () => {
        expect((await load({ en: EN, de: DE }, 'de')).items('whatsNew.releases.0_10_21')).toEqual(['Only English']);
    });

    it('returns an empty list for a missing key', async () => {
        expect((await load({ en: EN, de: DE }, 'de')).items('whatsNew.releases.9_9_9')).toEqual([]);
    });

    it('accepts an array and skips anything that is not a string', async () => {
        const i18n = await load({ en: { list: ['a', 3, 'b', { x: 1 }] } }, 'en');
        expect(i18n.items('list')).toEqual(['a', 'b']);
    });
});

describe('i18n.keys', () => {
    it('lists the keys from the current language and English together', async () => {
        expect((await load({ en: EN, de: DE }, 'de')).keys('whatsNew.releases').sort()).toEqual(['0_10_20', '0_10_21']);
    });

    it('returns an empty list for a missing path or a string', async () => {
        const i18n = await load({ en: EN }, 'en');
        expect(i18n.keys('whatsNew.nothing')).toEqual([]);
        expect(i18n.keys('whatsNew.releases.0_10_20.1')).toEqual([]);
    });
});
