import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

let loadEasyMDE;

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

/** Minimal element the loader can create, append, listen to and remove. */
class FakeElement {
    constructor(tagName) {
        this.tagName = tagName.toUpperCase();
        this.attributes = {};
        this.listeners = {};
        this.parentNode = null;
    }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }

    getAttribute(name) {
        if (name in this.attributes) return this.attributes[name];
        return name in this ? this[name] : null;
    }

    addEventListener(type, listener) {
        (this.listeners[type] ||= []).push(listener);
    }

    dispatchEvent(event) {
        for (const listener of this.listeners[event.type] || []) listener(event);
    }

    remove() {
        if (!this.parentNode) return;
        const index = this.parentNode.children.indexOf(this);
        if (index >= 0) this.parentNode.children.splice(index, 1);
        this.parentNode = null;
    }
}

/** The parts of a document the loader touches. */
class FakeDocument {
    constructor() {
        this.head = { children: [], appendChild: (element) => {
            element.parentNode = this.head;
            this.head.children.push(element);
            return element;
        } };
        this.meta = new FakeElement('meta');
        this.meta.setAttribute('name', 'app-version');
        this.meta.setAttribute('content', '4.2.1');
    }

    createElement(tagName) {
        return new FakeElement(tagName);
    }

    querySelector(selector) {
        return selector === 'meta[name="app-version"]' ? this.meta : null;
    }
}

const elementsOf = (tagName, marker) =>
    (globalThis.document.head.children || []).filter(
        (element) => element.tagName === tagName && String(element.href || element.src || '').includes(marker),
    );

const injectedStylesheets = () => elementsOf('LINK', 'easymde.min.css');
const injectedScripts = () => elementsOf('SCRIPT', 'easymde.min.js');
const dispatchLoad = (script) => script.dispatchEvent({ type: 'load' });
const dispatchError = (script) => script.dispatchEvent({ type: 'error' });

beforeEach(async () => {
    vi.stubGlobal('document', new FakeDocument());
    vi.stubGlobal('window', {});
    vi.resetModules();
    ({ loadEasyMDE } = await import('./easymde-loader.js'));
});

afterEach(() => {
    vi.unstubAllGlobals();
});

describe('loadEasyMDE', () => {
    it('injects one stylesheet and one script for two concurrent calls', async () => {
        const first = loadEasyMDE();
        const second = loadEasyMDE();

        expect(second).toBe(first);
        expect(injectedStylesheets()).toHaveLength(1);
        expect(injectedScripts()).toHaveLength(1);

        window.EasyMDE = class EasyMDE {};
        dispatchLoad(injectedScripts()[0]);
        await first;
    });

    it('uses the app version as the cache-busting query parameter', async () => {
        const loading = loadEasyMDE();

        expect(injectedStylesheets()[0].getAttribute('href')).toBe('/static/vendor/css/easymde.min.css?v=4.2.1');
        expect(injectedScripts()[0].getAttribute('src')).toBe('/static/vendor/js/easymde.min.js?v=4.2.1');

        window.EasyMDE = class EasyMDE {};
        dispatchLoad(injectedScripts()[0]);
        await loading;
    });

    it('resolves with the library only after the script has run', async () => {
        const library = class EasyMDE {};
        let settled = false;
        const loading = loadEasyMDE().then((value) => {
            settled = true;
            return value;
        });

        await flush();
        expect(settled).toBe(false);

        window.EasyMDE = library;
        dispatchLoad(injectedScripts()[0]);

        await expect(loading).resolves.toBe(library);
        expect(injectedStylesheets()).toHaveLength(1);
        expect(injectedScripts()).toHaveLength(1);
    });

    it('rejects after a load error, removes the injected assets and retries on the next call', async () => {
        const library = class EasyMDE {};
        const failed = loadEasyMDE();
        dispatchError(injectedScripts()[0]);

        await expect(failed).rejects.toThrow('Failed to load');
        expect(injectedStylesheets()).toHaveLength(0);
        expect(injectedScripts()).toHaveLength(0);

        const retried = loadEasyMDE();
        expect(injectedStylesheets()).toHaveLength(1);
        expect(injectedScripts()).toHaveLength(1);

        window.EasyMDE = library;
        dispatchLoad(injectedScripts()[0]);

        await expect(retried).resolves.toBe(library);
    });

    it('rejects when the script runs without defining window.EasyMDE, then retries', async () => {
        const failed = loadEasyMDE();
        dispatchLoad(injectedScripts()[0]);

        await expect(failed).rejects.toThrow('did not define window.EasyMDE');
        expect(injectedStylesheets()).toHaveLength(0);
        expect(injectedScripts()).toHaveLength(0);

        const retried = loadEasyMDE();
        await flush();
        expect(injectedScripts()).toHaveLength(1);
        window.EasyMDE = class EasyMDE {};
        dispatchLoad(injectedScripts()[0]);
        await expect(retried).resolves.toBe(window.EasyMDE);
    });
});
