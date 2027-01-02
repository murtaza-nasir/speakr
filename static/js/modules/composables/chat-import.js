/**
 * Import of the recording chats that exist only in this browser tab
 * (chat-threads.js) into saved chats. Temporary: useful once, after saved
 * chats were turned on, and to be removed in a later release. All of it is
 * here, in templates/components/detail/chat-import.html, in the keys
 * chatHistory.import.*, and where recording-chats.js calls useChatImport.
 *
 * Finished questions and answers are sent to POST /api/chats/import. A chat
 * leaves the tab only when the server has confirmed it; the others stay and
 * can be read and continued from the list of chats.
 */

import { requestChats } from '../utils/chats-api.js';
import { chatErrorText } from '../assistant/turns.js';
import { confirmDialog } from '../utils/dialogs.js';
import { INCOGNITO_KEY, threadKey } from './chat-threads.js';

export const MAX_MESSAGES = 200;
const MAX_CHATS = 20;                   // of one request
const MAX_BYTES = 4.5 * 1024 * 1024;    // the server takes 5 MB
const KEPT_PREFIX = 'speakr.chatImportKept.';             // sessionStorage: not now
const DISMISSED_PREFIX = 'speakr.chatImportDismissed.';   // localStorage: do not ask again

const pick = (object, keys) => Object.fromEntries(keys.filter((key) => object[key] != null).map((key) => [key, object[key]]));

const sourceOf = (source) => (source.kind === 'library'
    ? pick(source, ['n', 'kind', 'recording_id', 'seconds'])
    : { ...pick(source, ['n', 'kind', 'marker', 'segment_index', 'start_time', 'end_time', 'speaker']), verified: !!source.verified });

/** Messages copied from a saved chat when it was turned off are not tab-only chats. */
const isServerCopy = (message) => !!(message.serverCopy || message.serverId != null);

/** The finished questions of a thread with their answers, in the form the server takes. */
function finishedPairs(thread) {
    const messages = [];
    const tabMessages = thread.messages.filter((message) => message && !isServerCopy(message));
    tabMessages.forEach((answer, i) => {
        const question = tabMessages[i - 1];
        if (!question || question.role !== 'user' || answer.role !== 'assistant' || answer.failed || answer.streaming) return;
        if (!question.content.trim() || !(answer.content || '').trim()) return;
        const entry = { role: 'assistant', content: answer.content };
        if (answer.activitySummary) entry.activity = answer.activitySummary;
        if (answer.sources && answer.sources.length) entry.sources = answer.sources.map(sourceOf);
        messages.push({ role: 'user', content: question.content }, entry);
    });
    return messages;
}

/** The chats of this tab that can be imported: {chats, cut}; `cut` when one is longer than the server takes. */
export function importableChats(threads) {
    let cut = false;
    const chats = [];
    for (const thread of Object.values(threads)) {
        if (thread.incognito || thread.key === INCOGNITO_KEY || !thread.recordingId || thread.loading) continue;
        const messages = finishedPairs(thread);
        if (messages.length > MAX_MESSAGES) cut = true;
        if (messages.length) chats.push({ recording_id: Number(thread.recordingId), messages: messages.slice(-MAX_MESSAGES) });
    }
    return { chats, cut };
}

/** Split chats into requests the server accepts; `tooLarge` are those that fit in none. */
export function importBatches(chats, maxBytes = MAX_BYTES) {
    const batches = [];
    const tooLarge = [];
    let room = 0;
    for (const chat of chats) {
        const size = new TextEncoder().encode(JSON.stringify(chat)).length + 1;
        if (size > maxBytes) {
            tooLarge.push(chat);
            continue;
        }
        const batch = batches[batches.length - 1];
        if (!batch || size > room || batch.length === MAX_CHATS) {
            batches.push([chat]);
            room = maxBytes - size;
        } else {
            batch.push(chat);
            room -= size;
        }
    }
    return { batches, tooLarge };
}

/**
 * opts: {threads (chat-threads.js), userId, isOn(), onImported(chats),
 * keepDraft(scope, text), t, tc, toast}
 */
export function useChatImport({ threads, userId, isOn, onImported, keepDraft, t, tc, toast }) {
    const { ref, computed } = window.Vue;
    const importable = computed(() => (isOn() ? importableChats(threads.state.threads) : { chats: [], cut: false }));
    const importCount = computed(() => importable.value.chats.length);
    const importBusy = ref(false);

    const runChatImport = async () => {
        const { chats } = importable.value;
        if (importBusy.value || !chats.length) return;
        importBusy.value = true;
        const saved = [];
        const { batches, tooLarge } = importBatches(chats);
        const codes = new Set(tooLarge.length ? ['body_too_large'] : []);
        try {
            for (const batch of batches) {
                const result = await requestChats('POST', '/api/chats/import', { chats: batch });
                if (typeof result.imported !== 'number') break;
                result.errors.forEach((error) => codes.add(error.code));
                const failed = new Set(result.errors.map((error) => error.index));
                const done = batch.filter((_chat, i) => !failed.has(i)).map((chat) => chat.recording_id);
                done.forEach((id) => keepDraft(`recording:${id}`, threads.get(threadKey({ id })).input));
                threads.drop(done);
                saved.push(...result.chats);
            }
        } catch (error) {
            codes.add(error.code);
        }
        importBusy.value = false;
        if (saved.length === chats.length) {
            toast(tc('chatHistory.import.success', saved.length), 'fa-check-circle', 4000, 'success');
        } else {
            const said = saved.length ? t('chatHistory.import.partial', { saved: saved.length, total: chats.length })
                : t('chatHistory.import.failed');
            const reasons = [...codes].map((code) => chatErrorText(code, t, ''));
            toast([said, ...reasons].filter(Boolean).join(' '), 'fa-exclamation-circle', 8000, 'error');
        }
        if (saved.length) await onImported(saved);
    };

    /** Ask once in this tab whether to import, unless that was declined for good. */
    const offerImport = async () => {
        const count = importCount.value;
        const kept = KEPT_PREFIX + userId;
        const dismissed = DISMISSED_PREFIX + userId;
        try {
            if (!count || sessionStorage.getItem(kept) || localStorage.getItem(dismissed)) return;
            sessionStorage.setItem(kept, '1');
        } catch (_) {
            return;     // without storage the question would come back on every recording
        }
        const reply = await confirmDialog({
            title: t('chatHistory.import.title'),
            message: tc('chatHistory.import.body', count)
                + (importable.value.cut ? '\n\n' + t('chatHistory.import.newestOnly', { max: MAX_MESSAGES }) : ''),
            confirmLabel: tc('chatHistory.import.save', count),
            cancelLabel: t('chatHistory.import.keep'),
            alternateLabel: t('chatHistory.import.dismiss'),
        });
        if (reply === true) await runChatImport();
        else if (reply === 'alternate') localStorage.setItem(dismissed, '1');
    };

    return { importCount, importBusy, runChatImport, offerImport };
}
