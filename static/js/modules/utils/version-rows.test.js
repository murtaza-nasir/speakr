import { describe, expect, it } from 'vitest';

import { byDay, replacedBy } from './version-rows.js';

const t = (key, params) => (params ? `${key}:${Object.values(params).join()}` : key);
const at = (y, m, d, h) => ({ replaced_at: new Date(y, m - 1, d, h).toISOString() });

describe('the days of the version history', () => {
    it('groups by the day of the browser and names the last two', () => {
        const versions = [at(2026, 12, 29, 23), at(2026, 12, 29, 0), at(2026, 12, 28, 12), at(2026, 12, 21, 9), at(2025, 12, 30, 9)];
        const days = byDay(versions, { t, locale: 'en-US', now: new Date(2026, 11, 29, 23, 30) });
        expect(days.map((d) => [d.label, d.versions.length])).toEqual([
            ['versionHistory.today', 2], ['versionHistory.yesterday', 1], ['December 21', 1], ['December 30, 2025', 1],
        ]);
    });
});

describe('what replaced a version', () => {
    const text = (version) => replacedBy(version, t).text;
    it('names the person, the token or the run', () => {
        expect(text({ reason: 'edit', by_me: true, by: 'Dana' })).toBe('versionHistory.before.mine');
        expect(text({ reason: 'edit', by: 'Lee' })).toBe('versionHistory.before.edit:Lee');
        expect(text({ reason: 'edit', by: null })).toBe('versionHistory.before.unknown');
        expect(text({ reason: 'edit', by_me: true, token: 'Archive' })).toBe('versionHistory.before.token:Archive');
        for (const reason of ['speakers', 'transcribe', 'summarize', 'restore']) {
            expect(text({ reason, by_me: true })).toBe(`versionHistory.before.${reason}`);
        }
    });
});
