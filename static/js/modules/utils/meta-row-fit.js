/**
 * The metadata row above a recording (templates/themes/<theme>/detail-meta.html,
 * marked data-meta-row) stays on one line.
 *
 * When its chips do not fit, the facts marked data-meta-fact are hidden one
 * at a time from the end (the file name first, then the size and the
 * processed date), and the chip marked data-meta-more is shown in their
 * place; it opens a list of the hidden facts. When the row still does not fit
 * with every fact hidden, the row gets meta-row--tight, and the items marked
 * data-meta-shrink (the participants and the folder and tag chips) are
 * shortened with an ellipsis.
 *
 * The row is measured instead of switched at fixed widths because the room
 * the chips need depends on the recording, the language and the theme.
 */
import { overflows } from './tabs-bar-fit.js';

export const HIDDEN_CLASS = 'meta-fact--hidden';
export const TIGHT_CLASS = 'meta-row--tight';

/**
 * Hide as few facts as the row needs, from the end. Returns the number of
 * hidden facts, or -1 when the row has no width (not shown).
 */
export function fitMetaRow(row, measure = overflows) {
    if (!row.clientWidth) return -1;
    const facts = [...row.querySelectorAll('[data-meta-fact]')];
    const more = row.querySelector('[data-meta-more]');
    row.classList.remove(TIGHT_CLASS);
    facts.forEach((fact) => fact.classList.remove(HIDDEN_CLASS));
    if (more) more.classList.add(HIDDEN_CLASS);
    if (!measure(row)) return 0;
    let hidden = 0;
    if (more && facts.length) {
        more.classList.remove(HIDDEN_CLASS);
        for (let i = facts.length - 1; i >= 0 && measure(row); i -= 1) {
            facts[i].classList.add(HIDDEN_CLASS);
            hidden += 1;
        }
    }
    if (measure(row)) row.classList.add(TIGHT_CLASS);
    return hidden;
}

/** The hidden facts of a row, as { icon, text } for the "More" list. */
export function hiddenMetaFacts(row) {
    if (!row) return [];
    return [...row.querySelectorAll(`[data-meta-fact].${HIDDEN_CLASS}`)].map((fact) => ({
        icon: fact.querySelector('i')?.className || '',
        text: fact.getAttribute('title') || fact.textContent.trim(),
    }));
}

/**
 * Watch every [data-meta-row] in the document, now and when Vue adds one
 * later: a row is fitted again when its width or the width of one of its
 * chips changes, or when a chip is added or removed (another recording,
 * another tag).
 */
export function installMetaRowFit(doc = document) {
    const view = doc.defaultView;
    if (doc.__speakrMetaRowFit || !view || typeof view.ResizeObserver === 'undefined') return;
    doc.__speakrMetaRowFit = true;
    const watched = new Set();
    const observer = new view.ResizeObserver((entries) => {
        const rows = new Set();
        for (const entry of entries) {
            const row = entry.target.closest('[data-meta-row]');
            if (row) rows.add(row);
        }
        rows.forEach(refit);
    });
    const observeChildren = (row) => {
        for (const child of row.children) observer.observe(child);
    };
    const refit = (row) => {
        if (!row.isConnected) {
            observer.unobserve(row);
            for (const child of row.children) observer.unobserve(child);
            watched.delete(row);
            return;
        }
        fitMetaRow(row);
    };
    const watch = (row) => {
        if (watched.has(row)) return;
        watched.add(row);
        observer.observe(row);
        observeChildren(row);
        fitMetaRow(row);
    };
    const scan = (node) => {
        if (node.nodeType !== 1) return;
        if (node.matches('[data-meta-row]')) watch(node);
        node.querySelectorAll('[data-meta-row]').forEach(watch);
    };
    scan(doc.body);
    new view.MutationObserver((records) => {
        const changed = new Set();
        for (const record of records) {
            record.addedNodes.forEach(scan);
            const row = record.target.nodeType === 1 && record.target.closest('[data-meta-row]');
            if (row && watched.has(row)) changed.add(row);
        }
        changed.forEach((row) => { observeChildren(row); refit(row); });
    }).observe(doc.body, { childList: true, subtree: true });
}
