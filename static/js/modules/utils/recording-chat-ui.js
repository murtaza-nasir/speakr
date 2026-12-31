/**
 * Recording-specific saved-chat UI helpers (phase 5): recording gating,
 * stale and persistence status copy, the composer footer lines and desktop
 * drawer placement. Generic chat grouping, titles, counts, list state and
 * search debounce live in chat-history-ui.js.
 *
 * No Vue, DOM or fetch here, so the rules run under node-env vitest.
 */

import { chatHistoryConfig } from './chat-history-ui.js';

const CHAT_DRAWER_NARROW_PX = 520;

/** Whether a recording may use saved chats: enabled, not incognito, a server id. */
export function isPersistentRecordingChat(config, recording, runtimeDisabled = false) {
    if (runtimeDisabled === true) return false;
    const cfg = chatHistoryConfig(config);
    if (!cfg.enabled) return false;
    if (!recording || typeof recording !== 'object') return false;
    if (recording.incognito === true || recording.id === 'incognito') return false;
    return recording.id !== undefined && recording.id !== null && /^\d+$/.test(String(recording.id));
}

/** The i18n key for a stale chat's reason, or null when unknown. */
export function staleReasonKey(reason) {
    switch (reason) {
    case 'trim': return 'chatHistory.stale.reasonTrim';
    case 'edit': return 'chatHistory.stale.reasonEdit';
    case 'transcription': return 'chatHistory.stale.reasonTranscription';
    case 'recording': return 'chatHistory.stale.reasonRecording';
    default: return null;
    }
}

export function staleChatInfo(chat) {
    if (!chat || !chat.stale_at) return { stale: false, bannerKey: null, reasonKey: null };
    return {
        stale: true,
        bannerKey: 'chatHistory.stale.banner',
        reasonKey: staleReasonKey(chat.stale_reason),
    };
}

/**
 * Saved/draft status copy in the chat header and under the composer.
 * Returns keys (not translated strings) so templates can call t().
 */
export function chatPersistenceStatus(options = {}) {
    const {
        enabled = false,
        adminEnabled = true,
        userEnabled = true,
        days = 0,
        streaming = false,
        saving = false,
        hasSavedChat = false,
        hasDraftText = false,
    } = options;
    if (!enabled) {
        return {
            mode: 'legacy',
            historyOff: !!adminEnabled && !userEnabled,
            indicatorKey: null,
            indicatorState: null,
            primaryKey: null,
            retentionKey: null,
            retentionParams: {},
        };
    }
    if (streaming || saving) {
        return {
            mode: 'saving',
            indicatorKey: 'chatHistory.status.saving',
            indicatorState: 'saving',
            primaryKey: null,
            retentionKey: null,
            retentionParams: {},
        };
    }
    if (hasSavedChat) {
        const retained = Number(days) > 0;
        return {
            mode: 'saved',
            indicatorKey: 'chatHistory.status.saved',
            indicatorState: 'saved',
            primaryKey: 'chatHistory.status.savedToAccount',
            retentionKey: retained ? 'chatHistory.status.keptDays' : 'chatHistory.status.keptUntilDeleted',
            retentionParams: retained ? { days: Number(days) } : {},
        };
    }
    if (hasDraftText) {
        return {
            mode: 'draft',
            indicatorKey: null,
            indicatorState: null,
            primaryKey: 'chatHistory.status.draft',
            retentionKey: null,
            retentionParams: {},
        };
    }
    return {
        mode: 'empty',
        indicatorKey: null,
        indicatorState: null,
        primaryKey: null,
        retentionKey: null,
        retentionParams: {},
    };
}

/** The list of strings under the composer; transcription errors keep priority. */
export function recordingChatFooter(options = {}) {
    const {
        chatHistory,
        recording,
        processed,
        messageCount = 0,
        streaming = false,
        saving = false,
        hasSavedChat = false,
        hasDraftText = false,
    } = options;
    const incognito = !!(recording && (recording.incognito === true || recording.id === 'incognito'));
    const failed = !!(processed && processed.isError);
    const completed = !!(recording && (
        recording.status === 'COMPLETED' || recording.status === undefined));
    if (failed) {
        return [{ key: 'chat.cannotChatTranscriptionFailed', kind: 'info' }];
    }
    if (recording && recording.status !== undefined && !completed) {
        return [{ key: 'chat.availableAfterTranscription', kind: 'meta' }];
    }
    if (incognito) {
        return [{ key: 'chat.incognitoNotSaved', kind: 'meta' }];
    }
    const cfg = chatHistoryConfig(chatHistory);
    if (!cfg.enabled) {
        return messageCount > 0
            ? [{ key: 'chat.keptUntilTabCloses', kind: 'meta' }]
            : [];
    }
    const status = chatPersistenceStatus({
        enabled: true, adminEnabled: cfg.adminEnabled, userEnabled: cfg.userEnabled,
        days: cfg.days, streaming, saving, hasSavedChat, hasDraftText,
    });
    const lines = [];
    if (status.mode === 'saving' && status.indicatorKey) {
        lines.push({ key: status.indicatorKey, kind: 'status', state: status.indicatorState });
    } else if (status.primaryKey) {
        lines.push({ key: status.primaryKey, kind: 'status', state: status.mode });
    }
    if (status.retentionKey) {
        lines.push({ key: status.retentionKey, params: status.retentionParams, kind: 'meta' });
    }
    return lines;
}

/**
 * The chat mark on a recording's list row: `answering`, `chat`, or null.
 *
 * A loaded, unfiltered list is current and decides by its rows. Before the
 * list has been fetched (or while a search/error hides its contents), the
 * server's `has_saved_chats` flag keeps the mark visible on a reload.
 */
export function savedChatRowMark({ listState = null, hasSavedChats = false, answering = false } = {}) {
    if (answering) return 'answering';
    const items = listState && Array.isArray(listState.items) ? listState.items : [];
    const query = listState && typeof listState.query === 'string' ? listState.query.trim() : '';
    const current = !!(listState && listState.loaded && !listState.errorCode && !query);
    if (current) return items.length > 0 ? 'chat' : null;
    return hasSavedChats ? 'chat' : null;
}

/** Where the desktop drawer sits for the panel's dock state and width. */
export function chatDrawerPlacement(panelState, width) {
    if (!Number.isFinite(Number(width)) || Number(width) < CHAT_DRAWER_NARROW_PX) return 'replace';
    if (panelState === 'dock-right') return 'right';
    if (panelState === 'dock-full') return 'rail';
    return 'left';
}
