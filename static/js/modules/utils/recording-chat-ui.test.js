/**
 * Recording-specific saved-chat UI helpers: gating, stale/saved status,
 * composer footer, delete selection and drawer placement.
 */
import { describe, expect, it } from 'vitest';
import {
    chatDrawerPlacement, chatPersistenceStatus, isPersistentRecordingChat,
    recordingChatFooter, savedChatRowMark, staleChatInfo, staleReasonKey,
} from './recording-chat-ui.js';
import { chatHistoryConfig, pickNextChatAfterDelete } from './chat-history-ui.js';

describe('chatHistoryConfig and recording gating', () => {
    it('shares the normalized bootstrap config', () => {
        expect(chatHistoryConfig({}).enabled).toBe(false);
        expect(chatHistoryConfig({
            chatHistory: { adminEnabled: true, userEnabled: true, enabled: true, days: 90, userId: 7 },
        })).toEqual({
            adminEnabled: true, userEnabled: true, enabled: true, days: 90, userId: '7',
        });
    });

    it('enables saved chats only for non-incognito server recordings', () => {
        const cfg = { chatHistory: { enabled: true, adminEnabled: true, userEnabled: true, days: 90 } };
        expect(isPersistentRecordingChat(cfg, { id: 12 })).toBe(true);
        expect(isPersistentRecordingChat(cfg, { id: '12' })).toBe(true);
        expect(isPersistentRecordingChat(cfg, { id: 12, incognito: true })).toBe(false);
        expect(isPersistentRecordingChat(cfg, { id: 'incognito' })).toBe(false);
        expect(isPersistentRecordingChat(cfg, { id: 12 }, true)).toBe(false);
        expect(isPersistentRecordingChat({ chatHistory: { enabled: false } }, { id: 12 })).toBe(false);
        expect(isPersistentRecordingChat(cfg, null)).toBe(false);
    });
});

describe('stale and persistence status', () => {
    it('maps stale reasons and the banner', () => {
        expect(staleReasonKey('trim')).toBe('chatHistory.stale.reasonTrim');
        expect(staleReasonKey('edit')).toBe('chatHistory.stale.reasonEdit');
        expect(staleReasonKey('transcription')).toBe('chatHistory.stale.reasonTranscription');
        expect(staleReasonKey('recording')).toBe('chatHistory.stale.reasonRecording');
        expect(staleReasonKey('unknown')).toBeNull();
        expect(staleChatInfo({ stale_at: '2026-12-30T10:00:00Z', stale_reason: 'trim' })).toEqual({
            stale: true, bannerKey: 'chatHistory.stale.banner', reasonKey: 'chatHistory.stale.reasonTrim',
        });
        expect(staleChatInfo({})).toEqual({ stale: false, bannerKey: null, reasonKey: null });
    });

    it('covers saving, saved with retention, unlimited retention and drafts', () => {
        expect(chatPersistenceStatus({ enabled: true, streaming: true })).toMatchObject({
            mode: 'saving', indicatorKey: 'chatHistory.status.saving', indicatorState: 'saving',
        });
        expect(chatPersistenceStatus({ enabled: true, hasSavedChat: true, days: 90 })).toMatchObject({
            mode: 'saved', indicatorKey: 'chatHistory.status.saved',
            primaryKey: 'chatHistory.status.savedToAccount',
            retentionKey: 'chatHistory.status.keptDays', retentionParams: { days: 90 },
        });
        expect(chatPersistenceStatus({ enabled: true, hasSavedChat: true, days: 0 })).toMatchObject({
            retentionKey: 'chatHistory.status.keptUntilDeleted', retentionParams: {},
        });
        expect(chatPersistenceStatus({ enabled: true, hasDraftText: true })).toMatchObject({
            mode: 'draft', primaryKey: 'chatHistory.status.draft', retentionKey: null,
        });
        expect(chatPersistenceStatus({ enabled: false, adminEnabled: true, userEnabled: false })).toMatchObject({
            mode: 'legacy', historyOff: true,
        });
        expect(chatPersistenceStatus({ enabled: false, adminEnabled: false, userEnabled: true })).toMatchObject({
            mode: 'legacy', historyOff: false,
        });
    });

    it('builds the footer lines with transcription and incognito priority', () => {
        const cfg = { chatHistory: { enabled: true, adminEnabled: true, userEnabled: true, days: 90 } };
        expect(recordingChatFooter({
            chatHistory: cfg, recording: { id: 1, status: 'COMPLETED' },
            processed: { isError: true }, messageCount: 2,
        })).toEqual([{ key: 'chat.cannotChatTranscriptionFailed', kind: 'info' }]);
        expect(recordingChatFooter({
            chatHistory: cfg, recording: { id: 1, status: 'PROCESSING' },
            processed: {}, messageCount: 0,
        })).toEqual([{ key: 'chat.availableAfterTranscription', kind: 'meta' }]);
        expect(recordingChatFooter({
            chatHistory: cfg, recording: { id: 1, incognito: true, status: 'COMPLETED' },
            processed: {}, messageCount: 2,
        })).toEqual([{ key: 'chat.incognitoNotSaved', kind: 'meta' }]);
        expect(recordingChatFooter({
            chatHistory: { chatHistory: { enabled: false } },
            recording: { id: 1, status: 'COMPLETED' }, processed: {}, messageCount: 2,
        })).toEqual([{ key: 'chat.keptUntilTabCloses', kind: 'meta' }]);
        expect(recordingChatFooter({
            chatHistory: cfg, recording: { id: 1, status: 'COMPLETED' }, processed: {},
            messageCount: 2, hasSavedChat: true, streaming: true,
        })).toEqual([{ key: 'chatHistory.status.saving', kind: 'status', state: 'saving' }]);
        expect(recordingChatFooter({
            chatHistory: cfg, recording: { id: 1, status: 'COMPLETED' }, processed: {},
            messageCount: 2, hasSavedChat: true,
        })).toEqual([
            { key: 'chatHistory.status.savedToAccount', kind: 'status', state: 'saved' },
            { key: 'chatHistory.status.keptDays', params: { days: 90 }, kind: 'meta' },
        ]);
        expect(recordingChatFooter({
            chatHistory: cfg, recording: { id: 1, status: 'COMPLETED' }, processed: {},
            messageCount: 0, hasDraftText: true,
        })).toEqual([{ key: 'chatHistory.status.draft', kind: 'status', state: 'draft' }]);
    });
});

describe('recording row chat mark', () => {
    it('uses the server flag until the recording list is loaded', () => {
        expect(savedChatRowMark({ hasSavedChats: true })).toBe('chat');
        expect(savedChatRowMark({ hasSavedChats: false })).toBeNull();
        expect(savedChatRowMark({ listState: { items: [], loaded: false }, hasSavedChats: true })).toBe('chat');
        expect(savedChatRowMark({ listState: { items: [], loaded: true, query: '' }, hasSavedChats: true })).toBeNull();
        expect(savedChatRowMark({ listState: { items: [{ id: 1 }], loaded: true, query: '' } })).toBe('chat');
        expect(savedChatRowMark({
            listState: { items: [], loaded: true, query: '', errorCode: 'network' }, hasSavedChats: true,
        })).toBe('chat');
        expect(savedChatRowMark({ listState: { items: [], loaded: true, query: 'missing' }, hasSavedChats: true })).toBe('chat');
        expect(savedChatRowMark({ listState: { items: [], loaded: true, query: 'missing' }, hasSavedChats: false })).toBeNull();
        expect(savedChatRowMark({ hasSavedChats: true, answering: true })).toBe('answering');
    });
});

describe('delete selection and drawer placement', () => {
    it('chooses the next chat after a delete or null for a draft', () => {
        const chats = [{ id: 4 }, { id: 3 }, { id: 2 }];
        expect(pickNextChatAfterDelete(chats, 4)).toEqual({ id: 3 });
        expect(pickNextChatAfterDelete(chats, 3)).toEqual({ id: 4 });
        expect(pickNextChatAfterDelete([{ id: 4 }], 4)).toBeNull();
        expect(pickNextChatAfterDelete(null, 1)).toBeNull();
    });

    it('places the drawer by dock state and narrow width', () => {
        expect(chatDrawerPlacement('floating', 600)).toBe('left');
        expect(chatDrawerPlacement('dock-left', 600)).toBe('left');
        expect(chatDrawerPlacement('dock-right', 600)).toBe('right');
        expect(chatDrawerPlacement('dock-full', 900)).toBe('rail');
        expect(chatDrawerPlacement('floating', 480)).toBe('replace');
        expect(chatDrawerPlacement('dock-full', 519)).toBe('replace');
        expect(chatDrawerPlacement('floating', 520)).toBe('left');
    });
});
