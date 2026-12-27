/**
 * The page header outside the main app (account, admin, group management).
 *
 * The controls on the right of the header are one template,
 * components/header-controls.html, shared with the main app. The main app
 * renders it inside its own Vue app; this file mounts a small Vue app on
 * page-header.html that supplies the same names, so every page shows the
 * same header and menu. Actions that open a dialog only the main app has
 * (a new recording, the shared transcripts list, the colour scheme) open the
 * main app with that dialog.
 */

import { useNotifications } from './modules/composables/notifications.js';
import { installCloseOutside } from './modules/utils/close-outside.js';
import { savedColorScheme } from './modules/utils/theme-defaults.js';
import { installPageShortcuts } from './modules/utils/shortcut-help.js';

if (typeof document !== 'undefined') installCloseOutside();

const SCHEMES = ['blue', 'emerald', 'purple', 'rose', 'amber', 'teal'];

function applyTheme(dark, doc = document, win = window) {
    const root = doc.documentElement;
    root.classList.toggle('dark', dark);
    SCHEMES.forEach(s => root.classList.remove(`theme-light-${s}`, `theme-dark-${s}`));
    const scheme = savedColorScheme(win);
    if (scheme !== 'blue') root.classList.add(`theme-${dark ? 'dark' : 'light'}-${scheme}`);
}

/**
 * The standalone header still needs Vue: the controls it mounts are the
 * shared components/header-controls.html template, a Vue template shared
 * verbatim with the main app, so dropping the runtime here would mean
 * forking that template. A page that already loaded Vue skips the script.
 */
export function ensureVue(win = window, doc = document) {
    if (win.Vue) return Promise.resolve();
    return new Promise((resolve, reject) => {
        const script = doc.createElement('script');
        script.src = '/static/vendor/js/vue.global.js'; // the build saves the production Vue under this name
        script.onload = resolve;
        script.onerror = reject;
        doc.head.appendChild(script);
    });
}

export function waitForTranslations(timeoutMs, win = window) {
    const i18n = win.i18n;
    if (!i18n || i18n.isReady || !i18n.ready) return Promise.resolve();
    return Promise.race([i18n.ready, new Promise(resolve => setTimeout(resolve, timeoutMs))]);
}

/**
 * What this standalone header cannot do itself, named at the seam instead
 * of as stray stubs in the setup: actions that open a dialog only the main
 * app has open the main app with that dialog, and installing the PWA is
 * offered from the main app only. The main app's own header renders these
 * through its Vue app and does not use this host.
 */
export function createStandaloneHeaderHost(win = window) {
    const openInMainApp = (query) => { win.location.href = `/?${query}`; };
    return {
        switchToUploadView: () => openInMainApp('upload=1'),
        openSharesList: () => openInMainApp('open=shares'),
        openColorSchemeModal: () => openInMainApp('open=appearance'),
        showInstallButton: false,
        isPWAInstalled: true,
        promptInstall: () => {},
    };
}

/**
 * The names components/header-controls.html binds, for the standalone
 * header: the user menu, the notifications, the theme and the token
 * budget. deps: { ref, onMounted, t, host } plus the page's window and
 * document (defaulting to the globals) and, for tests, factories for the
 * notifications, the page shortcuts and the theme application. The
 * window names it reads (speakrAssistantName, i18n, speakrSaveTheme) stay
 * the delivery seam for the page bootstrap.
 */
export function useGlobalHeader(deps) {
    const { ref, onMounted, t, host } = deps;
    const makeNotifications = deps.useNotifications || useNotifications;
    const installShortcuts = deps.installPageShortcuts || installPageShortcuts;
    const applyThemeFn = deps.applyTheme || applyTheme;
    const doc = deps.document || document;
    const win = deps.window || window;

    const notifications = makeNotifications({}, { t });
    const isUserMenuOpen = ref(false);
    const tokenBudget = ref(null);
    const isDarkMode = ref(doc.documentElement.classList.contains('dark'));

    const toggleDarkMode = () => {
        isDarkMode.value = !isDarkMode.value;
        win.localStorage.setItem('darkMode', isDarkMode.value);
        applyThemeFn(isDarkMode.value, doc, win);
        if (win.speakrSaveTheme) win.speakrSaveTheme('darkMode');
    };
    // The keys of every page: the help and navigation
    const { openHelp: openShortcutsHelp } = installShortcuts({ t, win, doc });

    onMounted(async () => {
        notifications.startNotificationPolling();
        doc.addEventListener('click', (event) => {
            if (!isUserMenuOpen.value) return;
            if (event.target.closest('[data-user-menu-toggle], [data-user-menu-dropdown]')) return;
            isUserMenuOpen.value = false;
        });
        try {
            const response = await fetch('/api/user/token-budget');
            if (response.ok) tokenBudget.value = await response.json();
        } catch (_) { /* the indicator stays hidden */ }
    });

    return {
        t,
        // The assistant's name for the Ask button (includes/i18n_bootstrap.html)
        assistantName: win.speakrAssistantName || 'Ambrose',
        // components/header-controls.html formats numbers with this (#480)
        uiLocale: () => win.i18n?.getIntlLocale?.(),
        formatPercent: (pct, options) => (win.i18n?.formatPercent ? win.i18n.formatPercent(pct, options) : `${Math.round((Number(pct) || 0) * 10) / 10}%`),
        ...notifications,
        isUserMenuOpen,
        tokenBudget,
        isDarkMode,
        toggleDarkMode,
        openShortcutsHelp,
        ...host,
    };
}

/**
 * Mount the header app on its element, or put the server-rendered header
 * back when the mount produced nothing. A template that fails to compile
 * would leave an empty header; keep the server-rendered one instead and
 * say why in the console.
 */
export function mountOrRestoreHeader(el, app) {
    const serverRendered = el.innerHTML;
    try {
        app.mount(el);
    } catch (error) {
        console.error('[global-header] could not mount:', error);
    }
    if (!el.hasAttribute('data-v-app') || el.childElementCount === 0) {
        console.error('[global-header] mount produced no header; restoring the server-rendered one');
        try { app.unmount(); } catch (_) { /* not mounted */ }
        el.innerHTML = serverRendered;
        el.setAttribute('data-v-app', '');
        return false;
    }
    return true;
}

export async function mountGlobalHeader(el, deps = {}) {
    const win = deps.window || window;
    const doc = deps.document || document;
    if (!el || el.dataset.mounted) return;
    el.dataset.mounted = '1';
    await (deps.ensureVue || ensureVue)(win, doc);
    const { createApp, ref, onMounted } = win.Vue;

    // Mount with the translations in place, so the labels appear once and
    // already translated. A page that never initialises i18n still gets its
    // header after a short wait; the labels then update when it does.
    await (deps.waitForTranslations || waitForTranslations)(1500, win);
    const localeVersion = ref(0);
    win.addEventListener('localeChanged', () => { localeVersion.value++; });
    win.addEventListener('i18nReady', () => { localeVersion.value++; });
    const t = (key, params) => {
        localeVersion.value; // dependency, so labels follow the locale
        const i18n = win.i18n;
        return i18n && i18n.t ? i18n.t(key, params || {}) : key;
    };

    const app = createApp({
        setup: () => useGlobalHeader({
            ref, onMounted, t,
            host: deps.host || createStandaloneHeaderHost(win),
            window: win, document: doc,
            useNotifications: deps.useNotifications,
            installPageShortcuts: deps.installPageShortcuts,
            applyTheme: deps.applyTheme,
        }),
    });
    app.config.compilerOptions.delimiters = ['${', '}'];
    mountOrRestoreHeader(el, app);
}

if (typeof document !== 'undefined') {
    const startGlobalHeader = () => mountGlobalHeader(document.getElementById('global-header'));
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', startGlobalHeader);
    } else {
        startGlobalHeader();
    }
}
