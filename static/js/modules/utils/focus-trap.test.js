/** Tab stays inside a dialog or a list that covers the page (focus-trap.js). */
import { expect, it, vi } from 'vitest';
import { focusableElements, trapTabKey } from './focus-trap.js';

/** A container with visible elements unless told otherwise, and Tab pressed on element `from`. */
const press = (specs, from, shiftKey = false) => {
    const doc = { activeElement: null };
    const items = specs.map(({ hidden = false, tabIndex = 0 }) => {
        const item = { tabIndex, getClientRects: () => (hidden ? [] : [{}]), focus() { doc.activeElement = item; } };
        return item;
    });
    doc.activeElement = items[from] || null;
    const event = { key: 'Tab', shiftKey, preventDefault: vi.fn() };
    const container = { querySelectorAll: () => items };
    trapTabKey(container, event, doc);
    return { items, container, now: items.indexOf(doc.activeElement), prevented: event.preventDefault.mock.calls.length > 0 };
};

it('leaves out what is hidden or not reached by Tab', () => {
    const { container, items } = press([{}, { hidden: true }, { tabIndex: -1 }, {}], 0);
    expect(focusableElements(container)).toEqual([items[0], items[3]]);
});

it('goes round at both ends, brings focus in, and leaves the rest to the browser', () => {
    expect(press([{}, {}, {}], 2)).toMatchObject({ now: 0, prevented: true });
    expect(press([{}, {}, {}], 0, true)).toMatchObject({ now: 2, prevented: true });
    expect(press([{}, {}], null)).toMatchObject({ now: 0, prevented: true });
    expect(press([{}, {}, {}], 1)).toMatchObject({ now: 1, prevented: false });
    expect(press([], null).prevented).toBe(false);
});
