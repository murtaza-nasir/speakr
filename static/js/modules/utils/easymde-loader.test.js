import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { dispatchError, dispatchLoad, elementsOf, FakeDocument, flush } from './loader-test-harness.js';

let loadEasyMDE;

const injectedStylesheets = () => elementsOf('LINK', 'easymde.min.css');
const injectedScripts = () => elementsOf('SCRIPT', 'easymde.min.js');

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
