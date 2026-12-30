import { describe, expect, it } from 'vitest';

import { byDay, snapshots, tagsOf } from './version-rows.js';

const t = (key) => key.replace('versionHistory.', '');
const at = (y, m, d, h) => ({ id: h, changed_at: new Date(y, m - 1, d, h).toISOString(), kinds: ['edit'] });

describe('the texts of the version history', () => {
    it('runs from the current text to the earliest one', () => {
        const [a, b] = [{ id: 9 }, { id: 4 }];
        expect(snapshots([a, b])).toEqual([
            { key: 9, change: a, restore: null }, { key: 4, change: b, restore: 9 }, { key: 'earliest', change: null, restore: 4 },
        ]);
        expect(snapshots([])).toEqual([]);
    });

    it('groups by the day of the browser and names the last two', () => {
        const changes = [at(2026, 12, 29, 23), at(2026, 12, 29, 0), at(2026, 12, 28, 12), at(2026, 12, 21, 9), at(2025, 12, 30, 9)];
        const days = byDay(snapshots(changes), { t, locale: 'en-US', now: new Date(2026, 11, 29, 23, 30) });
        expect(days.map((d) => [d.label, d.rows.length])).toEqual([
            ['today', 2], ['yesterday', 1], ['December 21', 1], ['December 30, 2025', 1], ['', 1],
        ]);
    });
});

describe('the tags of a version', () => {
    const tags = (change, restore = 1) => tagsOf({ change, restore }, t).map((tag) => tag.text);
    it('has every kind of change in the version', () => {
        expect(tags({ kinds: ['edit', 'speakers'], by_me: true, by: 'Dana' })).toEqual(['kinds.edit', 'kinds.speakers']);
        expect(tags({ kinds: ['restore'], by_me: true }, null)).toEqual(['current', 'kinds.restore']);
        expect(tags(null)).toEqual([]);
    });
    it('names another person or a token, not the user', () => {
        expect(tags({ kinds: ['edit'], by: 'Lee' })).toEqual(['kinds.edit', 'Lee']);
        expect(tags({ kinds: ['edit'], by: null })).toEqual(['kinds.edit']);
        expect(tags({ kinds: ['edit'], by_me: true, token: 'Archive' })).toEqual(['kinds.edit', 'Archive']);
    });
});
