/**
 * The list of saved Ambrose chats as it is shown on a recording and on the
 * Ask page: order, groups, titles, counts, times and the state of the list.
 * Pure functions.
 */

export const CHAT_TITLE_MAX = 120;

const GROUPS = ['pinned', 'today', 'yesterday', 'previous7Days', 'older'];
const DAY_MS = 24 * 60 * 60 * 1000;

export const chatTitle = (chat, t) => ((chat && chat.title) || '').trim() || t('chatHistory.untitled');

/** The key of the message for a title that cannot be used, or null. */
export function chatTitleProblem(title) {
    if (!title) return 'chatHistory.actions.renameEmpty';
    return title.length > CHAT_TITLE_MAX ? 'chatHistory.actions.renameTooLong' : null;
}

const activity = (chat) => Date.parse(chat.last_activity_at || chat.updated_at || chat.created_at || '') || 0;

/** Pinned chats first, then the latest activity. */
export const sortChats = (chats) => [...chats].sort((a, b) => (
    Number(!!b.pinned) - Number(!!a.pinned) || activity(b) - activity(a) || b.id - a.id));

export function chatGroupKey(chat, now = Date.now()) {
    if (chat.pinned) return 'pinned';
    const today = new Date(now).setHours(0, 0, 0, 0);
    const at = activity(chat);
    if (at >= today) return 'today';
    if (at >= today - DAY_MS) return 'yesterday';
    return at >= today - 7 * DAY_MS ? 'previous7Days' : 'older';
}

/** The groups that have chats, in their fixed order. */
export const groupChats = (chats, now = Date.now()) => GROUPS
    .map((key) => ({
        key, labelKey: `chatHistory.groups.${key}`, items: chats.filter((chat) => chatGroupKey(chat, now) === key),
    }))
    .filter((group) => group.items.length);

/** The time of a chat: the hour today, the date before; `title` has both. */
export function chatActivityTime(chat, { now = Date.now(), locale } = {}) {
    const at = activity(chat);
    if (!at) return { label: '', title: '' };
    const date = new Date(at);
    const current = new Date(now);
    const format = (options) => new Intl.DateTimeFormat(locale, options).format(date);
    const time = { hour: 'numeric', minute: '2-digit' };
    const day = { month: 'short', day: 'numeric' };
    const full = { year: 'numeric', ...day };
    let label = format(full);
    if (date.toDateString() === current.toDateString()) label = format(time);
    else if (date.getFullYear() === current.getFullYear()) label = format(day);
    return { label, title: format({ ...full, ...time }) };
}

/** What the list shows: its rows, or why there are none. */
export function chatListViewState({ loading, error, items, query }) {
    if (items.length) return 'list';
    if (loading) return 'loading';
    if (error) return 'error';
    return query.trim() ? 'noResults' : 'empty';
}

/** Pause before the next look at an answer that arrives elsewhere: 2 s, and 5 s after half a minute. */
export const chatPollDelay = (elapsedMs) => (elapsedMs < 30000 ? 2000 : 5000);
