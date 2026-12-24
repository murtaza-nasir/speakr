import { describe, it, expect } from 'vitest';
import {
    CALENDAR_MODES, CHOICES, FIRST_CHECK_DELAY_MS, MAX_FIRST_CHECKS, REFRESH_DELAY_MS, RETRY_DELAY_MS, canChoose, canResume,
    foldAttendees, formatMeetingTime, hasUnsavedSettings, joinNames, meetingStatus, reasonKey, refreshDelay, resultMessage, retryDelay,
} from './meeting-calendar.js';

const meeting = (extra = {}) => ({
    id: 1, title: 'Weekly', start_at: '2026-12-21T13:00:00Z', end_at: '2026-12-21T14:00:00Z', platform: 'teams',
    is_organizer: false, choice: 'auto', state: 'scheduled', reason: null, gets_bot: false, decided_by: 'mode',
    series_paused: false, bot_id: null, ...extra,
});

describe('modes and choices', () => {
    it('lists the modes and choices of the server', () => {
        expect(CALENDAR_MODES).toEqual(['off', 'all', 'organizer', 'internal_organizer', 'keyword']);
        expect(CHOICES).toEqual(['auto', 'on', 'off']);
    });
});

describe('resultMessage', () => {
    it('reports a connected calendar as success', () => {
        expect(resultMessage('connected')).toEqual({ key: 'meetingCalendar.result.connected', type: 'success' });
    });

    it('names an error code by its server message', () => {
        expect(resultMessage('calendar_consent_denied'))
            .toEqual({ key: 'server.apiError.calendar_consent_denied', type: 'error' });
    });

    it('ignores no result and anything that is not a code', () => {
        expect(resultMessage(null)).toBeNull();
        expect(resultMessage('')).toBeNull();
        expect(resultMessage('<script>')).toBeNull();
        expect(resultMessage('a'.repeat(61))).toBeNull();
    });
});

describe('meetingStatus', () => {
    it('says the bot joins a meeting the rules pick', () => {
        expect(meetingStatus(meeting({ gets_bot: true }))).toEqual({ key: 'meetingCalendar.status.botJoins', tone: 'bot' });
    });

    it('says no bot for a meeting the rules leave out', () => {
        expect(meetingStatus(meeting())).toEqual({ key: 'meetingCalendar.status.noBot', tone: 'muted' });
        expect(meetingStatus(meeting({ decided_by: 'not_accepted' }))).toEqual({ key: 'meetingCalendar.status.notAccepted', tone: 'muted' });
    });

    it('names a meeting without a link', () => {
        expect(meetingStatus(meeting({ platform: null })).key).toBe('meetingCalendar.status.noLink');
    });

    it('names a paused series unless the meeting is switched on', () => {
        expect(meetingStatus(meeting({ series_paused: true })).key).toBe('meetingCalendar.status.seriesPaused');
        expect(meetingStatus(meeting({ series_paused: true, gets_bot: true })).key)
            .toBe('meetingCalendar.status.botJoins');
    });

    it('says a refusal that can pass is tried again', () => {
        for (const reason of ['limit_user', 'bot_leaving']) {
            expect(meetingStatus(meeting({ gets_bot: true, reason })))
                .toEqual({ key: 'meetingCalendar.status.retrying', tone: 'warn' });
        }
    });

    it('names what happened to a handled meeting', () => {
        expect(meetingStatus(meeting({ state: 'sent' }))).toEqual({ key: 'meetingCalendar.state.sent', tone: 'bot' });
        expect(meetingStatus(meeting({ state: 'recorded' })).tone).toBe('ok');
        expect(meetingStatus(meeting({ state: 'not_admitted' })).tone).toBe('warn');
        expect(meetingStatus(meeting({ state: 'missed' }))).toEqual({ key: 'meetingCalendar.state.missed', tone: 'error' });
    });
});

describe('reasonKey', () => {
    it('explains a missed meeting by the refusal of the meeting bot', () => {
        expect(reasonKey(meeting({ state: 'missed', reason: 'quota' }))).toBe('meetingBot.errors.quota');
        expect(reasonKey(meeting({ state: 'missed', reason: 'late' }))).toBe('meetingCalendar.reason.late');
        for (const reason of ['request_waiting', 'request_declined', 'request_unanswered']) {
            expect(reasonKey(meeting({ state: 'missed', reason }))).toBe(`meetingCalendar.reason.${reason}`);
        }
        expect(meetingStatus(meeting({ state: 'sent', reason: 'request_waiting' })).key).toBe('meetingCalendar.status.waiting');
        // Declined while the bot of the other person is there; then tried again
        expect(meetingStatus(meeting({ state: 'sent', reason: 'request_declined' })).key).toBe('meetingCalendar.state.missed');
        expect(meetingStatus(meeting({ gets_bot: true, reason: 'request_declined' })).key).toBe('meetingCalendar.status.retrying');
        expect(meetingStatus(meeting({ gets_bot: true, may_lack_bot: true })))
            .toEqual({ key: 'meetingCalendar.status.mayLackBot', tone: 'warn' });
        expect(reasonKey(meeting({ state: 'missed', reason: 'bot_leaving' }))).toBe('meetingCalendar.reason.bot_leaving');
    });

    it('explains a failed bot by its failure', () => {
        expect(reasonKey(meeting({ state: 'failed', reason: 'join_failed' }))).toBe('meetingBot.failure.joinFailed');
    });

    it('shows nothing where the status says it already', () => {
        expect(reasonKey(meeting())).toBeNull();
        expect(reasonKey(meeting({ reason: 'series_paused' }))).toBeNull();
        expect(reasonKey(meeting({ state: 'not_admitted', reason: 'not_admitted' }))).toBeNull();
        expect(reasonKey(meeting({ state: 'missed', reason: 'unknown_code' }))).toBeNull();
    });
});

describe('canChoose and canResume', () => {
    it('allows a choice only before the meeting is handled and with a link', () => {
        expect(canChoose(meeting())).toBe(true);
        expect(canChoose(meeting({ state: 'sent' }))).toBe(false);
        expect(canChoose(meeting({ platform: null }))).toBe(false);
    });

    it('offers to resume a paused series on a coming meeting', () => {
        expect(canResume(meeting({ series_paused: true }))).toBe(true);
        expect(canResume(meeting())).toBe(false);
        expect(canResume(meeting({ series_paused: true, state: 'missed' }))).toBe(false);
    });
});

describe('formatMeetingTime', () => {
    it('gives the start and the end time of a meeting on one day', () => {
        const text = formatMeetingTime('2026-12-21T13:00:00Z', '2026-12-21T14:00:00Z', 'en-GB');
        expect(text).toMatch(/Dec/);
        expect(text).toContain('–');
    });

    it('is empty without a start that can be read', () => {
        expect(formatMeetingTime(null, null, 'en')).toBe('');
        expect(formatMeetingTime('not a date', null, 'en')).toBe('');
    });
});

describe('foldAttendees and joinNames', () => {
    it('names the first few and counts the rest', () => {
        expect(foldAttendees(['A', 'B', 'C', 'D', 'E'])).toEqual({ names: ['A', 'B', 'C'], more: 2 });
        expect(foldAttendees(['A', 'B', 'C', 'D', 'E'], true)).toEqual({ names: ['A', 'B', 'C', 'D', 'E'], more: 0 });
    });

    it('never folds away a single name, and takes no list for an empty one', () => {
        expect(foldAttendees(['A', 'B', 'C', 'D'])).toEqual({ names: ['A', 'B', 'C', 'D'], more: 0 });
        expect(foldAttendees(undefined)).toEqual({ names: [], more: 0 });
    });

    it('keeps names with a comma apart', () => {
        expect(joinNames(['Doe, Ana', 'Roe, Bob'])).toBe('Doe, Ana; Roe, Bob');
    });
});

describe('refreshDelay', () => {
    const connection = { status: 'connected', last_sync_at: null };

    it('is short until the first check, for a limited number of requests', () => {
        expect(refreshDelay(connection)).toBe(FIRST_CHECK_DELAY_MS);
        expect(refreshDelay(connection, MAX_FIRST_CHECKS)).toBe(REFRESH_DELAY_MS);
        expect(refreshDelay({ ...connection, last_sync_at: '2026-12-21T12:00:00Z' })).toBe(REFRESH_DELAY_MS);
        expect(refreshDelay({ ...connection, status: 'error' })).toBe(REFRESH_DELAY_MS);
    });

    it('is null without a connection', () => {
        expect(refreshDelay(null)).toBeNull();
    });
});

describe('retryDelay', () => {
    it('starts at a few seconds and doubles up to the usual wait', () => {
        expect([0, 1, 2, 3, 6, 50].map(retryDelay)).toEqual([RETRY_DELAY_MS, RETRY_DELAY_MS, 4000, 8000, REFRESH_DELAY_MS, REFRESH_DELAY_MS]);
    });
});

describe('hasUnsavedSettings', () => {
    it('compares the form with what it was filled with', () => {
        const filled = { mode: 'off', keyword: '#speakr' };
        expect(hasUnsavedSettings({ mode: 'off', keyword: '#speakr' }, filled)).toBe(false);
        expect(hasUnsavedSettings({ mode: 'all', keyword: '#speakr' }, filled)).toBe(true);
        expect(hasUnsavedSettings({ mode: 'off', keyword: '#x' }, filled)).toBe(true);
        expect(hasUnsavedSettings({ mode: 'all', keyword: '#x' }, null)).toBe(false);
    });
});
