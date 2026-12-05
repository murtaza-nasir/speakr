import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import {
    buildHash, bulkMessage, clearFilters, confirmation, eligible, emptyFilters, filtersActive, firstLine,
    formatDuration, instantMs, isStuck, listParams, nextIndex, parseHash, perPageOf, progressInfo, queueStateClass,
    refreshDelay, retryPolicy, attemptOf, searchKind, secondsSince, secondsUntil, sheetFilterCount, shouldRefresh, stateClass, stateKey,
    tabMarks, tc, timeSeconds, workerSlots, STATES,
} from './jobs.js';

// A t() that shows the key and its values, so the tests read which text was chosen.
const t = (key, params) => (params ? `${key}${JSON.stringify(params)}` : key);
const en = JSON.parse(readFileSync(fileURLToPath(new URL('../../../locales/en.json', import.meta.url)), 'utf8'));
const english = (key, params = {}) => {
    const text = key.split('.').reduce((node, part) => (node ? node[part] : undefined), en);
    if (typeof text !== 'string') return key;
    return text.replace(/\{\{(\w+)\}\}/g, (_, name) => (params[name] !== undefined ? String(params[name]) : `{{${name}}}`));
};

describe('labels', () => {
    it('names every state the server sends, and falls back to waiting', () => {
        for (const state of STATES) {
            expect(stateKey(state)).toBe(`adminJobs.states.${state}`);
            expect(english(stateKey(state))).not.toContain('adminJobs');
        }
        expect(stateKey('nonsense')).toBe('adminJobs.states.waiting');
    });

    it('colors a job and a queue by its state', () => {
        expect(stateClass('failed')).toContain('pill-status--danger');
        expect(stateClass('running')).toContain('pill-status--processing');
        expect(stateClass('retrying')).toContain('pill-status--info');
        expect(stateClass('completed')).toContain('pill-status--success');
        expect(queueStateClass('stalled')).toContain('pill-status--danger');
        expect(queueStateClass('backlog')).toContain('pill-status--warn');
        expect(queueStateClass('idle')).toContain('pill-status--pending');
    });

    it('chooses the singular text for one and the plural for any other count', () => {
        expect(tc(english, 'adminJobs.tabFailed', 1)).toBe('1 job failed in the last 24 hours');
        expect(tc(english, 'adminJobs.tabFailed', 3)).toBe('3 jobs failed in the last 24 hours');
        expect(tc(english, 'adminJobs.confirm.deleteTitle', 0)).toBe('Delete 0 jobs?');
    });

    it('takes the first line of an error', () => {
        expect(firstLine('Connection refused\nat line 2')).toBe('Connection refused');
        expect(firstLine(null)).toBe('');
    });
});

describe('times', () => {
    it('writes a duration in the largest units that fit', () => {
        expect(formatDuration(0.3, english)).toBe('< 1 s');
        expect(formatDuration(42, english)).toBe('42 s');
        expect(formatDuration(59.6, english)).toBe('1 min');
        expect(formatDuration(12 * 60 + 5, english)).toBe('12 min');
        expect(formatDuration(3600, english)).toBe('1 h');
        expect(formatDuration(3900, english)).toBe('1 h 5 min');
        expect(formatDuration(49 * 3600, english)).toBe('2 d 1 h');
        expect(formatDuration(48 * 3600, english)).toBe('2 d');
        expect(formatDuration(-5, english)).toBe('< 1 s');
    });

    it('reads server instants with and without the Z marker', () => {
        expect(instantMs('2026-12-01T10:00:00Z')).toBe(Date.UTC(2026, 11, 1, 10));
        expect(instantMs('2026-12-01T10:00:00')).toBe(Date.UTC(2026, 11, 1, 10));
        expect(Number.isNaN(instantMs(null))).toBe(true);
    });

    it('counts down to the next attempt and up from the last refresh', () => {
        const now = Date.UTC(2026, 11, 1, 10);
        expect(secondsUntil('2026-12-01T10:00:40Z', now)).toBe(40);
        expect(secondsUntil('2026-12-01T09:59:00Z', now)).toBe(0);
        expect(secondsSince(now - 3200, now)).toBe(3);
        expect(secondsSince(0, now)).toBeNull();
    });

    it('moves the time of a running and a waiting job on between refreshes', () => {
        expect(timeSeconds({ state: 'running', run_seconds: 100 }, 5)).toBe(105);
        expect(timeSeconds({ state: 'waiting', age_seconds: 30 }, 2)).toBe(32);
        expect(timeSeconds({ state: 'failed', total_seconds: 80, run_seconds: 70 }, 9)).toBe(80);
    });

    it('marks a running job past its threshold as stuck', () => {
        const job = { state: 'running', run_seconds: 1790, stuck_after_seconds: 1800 };
        expect(isStuck(job, 0)).toBe(false);
        expect(isStuck(job, 11)).toBe(true);
        expect(isStuck({ ...job, state: 'failed' }, 100)).toBe(false);
    });
});

describe('the progress column', () => {
    const now = Date.UTC(2026, 11, 1, 10);

    it('shows the stage, the service detail and a bar for a running job', () => {
        const info = progressInfo({ state: 'running', stage: 'transcribing', stage_detail: 'diarizing',
            progress: { done: 3, total: 4 } }, english, now);
        expect(info).toEqual({ text: 'Transcribing · identifying speakers · 3 of 4', percent: 75 });
        expect(progressInfo({ state: 'running', stage: 'transcribing', progress: { fraction: 0.42 } }, english, now).percent).toBe(42);
        expect(progressInfo({ state: 'running', stage: 'summarizing', progress: null }, english, now))
            .toEqual({ text: 'Summarizing', percent: null });
        expect(progressInfo({ state: 'running', stage: 'transcribing', stage_detail: 'transcribing' }, english, now).text)
            .toBe('Transcribing');
    });

    it('shows the place and the wait of a waiting job', () => {
        expect(progressInfo({ state: 'waiting', position: 3, age_seconds: 240 }, english, now).text)
            .toBe('#3 in the queue, waiting 4 min');
        expect(progressInfo({ state: 'waiting', position: null, age_seconds: 20 }, english, now).text).toBe('Waiting 20 s');
    });

    it('shows the attempt and the countdown of a retrying job', () => {
        expect(progressInfo({ state: 'retrying', attempts: 1, next_attempt_at: '2026-12-01T10:00:40Z' }, english, now).text)
            .toBe('Attempt 2, next in 40 s');
        expect(progressInfo({ state: 'retrying', attempts: 2, next_attempt_at: '2026-12-01T09:00:00Z' }, english, now).text)
            .toBe('Attempt 3 is due');
    });

    it('says nothing for an ended job', () => {
        expect(progressInfo({ state: 'completed' }, english, now)).toEqual({ text: '', percent: null });
    });
});

describe('the attempts', () => {
    it('counts the attempts one way in the drawer, the timeline and the row', () => {
        // A temporary failure after the third attempt (retry_count 3): two retries
        const failed = { state: 'failed', error_kind: 'temporary', attempts: 3, attempt: 3, max_attempts: 3 };
        expect(attemptOf(failed)).toBe(3);
        expect(retryPolicy(failed, english)).toBe('Temporary error, failed after 3 attempts (automatic retries: 2)');
        expect(retryPolicy({ ...failed, attempts: 1, attempt: 1 }, english))
            .toBe('Temporary error, failed after 1 attempt (no automatic retry)');
        expect(retryPolicy({ ...failed, error_kind: 'permanent', attempts: 1, attempt: 1 }, english))
            .toBe('Permanent error, not retried');
        // Waiting for its next attempt after one failure: attempt 2, in the row and the drawer
        const retrying = { state: 'retrying', attempts: 1, attempt: 2, max_attempts: 3,
            next_attempt_at: '2026-12-01T10:00:40Z' };
        expect(retryPolicy(retrying, english)).toBe('Attempt 2 of 3');
        expect(progressInfo(retrying, english, Date.UTC(2026, 11, 1, 10)).text).toBe('Attempt 2, next in 40 s');
        expect(retryPolicy({ state: 'running', attempts: 0, attempt: 1, max_attempts: 3 }, english)).toBe('');
        // Without the server's count: the same rule
        expect(attemptOf({ state: 'failed', attempts: 3 })).toBe(3);
        expect(attemptOf({ state: 'running', attempts: 2 })).toBe(3);
    });
});

describe('the overview', () => {
    it('draws one slot per worker, busy ones first', () => {
        expect(workerSlots({ workers: 3, running: 1 })).toEqual(['busy', 'free', 'free']);
        expect(workerSlots({ workers: 2, running: 3 })).toEqual(['busy', 'busy', 'busy']);
        expect(workerSlots({ workers: 0, running: 0 })).toEqual([]);
    });

    it('marks the tab with the failures of the last 24 hours and a stalled queue', () => {
        expect(tabMarks({ totals: { failed_24h: 4 }, stalled: true })).toEqual({ failed: 4, stalled: true });
        expect(tabMarks(null)).toEqual({ failed: 0, stalled: false });
    });
});

describe('the filters in the address', () => {
    it('writes only the filters in use, and reads them back', () => {
        const filters = { ...emptyFilters(), status: 'failed', queue: 'transcription', user_id: '7', user: 'ana', q: '#12', since: '24h' };
        const hash = buildHash(filters, 3);
        expect(hash).toBe('#jobs?status=failed&queue=transcription&user_id=7&user=ana&q=%2312&since=24h&page=3');
        expect(parseHash(hash)).toEqual({ filters, page: 3 });
        expect(buildHash(emptyFilters())).toBe('#jobs');
        expect(parseHash('#jobs')).toEqual({ filters: emptyFilters(), page: 1 });
    });

    it('drops unknown values and ignores another tab', () => {
        const parsed = parseHash('#jobs?status=paused&queue=gpu&since=week&user_id=abc&page=-2&job_type=x;y');
        expect(parsed).toEqual({ filters: emptyFilters(), page: 1 });
        expect(parseHash('#settings')).toBeNull();
        expect(parseHash('#jobsx')).toBeNull();
        expect(parseHash('')).toBeNull();
    });

    it('knows when filters narrow the list', () => {
        expect(filtersActive(emptyFilters())).toBe(false);
        expect(filtersActive({ ...emptyFilters(), since: '1h' })).toBe(true);
        expect(filtersActive({ ...emptyFilters(), q: '  ' })).toBe(false);
        expect(sheetFilterCount({ ...emptyFilters(), status: 'failed', queue: 'index', q: 'rec 4' })).toBe(2);
    });

    it('asks the server for the filters, the page and its size', () => {
        const params = listParams({ ...emptyFilters(), status: 'waiting', user_id: '3', q: ' rec 9 ', since: 'all' }, 2, 50);
        expect(params.toString()).toBe('status=waiting&user_id=3&q=rec+9&page=2&per_page=50');
        expect(clearFilters({ ...emptyFilters(), status: 'failed', queue: 'summary', since: '1h' }))
            .toEqual({ queue: 'summary', since: '1h' });
    });

    it('reads the search box as the server does', () => {
        expect(searchKind('#123')).toBe('job');
        expect(searchKind('job 12')).toBe('job');
        expect(searchKind('rec 456')).toBe('recording');
        expect(searchKind('Recording #4')).toBe('recording');
        expect(searchKind('77')).toBe('any');
        expect(searchKind('')).toBe('none');
        expect(searchKind('meeting notes')).toBe('invalid');
    });

    it('offers 25, 50 and 100 jobs a page', () => {
        expect(perPageOf('50')).toBe(50);
        expect(perPageOf(100)).toBe(100);
        expect(perPageOf(1000)).toBe(25);
        expect(perPageOf(null)).toBe(25);
    });
});

describe('refresh', () => {
    const on = { enabled: true, active: true, visible: true, dialogOpen: false, busy: false };

    it('refreshes only while the tab is shown, visible and free of dialogs', () => {
        expect(shouldRefresh(on)).toBe(true);
        for (const key of ['enabled', 'active', 'visible']) expect(shouldRefresh({ ...on, [key]: false })).toBe(false);
        expect(shouldRefresh({ ...on, dialogOpen: true })).toBe(false);
        expect(shouldRefresh({ ...on, busy: true })).toBe(false);
    });

    it('backs off after failed reads, up to a minute', () => {
        expect([0, 1, 2, 3, 4, 9].map(refreshDelay)).toEqual([5000, 10000, 20000, 40000, 60000, 60000]);
    });
});

describe('actions', () => {
    const jobs = [
        { id: 1, state: 'failed', is_new_upload: true, actions: { retry: true, delete: true } },
        { id: 2, state: 'failed', is_new_upload: false, actions: { retry: true, delete: true } },
        { id: 3, state: 'running', actions: { cancel: true } },
        { id: 4, state: 'waiting', actions: { cancel: true } },
    ];

    it('applies a bulk action to the jobs the server allows it for', () => {
        expect(eligible(jobs, 'retry').map((job) => job.id)).toEqual([1, 2]);
        expect(eligible(jobs, 'cancel').map((job) => job.id)).toEqual([3, 4]);
        expect(eligible(jobs, 'retry_now')).toEqual([]);
    });

    it('states in red that a failed new upload takes its recording with it', () => {
        const one = confirmation('delete', [jobs[0]], english);
        expect(one.title).toBe('Delete this job?');
        expect(one.warning).toContain('The recording and its audio are deleted');
        expect(one.danger).toBe(true);
        expect(confirmation('delete', [jobs[1]], english).warning).toBe('');
        const both = confirmation('delete', jobs.slice(0, 2), english);
        expect(both.title).toBe('Delete 2 jobs?');
        expect(both.warning).toContain('1 of these jobs');
    });

    it('explains the cancel of a running job', () => {
        expect(confirmation('cancel', [jobs[3]], english).message).toContain('leaves the queue');
        expect(confirmation('cancel', [jobs[2], jobs[3]], english).message).toContain('next safe point');
        expect(confirmation('cancel', [jobs[3]], english).cancelLabel).toBe('Keep');
    });

    it('reports what a bulk action did and why it skipped jobs', () => {
        const result = { done: [1, 2, 3, 4, 5], skipped: [{ id: 6, error: 'A job of this type is already running' },
            { id: 7, error: 'A job of this type is already running' }] };
        expect(bulkMessage('retry', result, english))
            .toBe('Retried 5. Skipped 2: A job of this type is already running.');
        expect(bulkMessage('delete', { done: [1], skipped: [] }, english)).toBe('Deleted 1.');
        expect(bulkMessage('cancel', { done: [], skipped: [{ id: 1 }] }, english)).toBe('Canceled 0. Skipped 1.');
    });

    it('moves the focus through the rows with the arrow keys', () => {
        expect(nextIndex(0, 'ArrowDown', 3)).toBe(1);
        expect(nextIndex(2, 'ArrowDown', 3)).toBe(2);
        expect(nextIndex(0, 'ArrowUp', 3)).toBe(0);
        expect(nextIndex(1, 'End', 3)).toBe(2);
        expect(nextIndex(1, 'Home', 3)).toBe(0);
        expect(nextIndex(0, 'ArrowDown', 0)).toBe(-1);
    });
});

describe('every text the tab uses is in English', () => {
    const source = readFileSync(fileURLToPath(new URL('./jobs.js', import.meta.url)), 'utf8');
    const keys = [...source.matchAll(/['`](adminJobs\.[\w.]+)['`]/g)].map((m) => m[1]).filter((key) => !key.endsWith('.'));

    it('finds the keys', () => {
        expect(keys.length).toBeGreaterThan(20);
    });

    it.each(keys)('%s', (key) => {
        const value = key.split('.').reduce((node, part) => (node ? node[part] : undefined), en);
        expect(value, key).toBeDefined();
    });

    it('has a text for every placeholder key it builds', () => {
        for (const group of ['states', 'queueStates', 'queues', 'errorKinds']) expect(en.adminJobs[group]).toBeTruthy();
        expect(t('x')).toBe('x');
    });
});
