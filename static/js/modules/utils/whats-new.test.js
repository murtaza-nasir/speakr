import { describe, expect, it } from 'vitest';
import { compareReleaseKeys, notesToShow, releaseVersion, releasesToShow } from './whats-new.js';

const ALL = ['0_10_20', '0_10_21', '0_10_22', '0_11_0'];

describe('releasesToShow', () => {
    it.each([
        ['shows every release after the one last seen, newest first', '0_10_22', '0_10_20', ['0_10_22', '0_10_21']],
        ['shows only the running release when the previous one was seen', '0_10_21', '0_10_20', ['0_10_21']],
        ['shows nothing when the running release was seen', '0_10_21', '0_10_21', []],
        ['never shows notes of a release newer than the running one', '0_10_21', null, ['0_10_21', '0_10_20']],
        ['shows nothing after a downgrade', '0_10_20', '0_10_22', []],
        ['needs a running release', null, null, []],
    ])('%s', (_name, running, lastSeen, shown) => {
        expect(releasesToShow(ALL, running, lastSeen)).toEqual(shown);
    });
    it('shows everything up to the running release to an account that never saw the dialog', () => {
        expect(releasesToShow(ALL, '0_11_0', null)).toEqual(['0_11_0', '0_10_22', '0_10_21', '0_10_20']);
        expect(releasesToShow(ALL, '0_11_0', 'garbage')).toHaveLength(4);
    });
    it('caps the number of releases', () => {
        expect(releasesToShow(ALL, '0_11_0', null, 2)).toEqual(['0_11_0', '0_10_22']);
    });
    it('shows the notes about the calendar only to users who have it', () => {
        const all = ['0_12_13', '0_12_14'];
        expect(releasesToShow(all, '0_12_14', '0_12_12', 5, { meeting_calendar: true })).toEqual(['0_12_14', '0_12_13']);
        expect(releasesToShow(all, '0_12_14', '0_12_12', 5, { meeting_calendar: false })).toEqual(['0_12_13']);
        expect(releasesToShow(all, '0_12_14', '0_12_12')).toEqual(['0_12_13']);
        expect(releasesToShow(all, '0_12_14', '0_12_13')).toEqual([]);
    });
    it('compares numerically, not as text', () => {
        expect(compareReleaseKeys('0_10_9', '0_10_20')).toBeLessThan(0);
        expect(releasesToShow(['0_10_9', '0_10_20', 'x'], '0_10_20', null)).toEqual(['0_10_20', '0_10_9']);
    });
});

describe('notesToShow', () => {
    const notes = ['history', 'edits', 'totals'];
    it('leaves out a note about a feature that the user does not have', () => {
        expect(notesToShow('0_12_20', notes, { version_history: true })).toEqual(notes);
        expect(notesToShow('0_12_20', notes, { version_history: false })).toEqual(['edits', 'totals']);
        expect(notesToShow('0_12_20', notes, undefined)).toEqual(['edits', 'totals']);
    });
    it('shows all notes of other releases', () => {
        expect(notesToShow('0_12_13', notes, {})).toEqual(notes);
    });
});

describe('releaseVersion', () => {
    it('turns a key into a version', () => {
        expect(releaseVersion('0_10_21')).toBe('0.10.21');
    });
});
