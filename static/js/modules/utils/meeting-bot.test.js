import { describe, it, expect } from 'vitest';
import {
    ACTIVE_STATES, ENDED_STATES, NAME_MAX_LENGTH, RECORDER_WORDS, canLeave, cardsToShow, elapsedSeconds,
    errorKey, failureKey, formatElapsed, hasRecorderWord, isActive, nameProblem, nameProblemKey, newlyEnded,
    noticeSupported, platformIcon, platformKey, platformLabel, platformList, recorderWords, recordingSince,
    isRequest, offerFor, openQuestions, pollDelay, stateKey, stateTone, teamsNameOk,
} from './meeting-bot.js';
import { parseServerInstant } from './queue-data.js';

const bot = (id, state, extra = {}) => ({
    id, platform: 'zoom', title: `Meeting ${id}`, bot_name: 'Speakr recorder', state, failure_reason: null,
    created_at: '2026-12-05T10:00:00Z', recording_started_at: null, ended_at: null, recording_id: null, ...extra,
});

describe('platforms', () => {
    it('names and marks the four platforms', () => {
        expect(platformLabel('teams')).toBe('Microsoft Teams');
        expect(platformLabel('zoom')).toBe('Zoom');
        expect(platformLabel('google_meet')).toBe('Google Meet');
        expect(platformLabel('webex')).toBe('Webex');
        expect(platformIcon('teams')).toBe('fab fa-microsoft');
        expect(platformIcon('google_meet')).toBe('fab fa-google');
        expect(platformIcon('zoom')).toBe('fas fa-video');
        expect(platformIcon('webex')).toBe('fas fa-headset');
    });

    it('accepts the other spellings of a platform', () => {
        expect(platformKey('meet')).toBe('google_meet');
        expect(platformKey('Teams')).toBe('teams');
        expect(platformLabel('meet')).toBe('Google Meet');
    });

    it('keeps an unknown platform by its own name, with a camera', () => {
        expect(platformKey('jitsi')).toBeNull();
        expect(platformLabel('jitsi')).toBe('jitsi');
        expect(platformIcon('jitsi')).toBe('fas fa-video');
        expect(platformLabel(null)).toBe('');
        expect(platformKey('')).toBeNull();
    });

    it('lists the platforms of the config', () => {
        expect(platformList(['teams', 'zoom', 'meet', 'webex'])).toEqual(['Microsoft Teams', 'Zoom', 'Google Meet', 'Webex']);
        expect(platformList(undefined)).toEqual([]);
    });
});

describe('states', () => {
    it('tells active from ended bots', () => {
        for (const state of ACTIVE_STATES) expect(isActive(bot(1, state))).toBe(true);
        for (const state of ENDED_STATES) expect(isActive(bot(1, state))).toBe(false);
        expect(isActive(null)).toBe(false);
    });

    it('lets a bot leave while it joins, waits or records', () => {
        expect(['joining', 'waiting_room', 'recording'].every(s => canLeave(bot(1, s)))).toBe(true);
        expect(['leaving', 'processing', 'done', 'failed'].some(s => canLeave(bot(1, s)))).toBe(false);
        expect(canLeave({ ...bot(1, 'recording'), released: true })).toBe(false);
    });

    it('has a key per state and one for a state not known here', () => {
        expect(stateKey('waiting_room')).toBe('meetingBot.state.waiting_room');
        expect(stateKey('done')).toBe('meetingBot.state.done');
        expect(stateKey('exploded')).toBe('meetingBot.state.unknown');
    });

    it('gives the mark of a card the tones of the queue', () => {
        expect(stateTone('joining')).toBe('info');
        expect(stateTone('waiting_room')).toBe('info');
        expect(stateTone('recording')).toBe('proc');
        expect(stateTone('done')).toBe('ok');
        expect(stateTone('failed')).toBe('error');
    });

    it('words the reason of a failure', () => {
        expect(failureKey('not_admitted')).toBe('meetingBot.failure.notAdmitted');
        expect(failureKey('removed')).toBe('meetingBot.failure.removed');
        expect(failureKey('link_invalid')).toBe('meetingBot.failure.linkInvalid');
        expect(failureKey('invalid_url')).toBe('meetingBot.failure.linkInvalid');
        expect(failureKey('blocked_by_policy')).toBe('meetingBot.failure.blocked');
        expect(failureKey('join_failed')).toBe('meetingBot.failure.joinFailed');
        expect(failureKey('service_error')).toBe('meetingBot.failure.serviceError');
        expect(failureKey('something_else')).toBe('meetingBot.failure.other');
        expect(failureKey(null)).toBe('meetingBot.failure.other');
    });

    it('words the refusals of the contract and nothing else', () => {
        for (const code of ['not_allowed', 'not_configured', 'limit_user', 'limit_instance', 'quota', 'budget',
            'invalid_name', 'invalid_url', 'unsupported_host', 'provider_error',
            'bot_in_meeting', 'bot_already_sent', 'bot_leaving']) {
            expect(errorKey(code)).toBe(`meetingBot.errors.${code}`);
        }
        expect(errorKey('recording_not_found')).toBeNull();
        expect(errorKey(undefined)).toBeNull();
    });
});

describe('the bot name', () => {
    it('refuses an empty name', () => {
        expect(nameProblem('')).toBe('empty');
        expect(nameProblem('   ')).toBe('empty');
        expect(nameProblem(null)).toBe('empty');
    });

    it('asks for a recorder word, in any case and inside other words', () => {
        expect(nameProblem('Speakr recorder')).toBeNull();
        expect(nameProblem('RECORDING for Ana')).toBeNull();
        expect(nameProblem("Ana's notetaker")).toBeNull();
        expect(nameProblem('Speakr')).toBe('recorderWord');
        expect(nameProblem('Ana')).toBe('recorderWord');
    });

    it('accepts the word of every language, whatever the interface language', () => {
        expect(nameProblem('Speakr-Aufnahme')).toBeNull();
        expect(nameProblem('Grabadora de Ana')).toBeNull();
        expect(nameProblem('Enregistreur Speakr')).toBeNull();
        expect(nameProblem('Speakr ieraksts')).toBeNull();
        expect(nameProblem('Gravador Speakr')).toBeNull();
        expect(nameProblem('Запись Speakr')).toBeNull();
        expect(nameProblem('Speakr 录音')).toBeNull();
    });

    it('has a list per locale, English for an unknown one', () => {
        for (const locale of ['en', 'de', 'es', 'fr', 'lv', 'pt-BR', 'ru', 'zh']) {
            expect(RECORDER_WORDS[locale].length).toBeGreaterThan(0);
            for (const word of RECORDER_WORDS[locale]) expect(hasRecorderWord(`Speakr ${word}`)).toBe(true);
        }
        expect(recorderWords('pt-BR')).toBe(RECORDER_WORDS['pt-BR']);
        expect(recorderWords('de-AT')).toBe(RECORDER_WORDS.de);
        expect(recorderWords('xx')).toBe(RECORDER_WORDS.en);
        expect(hasRecorderWord('Speakr Aufnahme', recorderWords('en'))).toBe(false);
    });

    it('applies the characters of Teams only to Teams', () => {
        expect(teamsNameOk("Ana's recorder - v2.0_test@home")).toBe(true);
        expect(teamsNameOk('Ana recorder!')).toBe(false);
        expect(teamsNameOk('Ana (recorder)')).toBe(false);
        expect(teamsNameOk('Žanete ierakstītājs')).toBe(true);
        expect(nameProblem('Ana recorder!', 'teams')).toBe('teamsCharacters');
        expect(nameProblem('Ana recorder!', 'zoom')).toBeNull();
        expect(nameProblem('Ana recorder!', null)).toBeNull();
        expect(nameProblem('Ana (recorder)', 'Teams')).toBe('teamsCharacters');
    });

    it('refuses a name longer than the field allows', () => {
        expect(nameProblem(`recorder ${'x'.repeat(NAME_MAX_LENGTH)}`)).toBe('tooLong');
        expect(nameProblem(`recorder ${'x'.repeat(NAME_MAX_LENGTH - 9)}`)).toBeNull();
    });

    it('has a key per problem', () => {
        expect(nameProblemKey('recorderWord')).toBe('meetingBot.name.recorderWord');
        expect(nameProblemKey(null)).toBeNull();
    });
});

describe('the elapsed time', () => {
    const started = '2026-12-05T10:00:00Z';
    const at = (seconds) => Date.parse(started) + seconds * 1000;

    it('counts from the start of the recording while the bot records or leaves', () => {
        expect(recordingSince(bot(1, 'recording', { recording_started_at: started }))).toBe(Date.parse(started));
        expect(elapsedSeconds(bot(1, 'recording', { recording_started_at: started }), at(245))).toBe(245);
        expect(elapsedSeconds(bot(1, 'leaving', { recording_started_at: started }), at(3729))).toBe(3729);
    });

    it('reads the times of the server, which may have no zone', () => {
        const noZone = bot(1, 'recording', { recording_started_at: '2026-12-05T10:00:00' });
        expect(elapsedSeconds(noZone, at(60), parseServerInstant)).toBe(60);
    });

    it('counts nothing before the recording starts or after the bot left', () => {
        expect(elapsedSeconds(bot(1, 'joining'), at(10))).toBeNull();
        expect(elapsedSeconds(bot(1, 'waiting_room', { recording_started_at: started }), at(10))).toBeNull();
        expect(elapsedSeconds(bot(1, 'done', { recording_started_at: started }), at(10))).toBeNull();
        expect(elapsedSeconds(bot(1, 'recording', { recording_started_at: 'not a time' }), at(10))).toBeNull();
    });

    it('never counts below zero when the clocks differ', () => {
        expect(elapsedSeconds(bot(1, 'recording', { recording_started_at: started }), at(-30))).toBe(0);
    });

    it('formats as the queue does', () => {
        expect(formatElapsed(245)).toBe('4:05');
        expect(formatElapsed(3729)).toBe('1:02:09');
        expect(formatElapsed(0)).toBe('0:00');
    });
});

describe('the cards of the queue panel', () => {
    const now = Date.parse('2026-12-05T12:00:00Z');

    it('shows every active bot', () => {
        const bots = ACTIVE_STATES.map((state, i) => bot(i + 1, state));
        expect(cardsToShow(bots, { nowMs: now }).map(b => b.id)).toEqual([1, 2, 3, 4, 5]);
    });

    it('shows an ended bot seen active here, or one that ended a short while ago', () => {
        const bots = [
            bot(1, 'done', { ended_at: '2026-12-05T11:30:00Z', recording_id: 9 }),
            bot(2, 'failed', { ended_at: '2026-12-01T09:00:00Z', failure_reason: 'removed' }),
            bot(3, 'done', { ended_at: '2026-12-02T09:00:00Z' }),
            bot(4, 'failed', { ended_at: null }),
        ];
        expect(cardsToShow(bots, { nowMs: now }).map(b => b.id)).toEqual([1]);
        expect(cardsToShow(bots, { nowMs: now, seen: new Set([2]) }).map(b => b.id)).toEqual([1, 2]);
    });

    it('leaves out a card that was removed', () => {
        const bots = [bot(1, 'recording'), bot(2, 'done', { ended_at: '2026-12-05T11:59:00Z' })];
        expect(cardsToShow(bots, { nowMs: now, dismissed: new Set([2]) }).map(b => b.id)).toEqual([1]);
        expect(cardsToShow(null)).toEqual([]);
    });
});

describe('polling', () => {
    it('polls only while the feature is on, the tab is in front and a bot is active', () => {
        const active = [bot(1, 'done'), bot(2, 'waiting_room')];
        expect(pollDelay({ enabled: true, visible: true, bots: active })).toBe(5000);
        expect(pollDelay({ enabled: true, visible: false, bots: active })).toBeNull();
        expect(pollDelay({ enabled: false, visible: true, bots: active })).toBeNull();
        expect(pollDelay({ enabled: true, visible: true, bots: [bot(1, 'done'), bot(2, 'failed')] })).toBeNull();
        expect(pollDelay({ enabled: true, visible: true, bots: [] })).toBeNull();
        expect(pollDelay({ enabled: true, visible: true, bots: null })).toBeNull();
    });

    it('polls slowly while a request may be answered or come', () => {
        for (const waiting of [bot(1, 'asked'), bot(1, 'done', { can_answer: true })]) {
            expect(pollDelay({ enabled: true, visible: true, bots: [waiting] })).toBe(60000);
            expect(pollDelay({ enabled: true, visible: false, bots: [waiting] })).toBeNull();
            expect(pollDelay({ enabled: true, visible: true, bots: [waiting, bot(2, 'joining')] })).toBe(5000);
        }
        expect(pollDelay({ enabled: true, visible: true, bots: [bot(1, 'declined')] })).toBeNull();
    });

    it('finds the bots that ended since the previous list', () => {
        const before = [bot(1, 'recording'), bot(2, 'processing'), bot(3, 'done')];
        const after = [bot(1, 'recording'), bot(2, 'done', { recording_id: 7 }), bot(3, 'done')];
        expect(newlyEnded(before, after).map(b => b.id)).toEqual([2]);
        expect(newlyEnded(null, after)).toEqual([]);
    });
});

describe('the chat notice', () => {
    const config = { notice_supported: { teams: true, zoom: true, google_meet: true, webex: false } };

    it('is offered where the provider supports it', () => {
        expect(noticeSupported(config, 'teams')).toBe(true);
        expect(noticeSupported(config, 'webex')).toBe(false);
        expect(noticeSupported(config, null)).toBe(false);
        expect(noticeSupported({}, 'teams')).toBe(false);
        expect(noticeSupported(null, 'teams')).toBe(false);
    });

    it('matches the other spellings of a platform', () => {
        expect(noticeSupported({ notice_supported: { meet: true } }, 'google_meet')).toBe(true);
        expect(noticeSupported({ notice_supported: { google_meet: true } }, 'meet')).toBe(true);
        expect(noticeSupported({ notice_supported: { meet: false } }, 'google_meet')).toBe(false);
    });
});

describe('requests for a recording', () => {
    it('leads each refusal to what the user can do', () => {
        expect(['bot_in_meeting', 'bot_ask_first', 'bot_request_waiting', 'bot_request_declined', 'bot_request_limit',
            'provider_one_bot', 'limit_user'].map(offerFor)).toEqual(['join', 'ask', 'separate', 'separate', 'separate', '', '']);
        expect(errorKey('provider_one_bot')).toBe('meetingBot.errors.provider_one_bot');
    });

    it('are neither active nor ended bots, and stay shown while they wait', () => {
        for (const state of ['asked', 'declined', 'unanswered']) {
            expect(isRequest(bot(1, state))).toBe(true);
            expect(isActive(bot(1, state))).toBe(false);
            expect(canLeave(bot(1, state))).toBe(false);
            expect(stateKey(state)).toBe(`meetingBot.state.${state}`);
        }
        expect(isRequest(bot(1, 'recording'))).toBe(false);
        const nowMs = Date.parse('2026-12-07T10:00:00Z');
        const shown = cardsToShow([bot(1, 'asked'), bot(2, 'declined'), bot(3, 'declined', { created_at: '2026-12-07T09:30:00Z' })], { nowMs });
        expect(shown.map(b => b.id)).toEqual([1, 3]);
    });

    it('are listed for the user who answers, and for nobody else', () => {
        const people = [{ request_id: 7, name: 'Ben', status: 'asked' }, { request_id: 8, name: 'Cleo', status: 'accepted' }];
        const mine = bot(1, 'done', { can_answer: true, people });
        expect(openQuestions([mine, bot(2, 'recording')])).toEqual([{ bot: mine, request_id: 7, name: 'Ben' }]);
        expect(openQuestions([{ ...mine, can_answer: false }])).toEqual([]);
        expect(openQuestions(null)).toEqual([]);
    });
});
