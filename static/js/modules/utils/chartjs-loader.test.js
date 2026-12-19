import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

let loadChartJs;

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
    constructor({ version = '4.2.1' } = {}) {
        this.head = { children: [], appendChild: (element) => {
            element.parentNode = this.head;
            this.head.children.push(element);
            return element;
        } };
        this.meta = new FakeElement('meta');
        this.meta.setAttribute('name', 'app-version');
        if (version !== null) this.meta.setAttribute('content', version);
    }

    createElement(tagName) {
        return new FakeElement(tagName);
    }

    querySelector(selector) {
        return selector === 'meta[name="app-version"]' ? this.meta : null;
    }
}

const injectedScripts = () =>
    (globalThis.document.head.children || []).filter(
        (element) => element.tagName === 'SCRIPT' && String(element.src || '').includes('chart.umd.min.js'),
    );
const dispatchLoad = (script) => script.dispatchEvent({ type: 'load' });
const dispatchError = (script) => script.dispatchEvent({ type: 'error' });

beforeEach(async () => {
    vi.stubGlobal('document', new FakeDocument());
    vi.stubGlobal('window', {});
    vi.resetModules();
    ({ loadChartJs } = await import('./chartjs-loader.js'));
});

afterEach(() => {
    vi.unstubAllGlobals();
});

describe('loadChartJs', () => {
    it('injects one script for two concurrent calls', async () => {
        const first = loadChartJs();
        const second = loadChartJs();

        expect(second).toBe(first);
        expect(injectedScripts()).toHaveLength(1);
        expect(injectedScripts()[0].async).toBe(true);

        window.Chart = class Chart {};
        dispatchLoad(injectedScripts()[0]);
        await expect(first).resolves.toBe(window.Chart);
    });

    it('resolves with an already loaded Chart without injecting a script', async () => {
        const library = class Chart {};
        window.Chart = library;

        await expect(loadChartJs()).resolves.toBe(library);
        expect(injectedScripts()).toHaveLength(0);
    });

    it('uses the app version as the cache-busting query parameter', async () => {
        const loading = loadChartJs();

        expect(injectedScripts()[0].getAttribute('src')).toBe(
            '/static/vendor/js/chart.umd.min.js?v=4.2.1',
        );

        window.Chart = class Chart {};
        dispatchLoad(injectedScripts()[0]);
        await loading;
    });

    it('leaves the URL unversioned when the page exposes no version', async () => {
        vi.stubGlobal('document', new FakeDocument({ version: null }));
        vi.resetModules();
        ({ loadChartJs } = await import('./chartjs-loader.js'));

        const loading = loadChartJs();
        expect(injectedScripts()[0].getAttribute('src')).toBe('/static/vendor/js/chart.umd.min.js');

        window.Chart = class Chart {};
        dispatchLoad(injectedScripts()[0]);
        await loading;
    });

    it('resolves only after the script has run and defined window.Chart', async () => {
        const library = class Chart {};
        let settled = false;
        const loading = loadChartJs().then((value) => {
            settled = true;
            return value;
        });

        await flush();
        expect(settled).toBe(false);

        window.Chart = library;
        dispatchLoad(injectedScripts()[0]);

        await expect(loading).resolves.toBe(library);
        expect(injectedScripts()).toHaveLength(1);
    });

    it('rejects after a load error, removes the script and retries on the next call', async () => {
        const library = class Chart {};
        const failed = loadChartJs();
        dispatchError(injectedScripts()[0]);

        await expect(failed).rejects.toThrow('Failed to load');
        expect(injectedScripts()).toHaveLength(0);

        const retried = loadChartJs();
        expect(injectedScripts()).toHaveLength(1);

        window.Chart = library;
        dispatchLoad(injectedScripts()[0]);

        await expect(retried).resolves.toBe(library);
    });

    it('rejects when the script runs without defining window.Chart, then retries', async () => {
        const failed = loadChartJs();
        dispatchLoad(injectedScripts()[0]);

        await expect(failed).rejects.toThrow('did not define window.Chart');
        expect(injectedScripts()).toHaveLength(0);

        const retried = loadChartJs();
        await flush();
        expect(injectedScripts()).toHaveLength(1);

        window.Chart = class Chart {};
        dispatchLoad(injectedScripts()[0]);
        await expect(retried).resolves.toBe(window.Chart);
    });
});
