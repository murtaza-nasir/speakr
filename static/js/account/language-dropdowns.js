// The language dropdowns of the Account page: how the selects are sorted
// alphabetically (pinned sentinel rows first, the selection kept), how the
// transcription language select is filled from the shared list
// (asr-languages.js), and how the interface-language select follows the
// locale the UI is actually rendering in. Moved from account/main.js so
// the rules can be tested without the page.

// Sort the option list of a <select> alphabetically by the displayed
// text, using the current locale's collation. The selected option is
// preserved across the reshuffle so the user's preference doesn't
// appear to "jump" to a different value. Options carrying
// `data-sort-pin="top"` stay anchored at the start (used for
// "Auto-detect" / "Default (model decides)" sentinel rows). All
// option `value` attributes are left untouched so this is fully
// backward-compatible — what changes is purely the visual order of
// the rendered <option> elements.
//
// NOTE: capturing the selected value via the HTMLOptionElement
// .selected property (and re-applying it the same way) is more
// robust than reading/writing select.value, because some browsers
// reset the selectedness when option nodes are detached + re-appended
// and select.value setter has historically been finicky in that
// window. Using .selected sidesteps that race entirely.
export function sortSelectOptionsAlphabetically(select, locale) {
    if (!select || select.options.length < 2) return;
    const opts = Array.from(select.options);
    const wasSelected = opts.find(o => o.selected) || null;
    const pinned = opts.filter(o => o.dataset.sortPin === 'top');
    const rest = opts.filter(o => o.dataset.sortPin !== 'top');
    const collator = new Intl.Collator(locale || 'en', { sensitivity: 'base', numeric: true });
    rest.sort((a, b) => collator.compare(a.textContent.trim(), b.textContent.trim()));
    // Detach all and re-attach in sorted order.
    while (select.firstChild) select.removeChild(select.firstChild);
    for (const o of pinned) select.appendChild(o);
    for (const o of rest)   select.appendChild(o);
    // Re-apply the previous selection. If nothing was selected (rare —
    // would only happen on a select with no `selected` attribute and
    // no JS-set value), leave the browser default (first option) alone.
    if (wasSelected) {
        Array.from(select.options).forEach(o => { o.selected = (o === wasSelected); });
    }
}

// Fill the Transcription language select from the shared list
// (asr-languages.js), with the names and the order of the upload
// options, and label the output languages in the current locale.
// The selected value is kept; a stored value outside the list stays
// as its own option, so a save never resets it.
export function fillLanguageDropdowns(locale) {
    const shared = window.SpeakrASRLanguages;
    if (!shared) return;
    const select = document.getElementById('transcription_language');
    if (select) {
        const stored = select.value;
        Array.from(select.options).forEach(o => { if (o.dataset.sortPin !== 'top') o.remove(); });
        for (const { value, label } of shared.buildOptions(locale)) {
            const opt = document.createElement('option');
            opt.value = value;
            opt.textContent = label;
            select.appendChild(opt);
        }
        shared.setValue(select, stored);
    }
    document.querySelectorAll('#output_language option[data-lang-code]').forEach(opt => {
        opt.textContent = shared.outputLabel(opt.value, opt.dataset.langCode, locale);
    });
}

export function sortLanguageDropdowns() {
    const locale = (window.i18n && window.i18n.currentLocale) || 'en';
    fillLanguageDropdowns(locale);
    ['ui_language', 'transcription_language', 'output_language'].forEach(id => {
        sortSelectOptionsAlphabetically(document.getElementById(id), locale);
    });
}

// Reconcile the Interface Language dropdown with whatever locale the
// UI is ACTUALLY rendering in. The DB column current_user.ui_language
// and the localStorage `preferredLanguage` value can drift apart
// (e.g. user switched languages on a different device, or an old
// session set localStorage before the DB existed). When they
// disagree, the UI follows localStorage but the <select> would
// still render based on the DB value — confusing because clicking
// the "actually rendering" language in the dropdown is then a no-op
// (no `change` event since the selection didn't move). Pull the
// dropdown into line with what the user is actually seeing.
export function syncUILanguageDropdownToActiveLocale() {
    const sel = document.getElementById('ui_language');
    if (!sel || !window.i18n) return;
    const active = window.i18n.currentLocale;
    // Only sync if the active locale is one of the dropdown's options
    // — otherwise leave the DB value alone (mismatched locale codes
    // can happen during locale-file additions).
    const match = Array.from(sel.options).find(o => o.value === active);
    if (match && !match.selected) {
        Array.from(sel.options).forEach(o => { o.selected = (o === match); });
    }
}
