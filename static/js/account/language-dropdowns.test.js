// The language dropdowns of Account: pinned options stay first, the
// selection survives the sort, the transcription select is refilled from
// the shared list keeping its value, and the interface select follows
// the locale in use.
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
    fillLanguageDropdowns, sortLanguageDropdowns, sortSelectOptionsAlphabetically,
    syncUILanguageDropdownToActiveLocale,
} from './language-dropdowns.js';

class FakeOption {
    constructor(value, text, { selected = false, dataset = {} } = {}) {
        this.value = value;
        this.textContent = text;
        this.selected = selected;
        this.dataset = dataset;
        this.parent = null;
    }
    remove() { if (this.parent) this.parent.removeChild(this); }
}

class FakeSelect {
    constructor(options = [], value = '') {
        this.options = [];
        this.value = value;
        options.forEach((o) => this.appendChild(o));
    }
    get firstChild() { return this.options[0] || null; }
    appendChild(o) {
        o.parent = this;
        if (!this.options.includes(o)) this.options.push(o);
        return o;
    }
    removeChild(o) {
        const i = this.options.indexOf(o);
        if (i >= 0) this.options.splice(i, 1);
        o.parent = null;
        return o;
    }
}

let elements;
let langOptions;

beforeEach(() => {
    elements = {};
    langOptions = [];
    globalThis.window = { i18n: undefined, SpeakrASRLanguages: undefined };
    globalThis.document = {
        getElementById: (id) => elements[id] || null,
        querySelectorAll: (sel) => (sel.startsWith('#output_language') ? langOptions : []),
        createElement: () => new FakeOption('', ''),
    };
});

afterEach(() => {
    delete globalThis.window;
    delete globalThis.document;
});

describe('sortSelectOptionsAlphabetically', () => {
    it('sorts by displayed text, pinned rows first, numeric aware, selection kept', () => {
        const pinned = new FakeOption('auto', 'Auto-detect', { dataset: { sortPin: 'top' } });
        const banana = new FakeOption('b', 'banana', { selected: true });
        const sel = new FakeSelect([
            banana, pinned,
            new FakeOption('a', 'Apple'),
            new FakeOption('c10', 'cherry 10'),
            new FakeOption('c2', 'cherry 2'),
        ]);
        sortSelectOptionsAlphabetically(sel, 'en');
        expect(sel.options.map((o) => o.value)).toEqual(['auto', 'a', 'b', 'c2', 'c10']);
        expect(sel.options.filter((o) => o.selected)).toEqual([banana]);
    });

    it('leaves a select with fewer than two options, and a missing one, alone', () => {
        const only = new FakeOption('a', 'Apple', { selected: true });
        const sel = new FakeSelect([only]);
        sortSelectOptionsAlphabetically(sel, 'en');
        expect(sel.options).toEqual([only]);
        expect(() => sortSelectOptionsAlphabetically(null, 'en')).not.toThrow();
    });
});

describe('syncUILanguageDropdownToActiveLocale', () => {
    it('selects the option of the locale in use', () => {
        const en = new FakeOption('en', 'English', { selected: true });
        const de = new FakeOption('de', 'Deutsch');
        elements.ui_language = new FakeSelect([en, de]);
        globalThis.window.i18n = { currentLocale: 'de' };
        syncUILanguageDropdownToActiveLocale();
        expect(en.selected).toBe(false);
        expect(de.selected).toBe(true);
    });

    it('leaves the dropdown alone for an unknown locale or without i18n', () => {
        const en = new FakeOption('en', 'English', { selected: true });
        elements.ui_language = new FakeSelect([en, new FakeOption('de', 'Deutsch')]);
        globalThis.window.i18n = { currentLocale: 'xx' };
        syncUILanguageDropdownToActiveLocale();
        expect(en.selected).toBe(true);
        globalThis.window.i18n = undefined;
        syncUILanguageDropdownToActiveLocale();
        expect(en.selected).toBe(true);
    });
});

describe('fillLanguageDropdowns', () => {
    it('refills the transcription select from the shared list and keeps its value', () => {
        const pinned = new FakeOption('auto', 'Auto-detect', { dataset: { sortPin: 'top' } });
        const stale = new FakeOption('zz', 'Stale');
        const sel = new FakeSelect([pinned, stale], 'fr');
        elements.transcription_language = sel;
        const setValueCalls = [];
        globalThis.window.SpeakrASRLanguages = {
            buildOptions: () => [
                { value: 'en', label: 'English' },
                { value: 'fr', label: 'French' },
                { value: 'de', label: 'German' },
            ],
            setValue: (select, value) => setValueCalls.push([select === sel, value]),
            outputLabel: (value, code) => `label:${value}:${code}`,
        };
        langOptions = [new FakeOption('en', 'old', { dataset: { langCode: 'en-US' } })];

        fillLanguageDropdowns('en');

        expect(sel.options.map((o) => o.value)).toEqual(['auto', 'en', 'fr', 'de']);
        expect(setValueCalls).toEqual([[true, 'fr']]);
        expect(langOptions[0].textContent).toBe('label:en:en-US');
    });

    it('does nothing without the shared list', () => {
        const sel = new FakeSelect([new FakeOption('en', 'English')], 'en');
        elements.transcription_language = sel;
        expect(() => fillLanguageDropdowns('en')).not.toThrow();
        expect(sel.options.map((o) => o.value)).toEqual(['en']);
    });
});

describe('sortLanguageDropdowns', () => {
    it('fills and sorts the three dropdowns in the locale in use', () => {
        globalThis.window.i18n = { currentLocale: 'en' };
        globalThis.window.SpeakrASRLanguages = {
            buildOptions: () => [
                { value: 'de', label: 'German' },
                { value: 'en', label: 'English' },
            ],
            setValue: () => {},
            outputLabel: () => '',
        };
        elements.transcription_language = new FakeSelect([new FakeOption('x', 'X')], 'en');
        elements.ui_language = new FakeSelect([
            new FakeOption('de', 'German'), new FakeOption('en', 'English'),
        ]);
        elements.output_language = new FakeSelect([
            new FakeOption('de', 'German'), new FakeOption('en', 'English'),
        ]);

        sortLanguageDropdowns();

        expect(elements.transcription_language.options.map((o) => o.value)).toEqual(['en', 'de']);
        expect(elements.ui_language.options.map((o) => o.value)).toEqual(['en', 'de']);
        expect(elements.output_language.options.map((o) => o.value)).toEqual(['en', 'de']);
    });
});
