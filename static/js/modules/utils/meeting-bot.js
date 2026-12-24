/**
 * The meeting bot in the browser (#796): platform names and icons, the
 * words for the states of a bot, the rule for a bot name, the elapsed time
 * of a recording, which cards the queue panel shows, and when the list of
 * bots is polled.
 *
 * Pure functions, no Vue and no DOM. The composable is
 * composables/meeting-bot.js; the form is in
 * templates/components/upload-view.html and the cards in
 * templates/components/queue/_queue.html.
 */

import { formatElapsed } from './queue-view.js';

/** The list of bots is asked for every 5 s while a bot is active. */
export const POLL_MS = 5000;
/** The wait while somebody may ask for a recording or answer a request. */
export const SLOW_POLL_MS = 60000;
/** The platform of a typed link is asked for after a pause in typing. */
export const DETECT_DELAY_MS = 400;
/** The longest bot name the form accepts. */
export const NAME_MAX_LENGTH = 100;
/** An ended bot stays on the queue panel this long when it was not seen active here. */
export const RECENT_END_MS = 2 * 60 * 60 * 1000;

// Platform names are brand names and are not translated.
const PLATFORMS = {
    teams: { label: 'Microsoft Teams', icon: 'fab fa-microsoft' },
    zoom: { label: 'Zoom', icon: 'fas fa-video' },
    google_meet: { label: 'Google Meet', icon: 'fab fa-google' },
    webex: { label: 'Webex', icon: 'fas fa-headset' },
};
const PLATFORM_ALIASES = { meet: 'google_meet', googlemeet: 'google_meet', msteams: 'teams', microsoft_teams: 'teams' };

/** The platform key the labels and rules use: teams, zoom, google_meet, webex, or null. */
export function platformKey(platform) {
    if (!platform) return null;
    const key = String(platform).toLowerCase();
    if (PLATFORMS[key]) return key;
    return PLATFORM_ALIASES[key] || null;
}

/** "Microsoft Teams", "Zoom", "Google Meet", "Webex"; an unknown platform keeps its own name. */
export function platformLabel(platform) {
    const key = platformKey(platform);
    if (key) return PLATFORMS[key].label;
    return platform ? String(platform) : '';
}

/** The Font Awesome classes of a platform; a camera for an unknown one. */
export function platformIcon(platform) {
    const key = platformKey(platform);
    return key ? PLATFORMS[key].icon : 'fas fa-video';
}

/** The supported platforms of the config, as labels in the order given. */
export function platformList(platforms) {
    return (Array.isArray(platforms) ? platforms : []).map(platformLabel).filter(Boolean);
}

// ---- states ------------------------------------------------------------------

export const ACTIVE_STATES = ['joining', 'waiting_room', 'recording', 'leaving', 'processing'];
export const ENDED_STATES = ['done', 'failed'];
/** The states of a request for the recording of a bot another person sent. */
export const REQUEST_STATES = ['asked', 'declined', 'unanswered'];

/** A bot that is still in the meeting or whose audio is still on its way. */
export function isActive(bot) {
    return !!bot && ACTIVE_STATES.includes(bot.state);
}

/** A bot that can be told to leave: it is in the meeting or waits to be let in, and the user has not left it. */
export function canLeave(bot) {
    return !!bot && !bot.released && ['joining', 'waiting_room', 'recording'].includes(bot.state);
}

/** Another person sent the bot, and the user has not been accepted. */
export function isRequest(bot) {
    return !!bot && REQUEST_STATES.includes(bot.state);
}

/** The open questions of the bots this user answers: { bot, request_id, name } each. */
export function openQuestions(bots) {
    return (Array.isArray(bots) ? bots : []).filter(bot => bot && bot.can_answer)
        .flatMap(bot => (bot.people || []).filter(person => person.status === 'asked')
            .map(person => ({ bot, request_id: person.request_id, name: person.name })));
}

/** The translation key of a state: meetingBot.state.<state>. */
export function stateKey(state) {
    return [...ACTIVE_STATES, ...ENDED_STATES, ...REQUEST_STATES].includes(state)
        ? `meetingBot.state.${state}` : 'meetingBot.state.unknown';
}

/** The tone of the mark of a card, as the rows of the queue have it (queue.css). */
export function stateTone(state) {
    if (state === 'recording') return 'proc';
    if (state === 'done') return 'ok';
    if (state === 'failed' || state === 'declined') return 'error';
    return 'info';
}

// The reasons a bot failed. A few spellings of the same
// reason are accepted, since the provider adapters name them.
const FAILURE_KEYS = {
    not_admitted: 'notAdmitted',
    waiting_room_timeout: 'notAdmitted',
    removed: 'removed',
    kicked: 'removed',
    link_invalid: 'linkInvalid',
    invalid_link: 'linkInvalid',
    invalid_url: 'linkInvalid',
    meeting_not_found: 'linkInvalid',
    blocked: 'blocked',
    blocked_by_policy: 'blocked',
    policy: 'blocked',
    join_failed: 'joinFailed',
    join_failure: 'joinFailed',
    service_error: 'serviceError',
    provider_error: 'serviceError',
    fetch_failed: 'serviceError',
};

/** The translation key of a failure reason; meetingBot.failure.other for one not known here. */
export function failureKey(reason) {
    const name = FAILURE_KEYS[String(reason || '').toLowerCase()];
    return `meetingBot.failure.${name || 'other'}`;
}

// The codes of a refused POST /api/meeting-bots or /detect.
const ERROR_CODES = ['not_allowed', 'not_configured', 'limit_user', 'limit_instance',
    'bot_in_meeting', 'bot_already_sent', 'bot_leaving',
    'bot_ask_first', 'bot_request_waiting', 'bot_request_declined', 'bot_request_answered',
    'bot_request_limit', 'bot_recording_gone', 'provider_one_bot', 'quota', 'budget',
    'invalid_name', 'invalid_url', 'unsupported_host', 'provider_error'];

/** The translation key of a refusal code, or null for a code not known here. */
export function errorKey(code) {
    return ERROR_CODES.includes(code) ? `meetingBot.errors.${code}` : null;
}

/**
 * What the form offers after a refusal because a bot is in the meeting: join
 * it, ask for its recording, send a separate one, or '' for another refusal.
 */
export function offerFor(code) {
    return {
        bot_in_meeting: 'join', bot_ask_first: 'ask',
        bot_request_waiting: 'separate', bot_request_declined: 'separate', bot_request_limit: 'separate',
    }[code] || '';
}

// ---- the bot name -------------------------------------------------------------

/**
 * Words that mark a bot as a recorder, per interface language. A name
 * passes when it holds a word of any of the lists, so a name in the
 * language of the meeting is accepted whatever the interface language; the
 * server checks the same rule.
 */
export const RECORDER_WORDS = {
    en: ['recorder', 'recording', 'notetaker', 'note taker', 'note-taker'],
    de: ['aufnahme', 'aufzeichnung', 'rekorder', 'protokoll'],
    es: ['grabadora', 'grabador', 'grabación', 'grabacion', 'grabando'],
    fr: ['enregistreur', 'enregistrement', 'enregistre'],
    lv: ['ieraksts', 'ierakstītājs', 'ierakstitajs', 'ieraksta'],
    'pt-BR': ['gravador', 'gravação', 'gravacao', 'gravando'],
    ru: ['запись', 'рекордер', 'записывает'],
    zh: ['录音', '录制', '记录'],
};

/** The words of one language (English for an unknown one). */
export function recorderWords(locale) {
    if (locale && RECORDER_WORDS[locale]) return RECORDER_WORDS[locale];
    const base = locale ? String(locale).split('-')[0] : '';
    return RECORDER_WORDS[base] || RECORDER_WORDS.en;
}

const ALL_WORDS = [...new Set(Object.values(RECORDER_WORDS).flat())];

/** True when the name holds one of the recorder words, in any case. */
export function hasRecorderWord(name, words = ALL_WORDS) {
    const text = String(name || '').toLocaleLowerCase();
    return words.some(word => text.includes(word.toLocaleLowerCase()));
}

// Teams accepts letters, digits, spaces and - ' . _ @ in a name.
const TEAMS_NAME = /^[\p{L}\p{M}\p{N} \-'._@]+$/u;

/** True when Teams accepts every character of the name. */
export function teamsNameOk(name) {
    return TEAMS_NAME.test(String(name || ''));
}

/**
 * What is wrong with a bot name, or null:
 *   empty         no name
 *   tooLong       more than NAME_MAX_LENGTH characters
 *   recorderWord  no word that marks it as a recorder
 *   teamsCharacters  a character Teams refuses (only for platform teams)
 */
export function nameProblem(name, platform = null) {
    const text = String(name || '').trim();
    if (!text) return 'empty';
    if (text.length > NAME_MAX_LENGTH) return 'tooLong';
    if (!hasRecorderWord(text)) return 'recorderWord';
    if (platformKey(platform) === 'teams' && !teamsNameOk(text)) return 'teamsCharacters';
    return null;
}

/** The translation key of a name problem: meetingBot.name.<problem>. */
export function nameProblemKey(problem) {
    return problem ? `meetingBot.name.${problem}` : null;
}

// ---- time and the queue panel ----------------------------------------------

/**
 * The time the recording started, in milliseconds, while the bot records or
 * leaves; null otherwise (nothing to count yet, or the meeting ended).
 */
export function recordingSince(bot, parseInstant = Date.parse) {
    if (!bot || !['recording', 'leaving'].includes(bot.state) || !bot.recording_started_at) return null;
    const ms = parseInstant(bot.recording_started_at);
    return Number.isFinite(ms) ? ms : null;
}

/** Seconds since the recording started, or null; never negative. */
export function elapsedSeconds(bot, nowMs, parseInstant = Date.parse) {
    const since = recordingSince(bot, parseInstant);
    return since === null ? null : Math.max(0, Math.floor((nowMs - since) / 1000));
}

/** "4:05" or "1:02:09", the elapsed times of the queue (queue-view.js). */
export { formatElapsed };

/**
 * The bots shown as cards on the queue panel, newest first as the server
 * lists them: every active bot, and an ended one that was seen active in
 * this page or ended less than RECENT_END_MS ago, until it is removed.
 * A request that waits for its answer is shown; one that was declined or
 * ended without an answer is treated like an ended bot.
 * The rest of the 7-day history is not shown on the panel.
 */
export function cardsToShow(bots, { nowMs = Date.now(), seen = new Set(), dismissed = new Set(),
    parseInstant = Date.parse, recentMs = RECENT_END_MS } = {}) {
    return (Array.isArray(bots) ? bots : []).filter((bot) => {
        if (!bot || dismissed.has(bot.id)) return false;
        if (isActive(bot) || bot.state === 'asked') return true;
        if (seen.has(bot.id)) return true;
        const at = isRequest(bot) ? bot.created_at : bot.ended_at;
        const ended = at ? parseInstant(at) : NaN;
        return Number.isFinite(ended) && nowMs - ended < recentMs;
    });
}

/**
 * The wait before the list is asked for again, or null: the feature is off,
 * the tab is in the background, or nothing can change. Slow while no bot is
 * active but a request may be answered, or somebody may ask for a recording.
 */
export function pollDelay({ enabled, visible, bots }) {
    const list = Array.isArray(bots) ? bots : [];
    if (!enabled || !visible) return null;
    if (list.some(isActive)) return POLL_MS;
    return list.some(bot => bot && (bot.state === 'asked' || bot.can_answer)) ? SLOW_POLL_MS : null;
}

/** The bots that ended since the previous list: ids active before and ended now. */
export function newlyEnded(previous, current) {
    const before = new Set((previous || []).filter(isActive).map(bot => bot.id));
    return (current || []).filter(bot => before.has(bot.id) && !isActive(bot));
}

/** The chat notice is offered where the provider can post it on that platform. */
export function noticeSupported(config, platform) {
    const map = (config && config.notice_supported) || {};
    const key = platformKey(platform);
    if (!key) return false;
    if (map[platform] !== undefined) return !!map[platform];
    if (map[key] !== undefined) return !!map[key];
    return Object.entries(map).some(([name, on]) => on && platformKey(name) === key);
}
