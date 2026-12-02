/**
 * Unit tests for meta-row-fit.js: the metadata row above a recording stays
 * on one line by hiding file facts from the end.
 */
import { describe, it, expect } from 'vitest';
import { HIDDEN_CLASS, TIGHT_CLASS, fitMetaRow, hiddenMetaFacts } from './meta-row-fit.js';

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

    it('hides facts from the end until the row fits, and shows More', () => {
        const { row, factEls, moreEl } = fakeRow({ width: 450 });
        // 300 + 80 + 60 + 30 (More) = 470 > 450, so two facts go
        expect(fitMetaRow(row, measure)).toBe(2);
        expect(factEls.map((f) => f.classes.has(HIDDEN_CLASS))).toEqual([false, true, true]);
        expect(moreEl.classes.has(HIDDEN_CLASS)).toBe(false);
        expect(row.classes.has(TIGHT_CLASS)).toBe(false);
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
