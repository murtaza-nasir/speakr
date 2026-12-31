/**
 * Shared saved-chat UI helpers: config, grouping/ordering, titles, counts,
 * row time, list states, title errors, delete selection and debounce.
 */
import { describe, expect, it, vi } from 'vitest';
import {
    CHAT_GROUPS, CHAT_POLL_BACKOFF_AFTER_MS, CHAT_POLL_BACKOFF_MS, CHAT_POLL_INTERVAL_MS,
    CHAT_TITLE_MAX, chatActivityTime, chatActivityTimestamp,
    chatGroupKey, chatHistoryConfig, chatHistoryErrorStatus, chatListViewState,
    chatMessageCount, chatPollDelay, chatTitle, chatTitleErrorKey, createDebouncer, groupChats,
    latestChatByActivity, messageCountText, normalizeChatTitle,
    pickNextChatAfterDelete, sortChats,
} from './chat-history-ui.js';

const localIso = (year, month, day, hour = 12, minute = 0) =>
    new Date(year, month - 1, day, hour, minute).toISOString();

const dict = {
    'chatHistory.groups.pinned': 'Pinned',
    'chatHistory.groups.today': 'Today',
    'chatHistory.groups.yesterday': 'Yesterday',
    'chatHistory.groups.previous7Days': 'Previous 7 days',
    'chatHistory.groups.older': 'Older',
    'chatHistory.untitled': 'Untitled chat',
    'chatHistory.messageCount': '{{count}} message',
    'chatHistory.messageCountPlural': '{{count}} messages',
};
const t = (key, params = {}) => {
    const raw = dict[key] ?? key;
    return String(raw).replace(/\{\{(\w+)\}\}/g, (_, name) => String(params[name] ?? ''));
};
const tc = (key, count, params = {}) => t(count === 1 ? key : `${key}Plural`, { ...params, count });

describe('chatHistoryConfig', () => {
    it('reads the bootstrap block with defaults off', () => {
        expect(chatHistoryConfig({})).toEqual({
            adminEnabled: false, userEnabled: false, enabled: false, days: 0, userId: '',
        });
        expect(chatHistoryConfig({
            chatHistory: { adminEnabled: true, userEnabled: true, enabled: true, days: 90, userId: 7 },
        })).toEqual({
            adminEnabled: true, userEnabled: true, enabled: true, days: 90, userId: '7',
        });
        expect(chatHistoryConfig({ chatHistory: { enabled: true, days: -3 } }).days).toBe(0);
        expect(chatHistoryConfig({ userId: 3, chatHistory: { enabled: true } }).userId).toBe('3');
    });
});

describe('titles, counts and rows', () => {
    it('trims and validates rename titles with localized error keys', () => {
        expect(normalizeChatTitle('  Q4 pricing  ')).toEqual({ ok: true, code: null, title: 'Q4 pricing' });
        expect(normalizeChatTitle('   ')).toEqual({ ok: false, code: 'empty', title: '' });
        expect(normalizeChatTitle(null)).toEqual({ ok: false, code: 'empty', title: '' });
        const long = 'x'.repeat(CHAT_TITLE_MAX + 1);
        expect(normalizeChatTitle(long).code).toBe('too_long');
        expect(normalizeChatTitle('x'.repeat(CHAT_TITLE_MAX)).ok).toBe(true);
        expect(chatTitleErrorKey('empty')).toBe('chatHistory.actions.renameEmpty');
        expect(chatTitleErrorKey('too_long')).toBe('chatHistory.actions.renameTooLong');
        expect(chatTitleErrorKey(null)).toBeNull();
    });

    it('uses the stored title or the localized Untitled chat fallback', () => {
        expect(chatTitle({ title: ' Sales call ' }, t)).toBe('Sales call');
        expect(chatTitle({ title: null }, t)).toBe('Untitled chat');
        expect(chatTitle(null, t)).toBe('Untitled chat');
    });

    it('formats message counts with plural keys', () => {
        expect(chatMessageCount({ message_count: 1 })).toBe(1);
        expect(chatMessageCount({ message_count: '14' })).toBe(14);
        expect(chatMessageCount({})).toBe(0);
        expect(messageCountText({ message_count: 1 }, t, tc)).toBe('1 message');
        expect(messageCountText({ message_count: 14 }, t, tc)).toBe('14 messages');
        expect(messageCountText({ message_count: 2 }, t)).toBe('2 messages');
    });

    it('shows a time today, a date earlier and an absolute title', () => {
        const now = new Date(2026, 11, 30, 15, 0);
        const today = chatActivityTime({ last_activity_at: localIso(2026, 12, 30, 14, 5) },
            { now, locale: 'en-US' });
        expect(today.label).toMatch(/2:05/);
        expect(today.title).toContain('2026');
        const earlier = chatActivityTime({ last_activity_at: localIso(2026, 12, 29, 9, 0) },
            { now, locale: 'en-US' });
        expect(earlier.label).toBe('Dec 29');
        expect(chatActivityTime({}, { now, locale: 'en-US' })).toEqual({ label: '', title: '', iso: '' });
    });
});

describe('ordering, grouping and states', () => {
    const now = new Date(2026, 11, 30, 15, 0).getTime();
    const chats = [
        { id: 1, pinned: true, last_activity_at: localIso(2026, 12, 20) },
        { id: 2, last_activity_at: localIso(2026, 12, 30, 14, 20) },
        { id: 3, last_activity_at: localIso(2026, 12, 29, 10) },
        { id: 4, last_activity_at: localIso(2026, 12, 26, 10) },
        { id: 5, last_activity_at: localIso(2026, 12, 1, 10) },
    ];

    it('sorts pinned first then newest activity and picks the latest chat', () => {
        expect(sortChats([chats[2], chats[0], chats[1]]).map((chat) => chat.id))
            .toEqual([1, 2, 3]);
        expect(latestChatByActivity(chats)).toEqual(chats[1]);
        expect(latestChatByActivity([])).toBeNull();
        expect(chatActivityTimestamp(chats[2])).toBe(Date.parse(chats[2].last_activity_at));
    });

    it('classifies pinned and calendar buckets', () => {
        expect(chatGroupKey(chats[0], now)).toBe('pinned');
        expect(chatGroupKey(chats[1], now)).toBe('today');
        expect(chatGroupKey(chats[2], now)).toBe('yesterday');
        expect(chatGroupKey(chats[3], now)).toBe('previous7Days');
        expect(chatGroupKey(chats[4], now)).toBe('older');
        expect(chatGroupKey({}, now)).toBe('older');
    });

    it('emits only non-empty groups in the fixed order', () => {
        const groups = groupChats(chats, { now });
        expect(groups.map((g) => g.key)).toEqual(CHAT_GROUPS.map((g) => g.key));
        expect(groups.map((g) => g.labelKey)).toEqual(CHAT_GROUPS.map((g) => g.labelKey));
        expect(groups[0].items.map((c) => c.id)).toEqual([1]);
        expect(groups[1].items.map((c) => c.id)).toEqual([2]);
        expect(groups[1].labelKey).toBe('chatHistory.groups.today');
        expect(groupChats([chats[1]], { now }).map((g) => g.key)).toEqual(['today']);
    });

    it('picks loading, error, empty, no-results and list states', () => {
        expect(chatListViewState({ loading: true })).toBe('loading');
        expect(chatListViewState({ error: 'x' })).toBe('error');
        expect(chatListViewState({ query: '' })).toBe('empty');
        expect(chatListViewState({ query: 'abc' })).toBe('noResults');
        expect(chatListViewState({ items: [{ id: 1 }] })).toBe('list');
        expect(chatListViewState({ loading: true, items: [{ id: 1 }], query: 'a' })).toBe('list');
        expect(chatListViewState({ error: 'x', items: [{ id: 1 }] })).toBe('list');
    });

    it('chooses the next chat after a delete or null for a draft', () => {
        const items = [{ id: 4 }, { id: 3 }, { id: 2 }];
        expect(pickNextChatAfterDelete(items, 4)).toEqual({ id: 3 });
        expect(pickNextChatAfterDelete(items, 3)).toEqual({ id: 4 });
        expect(pickNextChatAfterDelete([{ id: 4 }], 4)).toBeNull();
        expect(pickNextChatAfterDelete(null, 1)).toBeNull();
    });

    it('maps store error codes to HTTP-like statuses', () => {
        expect(chatHistoryErrorStatus('network_error')).toBe(0);
        expect(chatHistoryErrorStatus('persistent_chats_disabled')).toBe(403);
        expect(chatHistoryErrorStatus('chat_history_disabled')).toBe(403);
        expect(chatHistoryErrorStatus('turn_in_progress')).toBe(409);
        expect(chatHistoryErrorStatus('chat_limit_reached')).toBe(409);
        expect(chatHistoryErrorStatus('chat_context_stale')).toBe(409);
        expect(chatHistoryErrorStatus('chat_not_found')).toBe(404);
        expect(chatHistoryErrorStatus('recording_not_found')).toBe(404);
        expect(chatHistoryErrorStatus('chat_client_not_configured')).toBe(503);
        expect(chatHistoryErrorStatus('history_not_allowed')).toBe(400);
        expect(chatHistoryErrorStatus('invalid_title')).toBe(400);
        expect(chatHistoryErrorStatus('no_message_provided')).toBe(400);
        expect(chatHistoryErrorStatus('message_too_long')).toBe(400);
        expect(chatHistoryErrorStatus('unexpected_error')).toBe(500);
    });
});

describe('poll delay (spec 8.5)', () => {
    it('polls every 2 seconds before 30 seconds and backs off to 5 seconds after', () => {
        expect(CHAT_POLL_INTERVAL_MS).toBe(2000);
        expect(CHAT_POLL_BACKOFF_MS).toBe(5000);
        expect(CHAT_POLL_BACKOFF_AFTER_MS).toBe(30000);
        expect(chatPollDelay(0)).toBe(2000);
        expect(chatPollDelay(29999)).toBe(2000);
        expect(chatPollDelay(30000)).toBe(5000);
        expect(chatPollDelay(120000)).toBe(5000);
    });

    it('honours caller interval and backoff overrides', () => {
        expect(chatPollDelay(100, { intervalMs: 250, backoffMs: 900, afterMs: 1000 })).toBe(250);
        expect(chatPollDelay(1000, { intervalMs: 250, backoffMs: 900, afterMs: 1000 })).toBe(900);
    });
});

describe('debounce', () => {
    it('debounces search calls at 250 ms and can flush or cancel', () => {
        vi.useFakeTimers();
        try {
            const fn = vi.fn();
            const deb = createDebouncer(fn, 250);
            deb.schedule('a');
            deb.schedule('ab');
            expect(deb.pending()).toBe(true);
            vi.advanceTimersByTime(249);
            expect(fn).not.toHaveBeenCalled();
            vi.advanceTimersByTime(1);
            expect(fn).toHaveBeenCalledTimes(1);
            expect(fn).toHaveBeenLastCalledWith('ab');
            deb.schedule('abc');
            deb.cancel();
            vi.advanceTimersByTime(500);
            expect(fn).toHaveBeenCalledTimes(1);
            deb.schedule('abcd');
            deb.flush();
            expect(fn).toHaveBeenLastCalledWith('abcd');
        } finally {
            vi.useRealTimers();
        }
    });
});
