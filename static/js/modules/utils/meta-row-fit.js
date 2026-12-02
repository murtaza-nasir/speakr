/**
 * The metadata row above a recording (templates/themes/<theme>/detail-meta.html,
 * marked data-meta-row) stays on one line.
 *
 * When its chips do not fit, the chip marked data-meta-more is shown and the
 * facts marked data-meta-fact are filled into the room left, in order (the
 * processed date, the size, the file name): each fact is shown when the row
 * still fits with it, so a short fact after a long one that does not fit
 * stays on the line. The "More" chip opens a list of the hidden facts. When the row still does not fit
 * with every fact hidden, the row gets meta-row--tight, and the items marked
 * data-meta-shrink (the participants and the folder and tag chips) are
 * shortened with an ellipsis.
 *
 * The row is measured instead of switched at fixed widths because the room
 * the chips need depends on the recording, the language and the theme.
 *
 * Only the row's chips are measured: the popovers of the "More" and "Hints"
 * chips sit inside the row, and an open popover must not count as width.
 * After each fit the row sends a meta-row-fit event, so an open "More" list
 * shows the facts that are hidden now.
 */

export const HIDDEN_CLASS = 'meta-fact--hidden';
export const TIGHT_CLASS = 'meta-row--tight';
export const FIT_EVENT = 'meta-row-fit';

const px = (value) => parseFloat(value) || 0;

/**
 * True when the row's chips need more room than the row has. Each chip
 * counts at its border-box width. An absolutely positioned popover inside a
 * chip leaves that width unchanged, while it does add to scrollWidth.
 */
export function rowOverflows(row) {
    const view = row.ownerDocument.defaultView;
    const style = view.getComputedStyle(row);
    const room = row.clientWidth - px(style.paddingLeft) - px(style.paddingRight);
    let need = 0;
    let items = 0;
    for (const child of row.children) {
        const childStyle = view.getComputedStyle(child);
        if (childStyle.display === 'none' || childStyle.position === 'absolute'
            || childStyle.position === 'fixed') continue;
        need += child.getBoundingClientRect().width + px(childStyle.marginLeft) + px(childStyle.marginRight);
        items += 1;
    }
    if (items > 1) need += px(style.columnGap) * (items - 1);
    // Half a pixel for rounding: the widths are fractional, clientWidth is not.
    return need > room + 0.5;
}

/**
 * Show every fact the row has room for, in order, and the "More" chip for the
 * rest. Returns the number of hidden facts, or -1 when the row has no width
 * (not shown).
 */
export function fitMetaRow(row, measure = rowOverflows) {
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
        facts.forEach((fact) => fact.classList.add(HIDDEN_CLASS));
        hidden = facts.length;
        for (const fact of facts) {
            fact.classList.remove(HIDDEN_CLASS);
            if (measure(row)) fact.classList.add(HIDDEN_CLASS);
            else hidden -= 1;
        }
    }
    if (measure(row)) row.classList.add(TIGHT_CLASS);
    const CustomEventCtor = row.ownerDocument?.defaultView?.CustomEvent;
    if (CustomEventCtor && row.dispatchEvent) {
        row.dispatchEvent(new CustomEventCtor(FIT_EVENT, { bubbles: true, detail: { hidden } }));
    }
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
            // Chips added to or removed from the row, or a tag added to the
            // chip group. A popover opening inside a chip leaves the row as it is.
            const target = record.target;
            if (target.nodeType !== 1) continue;
            let row = null;
            if (target.matches('[data-meta-row]')) row = target;
            else if (target.hasAttribute('data-meta-shrink') && target.parentElement?.matches('[data-meta-row]')) {
                row = target.parentElement;
            }
            if (row && watched.has(row)) changed.add(row);
        }
        changed.forEach((row) => { observeChildren(row); refit(row); });
    }).observe(doc.body, { childList: true, subtree: true });
}
