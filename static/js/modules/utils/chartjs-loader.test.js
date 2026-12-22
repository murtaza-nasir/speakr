import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { dispatchError, dispatchLoad, elementsOf, FakeDocument, flush } from './loader-test-harness.js';

let loadChartJs;

const injectedScripts = () => elementsOf('SCRIPT', 'chart.umd.min.js');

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
