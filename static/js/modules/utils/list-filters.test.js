import { describe, it, expect } from 'vitest';
import {
    countFilters, listFiltersActive, needsFilterSearch, PANEL_FILTERS, PHONE_SHEET_FILTERS, setListFilters,
} from './list-filters.js';

describe('the set list filters', () => {
    it('names each set filter once', () => {
        expect(setListFilters()).toEqual([]);
        expect(setListFilters({ tags: [1, 2], speakers: ['a'], textQuery: 'x', starred: true })).toEqual(
            ['tags', 'speakers', 'text', 'starred']);
        expect(setListFilters({ datePreset: 'today', dateRange: { start: '2026-01-01', end: '' } })).toEqual(['date']);
    });

    it('counts a typed date only when it is a valid day (#631)', () => {
        expect(setListFilters({ dateRange: { start: '', end: '2026-01-01' } })).toEqual(['date']);
        expect(setListFilters({ dateRange: { start: '0201-01-01', end: '' } })).toEqual([]);
        expect(setListFilters({ dateRange: { start: '2026-02-30', end: '' } })).toEqual([]);
    });

    it('counts all of them, or those of a panel', () => {
        const set = setListFilters({ tags: [1], speakers: ['a'], inbox: true, audioRemoved: true, needsSummary: true });
        expect(countFilters(set)).toBe(5);
        expect(countFilters(set, PANEL_FILTERS)).toBe(3);
        expect(countFilters(set, PHONE_SHEET_FILTERS)).toBe(4);
    });
});

describe('whether there is anything to clear', () => {
    it('is the search, a set filter, or any typed date', () => {
        expect(listFiltersActive()).toBe(false);
        expect(listFiltersActive({ search: 'x' })).toBe(true);
        expect(listFiltersActive({ textQuery: 'x' })).toBe(true);
        expect(listFiltersActive({ starred: true })).toBe(true);
        expect(listFiltersActive({ dateRange: { start: '0201-01-01', end: '' } })).toBe(true);
        expect(listFiltersActive({ dateRange: { start: '', end: '' }, tags: [] })).toBe(false);
    });
});

describe('the search field of a filter list', () => {
    it('is shown for more than five items', () => {
        expect(needsFilterSearch([1, 2, 3, 4, 5])).toBe(false);
        expect(needsFilterSearch([1, 2, 3, 4, 5, 6])).toBe(true);
        expect(needsFilterSearch(undefined)).toBe(false);
    });
});
