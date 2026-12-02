/**
 * Unit tests for meta-row-fit.js: the metadata row above a recording stays
 * on one line by hiding file facts from the end.
 */
import { describe, it, expect } from 'vitest';
import { HIDDEN_CLASS, TIGHT_CLASS, fitMetaRow, hiddenMetaFacts, rowOverflows } from './meta-row-fit.js';

function el(attrs = {}, { title = '', icon = '', text = '' } = {}) {
    const classes = new Set();
    return {
        attrs,
        classes,
        classList: {
            add: (...n) => n.forEach((c) => classes.add(c)),
            remove: (...n) => n.forEach((c) => classes.delete(c)),
            contains: (c) => classes.has(c),
        },
        getAttribute: (name) => (name === 'title' ? title : null),
        querySelector: (sel) => (sel === 'i' && icon ? { className: icon } : null),
        textContent: text,
    };
}

// A row whose chips need `fixed` px plus the width of each shown fact,
// plus `moreWidth` while the "More" chip is shown.
function fakeRow({ width = 500, fixed = 300, facts = [80, 60, 120], moreWidth = 30, more = true } = {}) {
    const factEls = facts.map((w, i) => Object.assign(el({}, { title: `fact ${i}`, icon: `icon-${i}` }), { w }));
    const moreEl = more ? el() : null;
    const row = el();
    row.clientWidth = width;
    row.querySelectorAll = (sel) => (sel.startsWith('[data-meta-fact]')
        ? factEls.filter((f) => (sel.includes(HIDDEN_CLASS) ? f.classes.has(HIDDEN_CLASS) : true))
        : []);
    row.querySelector = (sel) => (sel === '[data-meta-more]' ? moreEl : null);
    row.need = () => fixed
        + factEls.filter((f) => !f.classes.has(HIDDEN_CLASS)).reduce((s, f) => s + f.w, 0)
        + (moreEl && !moreEl.classes.has(HIDDEN_CLASS) ? moreWidth : 0);
    return { row, factEls, moreEl };
}
const measure = (row) => row.need() > row.clientWidth;

describe('metadata row fit', () => {
    it('hides nothing and keeps the More chip hidden when the row fits', () => {
        const { row, factEls, moreEl } = fakeRow({ width: 600 });
        expect(fitMetaRow(row, measure)).toBe(0);
        expect(factEls.some((f) => f.classes.has(HIDDEN_CLASS))).toBe(false);
        expect(moreEl.classes.has(HIDDEN_CLASS)).toBe(true);
    });

    it('keeps the facts that fit in order and shows More for the rest', () => {
        const { row, factEls, moreEl } = fakeRow({ width: 450 });
        // 300 + 80 + 60 + 30 (More) = 470 > 450, so two facts go
        expect(fitMetaRow(row, measure)).toBe(2);
        expect(factEls.map((f) => f.classes.has(HIDDEN_CLASS))).toEqual([false, true, true]);
        expect(moreEl.classes.has(HIDDEN_CLASS)).toBe(false);
        expect(row.classes.has(TIGHT_CLASS)).toBe(false);
    });

    it('keeps a short fact that fits after a long one that does not', () => {
        // 300 + 30 (More) + 80 = 410; the 200 does not fit in 520, the 60 does
        const { row, factEls } = fakeRow({ width: 520, facts: [80, 200, 60] });
        expect(fitMetaRow(row, measure)).toBe(1);
        expect(factEls.map((f) => f.classes.has(HIDDEN_CLASS))).toEqual([false, true, false]);
        expect(hiddenMetaFacts(row)).toEqual([{ icon: 'icon-1', text: 'fact 1' }]);
    });

    it('shows every fact again when the row grows', () => {
        const { row, factEls } = fakeRow({ width: 450 });
        fitMetaRow(row, measure);
        row.clientWidth = 700;
        expect(fitMetaRow(row, measure)).toBe(0);
        expect(factEls.some((f) => f.classes.has(HIDDEN_CLASS))).toBe(false);
    });

    it('marks the row tight when it does not fit with every fact hidden', () => {
        const { row } = fakeRow({ width: 250 });
        expect(fitMetaRow(row, measure)).toBe(3);
        expect(row.classes.has(TIGHT_CLASS)).toBe(true);
    });

    it('does nothing for a row with no width', () => {
        const { row } = fakeRow({ width: 0 });
        expect(fitMetaRow(row, measure)).toBe(-1);
    });

    it('lists the hidden facts with their icon and full text', () => {
        const { row } = fakeRow({ width: 450 });
        fitMetaRow(row, measure);
        expect(hiddenMetaFacts(row)).toEqual([
            { icon: 'icon-1', text: 'fact 1' },
            { icon: 'icon-2', text: 'fact 2' },
        ]);
        expect(hiddenMetaFacts(null)).toEqual([]);
    });
});

describe('metadata row measure', () => {
    // A row with chips of the given border-box widths. A chip may have an
    // open popover, which widens its scrollWidth but not its box.
    function measuredRow(width, chips, { gap = 10, padding = 20 } = {}) {
        const styles = new Map();
        const children = chips.map(({ w, position = 'static', display = 'flex' }) => {
            const child = { getBoundingClientRect: () => ({ width: w }), scrollWidth: w + 200 };
            styles.set(child, { display, position, marginLeft: '0px', marginRight: '0px' });
            return child;
        });
        const row = { clientWidth: width, children };
        styles.set(row, { paddingLeft: `${padding}px`, paddingRight: `${padding}px`, columnGap: `${gap}px` });
        row.ownerDocument = { defaultView: { getComputedStyle: (e) => styles.get(e) } };
        return row;
    }

    it('counts each chip at its box width, not its scroll width', () => {
        // 100 + 100 + 10 gap = 210 in 260 - 40 = 220 of room
        expect(rowOverflows(measuredRow(260, [{ w: 100 }, { w: 100 }]))).toBe(false);
        expect(rowOverflows(measuredRow(240, [{ w: 100 }, { w: 100 }]))).toBe(true);
    });

    it('leaves out hidden and positioned children', () => {
        const row = measuredRow(260, [{ w: 100 }, { w: 100 }, { w: 300, display: 'none' }, { w: 300, position: 'fixed' }]);
        expect(rowOverflows(row)).toBe(false);
    });

    it('allows half a pixel for rounding', () => {
        // 100.4 + 110 + 10 gap = 220.4 in 220 of room
        expect(rowOverflows(measuredRow(260, [{ w: 100.4 }, { w: 110 }]))).toBe(false);
    });
});
