/**
 * Unit tests for popover-dismiss.js: chip popovers close on a press outside,
 * on Escape and on closeAll().
 */
import { describe, it, expect } from 'vitest';
import { createPopoverDismissal } from './popover-dismiss.js';

function fakeDoc() {
    const listeners = {};
    return {
        addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
        fire: (type, event) => (listeners[type] || []).forEach((fn) => fn(event)),
    };
}
const element = (children = []) => ({ contains: (node) => node === element.self || children.includes(node) });

describe('popover dismissal', () => {
    it('closes on a press outside the chip and popover, not inside', () => {
        const doc = fakeDoc();
        const dismissal = createPopoverDismissal(doc);
        const inside = {};
        const root = element([inside]);
        let closed = 0;
        dismissal.track('more', root, () => { closed += 1; });

        doc.fire('pointerdown', { target: inside });
        expect(closed).toBe(0);
        doc.fire('pointerdown', { target: {} });
        expect(closed).toBe(1);
        doc.fire('pointerdown', { target: {} });
        expect(closed).toBe(1);
    });

    it('closes every open popover on Escape and on closeAll', () => {
        const doc = fakeDoc();
        const dismissal = createPopoverDismissal(doc);
        const closed = [];
        dismissal.track('more', element(), () => closed.push('more'));
        dismissal.track('hints', element(), () => closed.push('hints'));
        doc.fire('keydown', { key: 'Enter' });
        expect(closed).toEqual([]);
        doc.fire('keydown', { key: 'Escape' });
        expect(closed.sort()).toEqual(['hints', 'more']);

        dismissal.track('more', element(), () => closed.push('more again'));
        dismissal.closeAll();
        expect(closed).toContain('more again');
        expect(dismissal.size).toBe(0);
    });

    it('forgets a popover its own toggle closed', () => {
        const doc = fakeDoc();
        const dismissal = createPopoverDismissal(doc);
        let closed = 0;
        dismissal.track('more', element(), () => { closed += 1; });
        dismissal.release('more');
        doc.fire('pointerdown', { target: {} });
        expect(closed).toBe(0);
    });
});
