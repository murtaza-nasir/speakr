/**
 * Pure view-model helpers shared by saved Ambrose chats on recordings and
 * the Ask page: history gating config, chat grouping/titles/counts, row
 * activity time, list state, ordering, title validation, error status by
 * code and debounced search.
 *
 * No Vue, DOM or fetch here, so the rules run under node-env vitest.
 */

export const CHAT_TITLE_MAX = 120;
export const CHAT_SEARCH_DEBOUNCE_MS = 250;
export const CHAT_POLL_INTERVAL_MS = 2000;
export const CHAT_POLL_BACKOFF_MS = 5000;
export const CHAT_POLL_BACKOFF_AFTER_MS = 30000;

export const CHAT_GROUPS = [
    { key: 'pinned', labelKey: 'chatHistory.groups.pinned' },
    { key: 'today', labelKey: 'chatHistory.groups.today' },
    { key: 'yesterday', labelKey: 'chatHistory.groups.yesterday' },
    { key: 'previous7Days', labelKey: 'chatHistory.groups.previous7Days' },
    { key: 'older', labelKey: 'chatHistory.groups.older' },
];

const translate = (t, key, params) => {
    if (typeof t !== 'function') return '';
    try {
        const value = t(key, params);
        return typeof value === 'string' && value && value !== key ? value : '';
    } catch (_) { return ''; }
};

/** Normalize the `chatHistory` bootstrap config (block or page config). */
export function chatHistoryConfig(config) {
    const source = config && typeof config === 'object' ? config : {};
    const raw = (source.chatHistory && typeof source.chatHistory === 'object')
        ? source.chatHistory
        : (source.chat_history && typeof source.chat_history === 'object'
            ? source.chat_history
            : source);
    const enabled = raw.enabled === true
        || (source.enabled === true && source !== raw);
    const adminEnabled = raw.adminEnabled !== undefined
        ? !!raw.adminEnabled
        : (raw.admin_enabled !== undefined ? !!raw.admin_enabled : enabled);
    const userEnabled = raw.userEnabled !== undefined
        ? !!raw.userEnabled
        : (raw.user_enabled !== undefined ? !!raw.user_enabled : enabled);
    const rawDays = raw.days !== undefined ? raw.days
        : (raw.chat_history_days !== undefined ? raw.chat_history_days : 0);
    const daysValue = Number(rawDays);
    const days = Number.isFinite(daysValue) && daysValue >= 0 ? Math.floor(daysValue) : 0;
    const rawUser = raw.userId !== undefined ? raw.userId
        : (raw.user_id !== undefined ? raw.user_id
            : (source.currentUserId !== undefined ? source.currentUserId
                : (source.userId !== undefined ? source.userId : null)));
    return {
        adminEnabled,
        userEnabled,
        enabled,
        days,
        userId: rawUser === null || rawUser === undefined ? '' : String(rawUser),
    };
}

/** Trim and validate a chat title (max 120 characters after trimming). */
export function normalizeChatTitle(value) {
    const title = typeof value === 'string' ? value.trim() : '';
    if (!title) return { ok: false, code: 'empty', title: '' };
    if (title.length > CHAT_TITLE_MAX) return { ok: false, code: 'too_long', title: title.slice(0, CHAT_TITLE_MAX) };
    return { ok: true, code: null, title };
}

/** The i18n key for a title validation failure, or null when valid. */
export function chatTitleErrorKey(code) {
    if (code === 'empty') return 'chatHistory.actions.renameEmpty';
    if (code === 'too_long') return 'chatHistory.actions.renameTooLong';
    return null;
}

export function chatTitle(chat, t) {
    const raw = chat && typeof chat.title === 'string' ? chat.title.trim() : '';
    if (raw) return raw;
    return translate(t, 'chatHistory.untitled') || 'Untitled chat';
}

export function chatMessageCount(chat) {
    const count = Number(chat && chat.message_count);
    return Number.isFinite(count) && count > 0 ? Math.floor(count) : 0;
}

export function messageCountText(chat, t, tc) {
    const count = chatMessageCount(chat);
    if (typeof tc === 'function') {
        try {
            const value = tc('chatHistory.messageCount', count, { count });
            if (typeof value === 'string' && value && value !== 'chatHistory.messageCount') return value;
        } catch (_) { /* fall back */ }
    }
    const one = translate(t, 'chatHistory.messageCount', { count }) || `${count} message`;
    const many = translate(t, 'chatHistory.messageCountPlural', { count }) || `${count} messages`;
    return count === 1 ? one : many;
}

const toDate = (value) => {
    if (value instanceof Date) return value;
    if (typeof value === 'number' && isFinite(value)) return new Date(value);
    const parsed = Date.parse(value);
    return new Date(Number.isFinite(parsed) ? parsed : 0);
};

/** Activity timestamp (ms) of one chat, 0 when missing or invalid. */
export function chatActivityTimestamp(chat) {
    if (!chat || typeof chat !== 'object') return 0;
    const raw = chat.last_activity_at || chat.updated_at || chat.created_at;
    const parsed = Date.parse(raw || '');
    return Number.isFinite(parsed) ? parsed : 0;
}

/** Sort chats pinned first, then newest activity, then highest id. */
export function sortChats(chats) {
    const list = Array.isArray(chats) ? chats.slice() : [];
    return list.sort((a, b) => {
        const pa = a && a.pinned ? 1 : 0;
        const pb = b && b.pinned ? 1 : 0;
        if (pa !== pb) return pb - pa;
        const ta = chatActivityTimestamp(a);
        const tb = chatActivityTimestamp(b);
        if (ta !== tb) return tb - ta;
        return Number((b && b.id) || 0) - Number((a && a.id) || 0);
    });
}

/** The most recently active chat, pinned or not, or null when empty. */
export function latestChatByActivity(chats) {
    const list = (Array.isArray(chats) ? chats : []).filter(Boolean);
    if (!list.length) return null;
    return list.slice().sort((a, b) => {
        const ta = chatActivityTimestamp(a);
        const tb = chatActivityTimestamp(b);
        if (ta !== tb) return tb - ta;
        return Number((b && b.id) || 0) - Number((a && a.id) || 0);
    })[0];
}

/** The group key of one chat: pinned first, then the local calendar day. */
export function chatGroupKey(chat, now = Date.now()) {
    if (chat && chat.pinned) return 'pinned';
    const ts = chatActivityTimestamp(chat);
    if (!ts) return 'older';
    const current = toDate(now);
    const startOfToday = new Date(current.getFullYear(), current.getMonth(), current.getDate()).getTime();
    const dayMs = 24 * 60 * 60 * 1000;
    if (ts >= startOfToday) return 'today';
    if (ts >= startOfToday - dayMs) return 'yesterday';
    if (ts >= startOfToday - 7 * dayMs) return 'previous7Days';
    return 'older';
}

/** Group a sorted chat list into Pinned, Today, Yesterday, Previous 7 days, Older. */
export function groupChats(chats, { now = Date.now() } = {}) {
    const buckets = new Map(CHAT_GROUPS.map((group) => [group.key, []]));
    for (const chat of Array.isArray(chats) ? chats : []) {
        if (!chat) continue;
        const key = chatGroupKey(chat, now);
        if (buckets.has(key)) buckets.get(key).push(chat);
    }
    return CHAT_GROUPS
        .map((group) => ({ key: group.key, labelKey: group.labelKey, items: buckets.get(group.key) }))
        .filter((group) => group.items.length > 0);
}

/** Row meta: a short label (time today, date earlier) and the absolute title. */
export function chatActivityTime(chat, { now = Date.now(), locale = undefined } = {}) {
    const ts = chatActivityTimestamp(chat);
    if (!ts) return { label: '', title: '', iso: '' };
    const date = new Date(ts);
    const current = toDate(now);
    const sameDay = date.getFullYear() === current.getFullYear()
        && date.getMonth() === current.getMonth()
        && date.getDate() === current.getDate();
    const sameYear = date.getFullYear() === current.getFullYear();
    const opts = locale ? { locale } : {};
    const time = new Intl.DateTimeFormat(opts.locale, { hour: 'numeric', minute: '2-digit' }).format(date);
    const monthDay = new Intl.DateTimeFormat(opts.locale, { month: 'short', day: 'numeric' }).format(date);
    const fullDate = new Intl.DateTimeFormat(opts.locale, { year: 'numeric', month: 'short', day: 'numeric' }).format(date);
    const absolute = new Intl.DateTimeFormat(opts.locale, {
        year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
    }).format(date);
    return {
        label: sameDay ? time : (sameYear ? monthDay : fullDate),
        title: absolute,
        iso: date.toISOString(),
    };
}

/** The inline list state for the drawer/sheet/rail when there are no rows yet. */
export function chatListViewState({ loading = false, error = null, items = [], query = '' } = {}) {
    const list = Array.isArray(items) ? items : [];
    if (loading && list.length === 0) return 'loading';
    if (error && list.length === 0) return 'error';
    if (list.length === 0) return String(query || '').trim() ? 'noResults' : 'empty';
    return 'list';
}

/** Most recent remaining chat after deleting one, or null for a new draft. */
export function pickNextChatAfterDelete(chats, deletedId) {
    const list = Array.isArray(chats) ? chats : [];
    const next = list.find((chat) => chat && String(chat.id) !== String(deletedId));
    return next || null;
}

/** Polling delay: 2 s normally, backing off to 5 s after 30 s (spec 8.5). */
export function chatPollDelay(elapsedMs, options = {}) {
    const interval = options.intervalMs !== undefined ? Number(options.intervalMs) : CHAT_POLL_INTERVAL_MS;
    const backoff = options.backoffMs !== undefined ? Number(options.backoffMs) : CHAT_POLL_BACKOFF_MS;
    const after = options.afterMs !== undefined ? Number(options.afterMs) : CHAT_POLL_BACKOFF_AFTER_MS;
    const elapsed = Number(elapsedMs) || 0;
    return elapsed >= after ? backoff : interval;
}

/** The HTTP-like status the shared chat turns use for a store error code. */
export function chatHistoryErrorStatus(code) {
    if (code === 'network_error' || code === 'aborted') return 0;
    if (code === 'persistent_chats_disabled' || code === 'chat_history_disabled'
            || code === 'inquire_disabled' || code === 'not_authorized'
            || code === 'permission_denied' || code === 'budget_exceeded') return 403;
    if (code === 'chat_limit_reached' || code === 'chat_not_empty'
            || code === 'turn_in_progress' || code === 'chat_context_stale') return 409;
    if (code === 'chat_not_found' || code === 'recording_not_found') return 404;
    if (code === 'chat_client_not_configured'
            || code === 'chat_openrouter_not_configured') return 503;
    if (code === 'history_not_allowed') return 400;
    if (typeof code === 'string' && (code.startsWith('invalid_')
            || code.startsWith('no_') || code.startsWith('message_'))) return 400;
    return 500;
}

/** A trailing-edge debounce with cancel/flush for the 250 ms chat search. */
export function createDebouncer(fn, wait = CHAT_SEARCH_DEBOUNCE_MS, clock = {}) {
    const set = typeof clock.setTimeout === 'function' ? clock.setTimeout
        : (typeof setTimeout === 'function' ? setTimeout : null);
    const clear = typeof clock.clearTimeout === 'function' ? clock.clearTimeout
        : (typeof clearTimeout === 'function' ? clearTimeout : null);
    let timer = null;
    let lastArgs = null;
    const run = () => {
        timer = null;
        const args = lastArgs || [];
        lastArgs = null;
        fn(...args);
    };
    return {
        schedule(...args) {
            lastArgs = args;
            if (timer !== null && clear) clear(timer);
            if (set) timer = set(run, wait);
        },
        cancel() {
            if (timer !== null && clear) clear(timer);
            timer = null;
            lastArgs = null;
        },
        flush() {
            if (timer === null) return;
            if (clear) clear(timer);
            run();
        },
        pending: () => timer !== null,
    };
}
