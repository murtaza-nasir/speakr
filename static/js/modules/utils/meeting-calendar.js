/**
 * The meeting calendar in the browser: the modes, the words for what will
 * happen to a meeting, the result of the Microsoft sign-in, the time of a
 * meeting, and when the open tab asks the server again.
 *
 * Pure functions, no DOM. The Calendar tab of Account settings is
 * static/js/account/meeting-calendar.js; the server rules are
 * src/services/meeting_calendar/service.py.
 */

import { errorKey, failureKey } from './meeting-bot.js';

/** Which meetings get a bot, in the order the tab lists them. */
export const CALENDAR_MODES = ['off', 'all', 'organizer', 'internal_organizer', 'keyword'];
/** The choice for one meeting: follow the mode, always, never. */
export const CHOICES = ['auto', 'on', 'off'];
/** Refusals the server tries again on its next pass, until shortly after the start. */
const RETRY_REASONS = new Set(['limit_user', 'limit_instance', 'provider_error', 'not_configured', 'bot_leaving',
    'request_waiting', 'request_declined', 'request_unanswered', 'request_withdrawn', 'provider_one_bot']);
/** The user asked for the recording of another person's bot and does not get it. */
const REQUEST_ENDED = new Set(['request_declined', 'request_withdrawn', 'request_unanswered']);
/** States after which nothing more happens to a meeting. */
const HANDLED_STATES = new Set(['sent', 'recorded', 'not_admitted', 'failed', 'missed']);

/** Waits between two requests of the open tab: until the first check of a new
 * connection, and after it (the server checks calendars every minute). */
export const FIRST_CHECK_DELAY_MS = 5000;
export const REFRESH_DELAY_MS = 60000;
/** Requests at the short wait at most; a first check that takes longer is
 * waited for at the long one, well inside the limit of requests per hour. */
export const MAX_FIRST_CHECKS = 36;
/** The wait after a first failed request; it doubles with each further one, up to REFRESH_DELAY_MS. */
export const RETRY_DELAY_MS = 2000;

/** The wait before the open tab asks again after that many failed requests in a row, in ms. */
export function retryDelay(failures) {
    return Math.min(RETRY_DELAY_MS * 2 ** (Math.max(1, failures) - 1), REFRESH_DELAY_MS);
}

/**
 * The wait before the open tab asks again, in ms, or null when nothing can
 * change by itself (no calendar connected). firstChecks counts the requests
 * already made at the short wait.
 */
export function refreshDelay(connection, firstChecks = 0) {
    if (!connection) return null;
    const waiting = connection.status === 'connected' && !connection.last_sync_at;
    return waiting && firstChecks < MAX_FIRST_CHECKS ? FIRST_CHECK_DELAY_MS : REFRESH_DELAY_MS;
}

/**
 * Whether the form differs from the settings it was filled with, so a
 * refresh must leave it alone. Both are { mode, keyword }; filled is null
 * before the first answer.
 */
export function hasUnsavedSettings(form, filled) {
    return Boolean(filled) && (form.mode !== filled.mode || form.keyword !== filled.keyword);
}

/**
 * The message for the ?calendar= result of the sign-in: { key, type }, or
 * null for no result or one that is not a code.
 */
export function resultMessage(code) {
    if (!code) return null;
    if (code === 'connected') return { key: 'meetingCalendar.result.connected', type: 'success' };
    if (!/^[a-z_]{1,60}$/.test(code)) return null;
    return { key: `server.apiError.${code}`, type: 'error' };
}

/**
 * What the list says about a meeting: { key, tone }, where tone is one of
 * bot (the bot comes or is there), ok, muted, warn and error.
 */
export function meetingStatus(meeting) {
    if (!meeting) return { key: 'meetingCalendar.status.noBot', tone: 'muted' };
    if (meeting.state === 'sent' && meeting.reason === 'request_waiting') {
        return { key: 'meetingCalendar.status.waiting', tone: 'muted' };
    }
    if (meeting.state === 'sent' && REQUEST_ENDED.has(meeting.reason)) {
        // The bot of the other person is still there
        return { key: 'meetingCalendar.state.missed', tone: 'warn' };
    }
    if (HANDLED_STATES.has(meeting.state)) {
        const tone = { sent: 'bot', recorded: 'ok', not_admitted: 'warn', failed: 'error', missed: 'error' }[meeting.state];
        return { key: `meetingCalendar.state.${meeting.state}`, tone };
    }
    if (!meeting.platform) return { key: 'meetingCalendar.status.noLink', tone: 'muted' };
    if (meeting.series_paused && !meeting.gets_bot) return { key: 'meetingCalendar.status.seriesPaused', tone: 'warn' };
    if (meeting.gets_bot && RETRY_REASONS.has(meeting.reason)) {
        return { key: 'meetingCalendar.status.retrying', tone: 'warn' };
    }
    if (meeting.gets_bot && meeting.may_lack_bot) return { key: 'meetingCalendar.status.mayLackBot', tone: 'warn' };
    if (meeting.gets_bot) return { key: 'meetingCalendar.status.botJoins', tone: 'bot' };
    if (meeting.decided_by === 'not_accepted') return { key: 'meetingCalendar.status.notAccepted', tone: 'muted' };
    return { key: 'meetingCalendar.status.noBot', tone: 'muted' };
}

/** The reason under the status, as a locale key, or null when there is none to show. */
export function reasonKey(meeting) {
    if (!meeting || !meeting.reason) return null;
    if (['late', 'bot_removed', 'bot_leaving', 'request_waiting', 'request_declined', 'request_unanswered',
        'request_withdrawn'].includes(meeting.reason)) return `meetingCalendar.reason.${meeting.reason}`;
    if (meeting.reason === 'series_paused' || meeting.reason === 'cancelled' || meeting.reason === 'removed'
        || meeting.reason === 'declined') return null;
    if (meeting.state === 'not_admitted') return null;
    if (meeting.state === 'failed') return failureKey(meeting.reason);
    return errorKey(meeting.reason);
}

/** Attendees named in a row before the rest is folded away. */
const NAMES_SHOWN = 3;

/**
 * The attendees a row names, and how many it folds away: { names, more }.
 * One name too many is named as well, since "+1 more" takes as much room.
 */
export function foldAttendees(attendees, expanded = false) {
    const all = Array.isArray(attendees) ? attendees : [];
    if (expanded || all.length <= NAMES_SHOWN + 1) return { names: all, more: 0 };
    return { names: all.slice(0, NAMES_SHOWN), more: all.length - NAMES_SHOWN };
}

/** Names in one line. Outlook names can hold a comma ("Doe, Ana"), so a semicolon parts them. */
export function joinNames(names) {
    return names.join('; ');
}

/** Whether the choice of a meeting can still be changed: not yet handled, with a link. */
export function canChoose(meeting) {
    return Boolean(meeting && meeting.state === 'scheduled' && meeting.platform);
}

/** Whether a paused series can be resumed from this meeting. */
export function canResume(meeting) {
    return Boolean(meeting && meeting.series_paused && meeting.state === 'scheduled');
}

/**
 * The time of a meeting in the browser's zone: "Mon 21 Dec, 14:00 – 15:00",
 * the end with its date only when it is another day.
 */
export function formatMeetingTime(startIso, endIso, locale) {
    const start = startIso ? new Date(startIso) : null;
    if (!start || Number.isNaN(start.getTime())) return '';
    const day = new Intl.DateTimeFormat(locale, { weekday: 'short', day: 'numeric', month: 'short' });
    const time = new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit' });
    let text = `${day.format(start)}, ${time.format(start)}`;
    const end = endIso ? new Date(endIso) : null;
    if (end && !Number.isNaN(end.getTime())) {
        const sameDay = start.toDateString() === end.toDateString();
        text += ` – ${sameDay ? '' : `${day.format(end)}, `}${time.format(end)}`;
    }
    return text;
}
