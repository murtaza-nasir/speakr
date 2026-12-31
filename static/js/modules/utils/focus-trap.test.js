/**
 * Shared focus trap: Tab wraps at both ends, focus outside is pulled in,
 * and non-focusable rows are skipped.
 */
import { describe, expect, it } from 'vitest';
import { focusFirst, focusableElements, trapTabKey } from './focus-trap.js';

const harness = (specs) => {
    const doc = { activeElement: null };
    const items = specs.map((spec, i) => ({
        name: spec.name || `el${i}`,
        hidden: spec.hidden === true,
        tabIndex: spec.tabIndex === undefined ? 0 : spec.tabIndex,
        focus() { doc.activeElement = this; },
    }));
    const container = {
        querySelectorAll: () => items,
    };
    const tabEvent = (shiftKey = false) => ({
        key: 'Tab',
        shiftKey,
        prevented: false,
        preventDefault() { this.prevented = true; },
    });
    return { doc, items, container, tabEvent };
};

describe('focusableElements', () => {
    it('skips hidden elements and tabIndex -1 rows', () => {
        const { container, items } = harness([
            {}, { hidden: true }, { tabIndex: -1 }, {},
        ]);
        expect(focusableElements(container)).toEqual([items[0], items[3]]);
        expect(focusableElements(null)).toEqual([]);
        expect(focusableElements({})).toEqual([]);
    });
});

describe('trapTabKey', () => {
    it('wraps Tab from the last element to the first', () => {
        const { doc, container, items, tabEvent } = harness([{}, {}, {}]);
        doc.activeElement = items[2];
        const event = tabEvent();
        expect(trapTabKey(container, event, doc)).toBe(true);
        expect(event.prevented).toBe(true);
        expect(doc.activeElement).toBe(items[0]);
    });

    it('wraps Shift+Tab from the first element to the last', () => {
        const { doc, container, items, tabEvent } = harness([{}, {}, {}]);
        doc.activeElement = items[0];
        const event = tabEvent(true);
        expect(trapTabKey(container, event, doc)).toBe(true);
        expect(doc.activeElement).toBe(items[2]);
    });

    it('pulls focus into the container when it is outside', () => {
        const { doc, container, items, tabEvent } = harness([{}, {}]);
        const forward = tabEvent();
        expect(trapTabKey(container, forward, doc)).toBe(true);
        expect(doc.activeElement).toBe(items[0]);
        doc.activeElement = null;
        const backward = tabEvent(true);
        expect(trapTabKey(container, backward, doc)).toBe(true);
        expect(doc.activeElement).toBe(items[1]);
    });

    it('leaves Tab alone in the middle of the container', () => {
        const { doc, container, items, tabEvent } = harness([{}, {}, {}]);
        doc.activeElement = items[1];
        const event = tabEvent();
        expect(trapTabKey(container, event, doc)).toBe(false);
        expect(event.prevented).toBe(false);
        expect(doc.activeElement).toBe(items[1]);
    });

    it('ignores non-Tab keys and empty containers', () => {
        const { doc, container, items } = harness([{}]);
        expect(trapTabKey(container, { key: 'Escape', preventDefault() {} }, doc)).toBe(false);
        expect(trapTabKey({ querySelectorAll: () => [] }, { key: 'Tab', preventDefault() {} }, doc)).toBe(false);
        expect(doc.activeElement).toBe(null);
        expect(items[0]).toBeTruthy();
    });
});

describe('focusFirst', () => {
    it('focuses the first focusable element and reports emptiness', () => {
        const { doc, container, items } = harness([{ hidden: true }, {}]);
        expect(focusFirst(container)).toBe(true);
        expect(doc.activeElement).toBe(items[1]);
        expect(focusFirst({ querySelectorAll: () => [] })).toBe(false);
        expect(focusFirst(null)).toBe(false);
    });
});
