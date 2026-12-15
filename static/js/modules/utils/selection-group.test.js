import { describe, expect, it } from 'vitest';

import { groupSelectionState, toggleGroup } from './selection-group.js';

describe('groupSelectionState', () => {
    it('is none, some or all by the number of selected recordings in the group', () => {
        expect(groupSelectionState([1, 2, 3], new Set())).toBe('none');
        expect(groupSelectionState([1, 2, 3], new Set([2]))).toBe('some');
        expect(groupSelectionState([1, 2, 3], new Set([1, 2, 3]))).toBe('all');
    });

    it('does not count selected recordings of another group', () => {
        expect(groupSelectionState([1, 2], new Set([7, 8]))).toBe('none');
        expect(groupSelectionState([1, 2], new Set([1, 2, 7]))).toBe('all');
    });

    it('is none for a group without recordings', () => {
        expect(groupSelectionState([], new Set([1]))).toBe('none');
    });
});

describe('toggleGroup', () => {
    it('selects the whole group from none and from some', () => {
        expect([...toggleGroup([1, 2, 3], new Set())].sort()).toEqual([1, 2, 3]);
        expect([...toggleGroup([1, 2, 3], new Set([2]))].sort()).toEqual([1, 2, 3]);
    });

    it('clears a group that is selected in full', () => {
        expect([...toggleGroup([1, 2], new Set([1, 2]))]).toEqual([]);
    });

    it('leaves the recordings of other groups as they are', () => {
        expect([...toggleGroup([1, 2], new Set([9]))].sort()).toEqual([1, 2, 9]);
        expect([...toggleGroup([1, 2], new Set([1, 2, 9]))]).toEqual([9]);
    });

    it('returns a new set and does not change the given one', () => {
        const before = new Set([1]);
        const after = toggleGroup([1, 2], before);
        expect(after).not.toBe(before);
        expect([...before]).toEqual([1]);
    });
});
