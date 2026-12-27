// The standalone header: its host seam (what account, admin and group
// management cannot do themselves: open a main-app dialog, offer the PWA
// install) and the setup names the shared header controls bind.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

let mod;
let clickHandler = null;

const ref = (value) => ({ value });

const fakeWindow = (extra = {}) => ({
    location: { href: '' },
    localStorage: { getItem: () => null, setItem: vi.fn() },
    speakrSaveTheme: vi.fn(),
    ...extra,
});

function headerDeps(overrides = {}) {
    const mounted = { current: null };
    const doc = {
        documentElement: { classList: { contains: (name) => name === 'dark' } },
        addEventListener: (type, fn) => { if (type === 'click') clickHandler = fn; },
    };
    const notifications = { unreadCount: ref(3), startNotificationPolling: vi.fn() };
    const deps = {
        ref,
        onMounted: (cb) => { mounted.current = cb; },
        t: (key) => key,
        host: mod.createStandaloneHeaderHost(fakeWindow()),
        useNotifications: () => notifications,
        installPageShortcuts: () => ({ openHelp: () => 'help' }),
        applyTheme: vi.fn(),
        document: doc,
        window: fakeWindow(),
        ...overrides,
    };
    return { deps, mounted, notifications, doc };
}

beforeAll(async () => {
    // The module installs its outside-click closer and tries to mount at
    // import; with no header element on this fake page, both steps stop.
    globalThis.window = globalThis;
    globalThis.document = {
        readyState: 'complete',
        documentElement: { classList: { contains: () => false, toggle: () => {}, remove: () => {}, add: () => {} } },
        getElementById: () => null,
        addEventListener: () => {},
        querySelectorAll: () => [],
        head: { appendChild: () => {} },
        createElement: () => ({}),
    };
    mod = await import('./global-header.js');
});

afterEach(() => {
    clickHandler = null;
    delete globalThis.fetch;
});

describe('createStandaloneHeaderHost', () => {
    it('offers no PWA install and opens the main app with each dialog query', () => {
        const win = fakeWindow();
        const host = mod.createStandaloneHeaderHost(win);
        expect(host.showInstallButton).toBe(false);
        expect(host.isPWAInstalled).toBe(true);
        expect(() => host.promptInstall()).not.toThrow();

        host.switchToUploadView();
        expect(win.location.href).toBe('/?upload=1');
        host.openSharesList();
        expect(win.location.href).toBe('/?open=shares');
        host.openColorSchemeModal();
        expect(win.location.href).toBe('/?open=appearance');
    });
});

describe('useGlobalHeader', () => {
    it('returns the names the shared controls bind, with the host spread last', () => {
        const { deps, notifications } = headerDeps();
        deps.t = (key) => `t:${key}`;
        const names = mod.useGlobalHeader(deps);
        expect(names.t).toBe(deps.t);
        expect(names.assistantName).toBe('Ambrose');
        expect(names.unreadCount).toBe(notifications.unreadCount);
        expect(names.isUserMenuOpen.value).toBe(false);
        expect(names.tokenBudget.value).toBeNull();
        expect(names.isDarkMode.value).toBe(true);
        expect(names.openShortcutsHelp()).toBe('help');
        expect(names.showInstallButton).toBe(false);
        expect(names.uiLocale()).toBeUndefined();
        expect(names.formatPercent(12.5)).toBe('12.5%');
        expect(names.formatPercent('junk')).toBe('0%');
    });

    it('takes the assistant name and number formats from the page window', () => {
        const win = fakeWindow({
            speakrAssistantName: 'Jeeves',
            i18n: { getIntlLocale: () => 'de-DE', formatPercent: (pct) => `fmt:${pct}` },
        });
        const { deps } = headerDeps({ window: win });
        const names = mod.useGlobalHeader(deps);
        expect(names.assistantName).toBe('Jeeves');
        expect(names.uiLocale()).toBe('de-DE');
        expect(names.formatPercent(7)).toBe('fmt:7');
    });

    it('toggleDarkMode flips the state, persists it and applies the theme', () => {
        const win = fakeWindow();
        const { deps } = headerDeps({ window: win });
        const names = mod.useGlobalHeader(deps);
        names.toggleDarkMode();
        expect(names.isDarkMode.value).toBe(false);
        expect(win.localStorage.setItem).toHaveBeenCalledWith('darkMode', false);
        expect(deps.applyTheme).toHaveBeenCalledWith(false);
        expect(win.speakrSaveTheme).toHaveBeenCalledWith('darkMode');
    });

    it('on mount starts polling, fetches the token budget and closes the menu on outside clicks', async () => {
        globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ remaining: 5 }) }));
        const { deps, mounted, notifications } = headerDeps();
        const names = mod.useGlobalHeader(deps);
        await mounted.current();
        expect(notifications.startNotificationPolling).toHaveBeenCalled();
        expect(names.tokenBudget.value).toEqual({ remaining: 5 });

        names.isUserMenuOpen.value = true;
        clickHandler({ target: { closest: () => null } });
        expect(names.isUserMenuOpen.value).toBe(false);

        names.isUserMenuOpen.value = true;
        clickHandler({ target: { closest: () => ({}) } });
        expect(names.isUserMenuOpen.value).toBe(true);
    });

    it('leaves the token budget hidden when its fetch fails', async () => {
        globalThis.fetch = vi.fn(async () => { throw new Error('down'); });
        const { deps, mounted } = headerDeps();
        const names = mod.useGlobalHeader(deps);
        await mounted.current();
        expect(names.tokenBudget.value).toBeNull();
    });
});
