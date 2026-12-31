/** The list of saved chats as it is shown (chat-history-ui.js). */
import { describe, expect, it } from 'vitest';
import {
    CHAT_TITLE_MAX, chatActivityTime, chatGroupKey, chatListViewState, chatPollDelay, chatTitle,
    chatTitleProblem, groupChats, sortChats,
} from './chat-history-ui.js';

const at = (month, day, hour = 12, minute = 0) => new Date(2026, month - 1, day, hour, minute).toISOString();
const now = new Date(2026, 11, 30, 15, 0).getTime();
const chats = [
    { id: 1, pinned: true, last_activity_at: at(12, 20) },
    { id: 2, last_activity_at: at(12, 30, 14, 5) },
    { id: 3, last_activity_at: at(12, 29, 9) },
    { id: 4, last_activity_at: at(12, 26, 10) },
    { id: 5, last_activity_at: at(12, 1, 10) },
];

it('sorts pinned chats first, then the latest activity', () => {
    expect(sortChats([chats[2], chats[0], chats[1]]).map((chat) => chat.id)).toEqual([1, 2, 3]);
});

it('groups by day and leaves out empty groups', () => {
    expect(chats.map((chat) => chatGroupKey(chat, now))).toEqual(['pinned', 'today', 'yesterday', 'previous7Days', 'older']);
    expect(chatGroupKey({}, now)).toBe('older');
    expect(groupChats([chats[1], chats[4]], now).map((group) => [group.labelKey, group.items.length]))
        .toEqual([['chatHistory.groups.today', 1], ['chatHistory.groups.older', 1]]);
});

it('shows the hour today and the date before', () => {
    const today = chatActivityTime(chats[1], { now, locale: 'en-US' });
    expect(today.label).toMatch(/2:05/);
    expect(today.title).toContain('2026');
    expect(chatActivityTime(chats[2], { now, locale: 'en-US' }).label).toBe('Dec 29');
    expect(chatActivityTime({ created_at: '2025-03-04T12:00:00Z' }, { now, locale: 'en-US' }).label).toContain('2025');
    expect(chatActivityTime({}, { now })).toEqual({ label: '', title: '' });
});

it('names a chat without a title and checks new titles', () => {
    expect(chatTitle({ title: ' Sales call ' }, (key) => key)).toBe('Sales call');
    expect(chatTitle({ title: null }, (key) => key)).toBe('chatHistory.untitled');
    expect(chatTitleProblem('')).toBe('chatHistory.actions.renameEmpty');
    expect(chatTitleProblem('x'.repeat(CHAT_TITLE_MAX))).toBe(null);
    expect(chatTitleProblem('x'.repeat(CHAT_TITLE_MAX + 1))).toBe('chatHistory.actions.renameTooLong');
});

describe('what the list shows', () => {
    const view = (state) => chatListViewState({ loading: false, error: null, items: [], query: '', ...state });

    it('is its rows, also while more are loading, or why there are none', () => {
        expect(view({ items: chats, loading: true })).toBe('list');
        expect(view({ loading: true })).toBe('loading');
        expect(view({ error: 'Broken' })).toBe('error');
        expect(view({ query: 'x' })).toBe('noResults');
        expect(view({})).toBe('empty');
    });
});

it('looks at a running answer every 2 seconds, later every 5', () => {
    expect([0, 29999, 30000].map(chatPollDelay)).toEqual([2000, 2000, 5000]);
});
