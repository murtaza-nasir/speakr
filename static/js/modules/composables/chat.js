/**
 * Chat composable: the recording's Ambrose chat in the main app (the
 * floating panel and the mobile chat tab).
 *
 * The chat itself is the shared AssistantChat (modules/assistant/chat.js,
 * templates/components/assistant/chat.html), also used by the Ask page.
 * This module says how a recording question is sent (POST /chat, or the
 * incognito route with the transcript in the request) and keeps the Word
 * downloads. With the library tools on, the server lets Ambrose search every
 * recording the user can access; the panel sends no filters.
 *
 * With `state.chatThreads` (chat-threads.js), each recording has its own
 * thread: the shared chat shows the open recording's thread, an answer keeps
 * arriving in the thread it started in, and a toast says when one finishes
 * while another recording is open. chatMessages, chatInput and isChatLoading
 * are then the open thread's values.
 *
 * With saved Ambrose chats (state.chatStore, composables/recording-chats.js)
 * a non-incognito recording uses the persistent store and its threads; the
 * tab-only path stays in use when persistence is off, for incognito
 * recordings, and after a 403 turns persistence off for this tab.
 */

import { filenameFromContentDisposition } from '../utils/content-disposition.js';
import { responseWithQuestion } from '../utils/chat-turn.js';
import { useAssistantChat } from '../assistant/chat.js';
import { useRecordingChats } from './recording-chats.js';
import { recordingScope } from './chat-store.js';
import { savedChatRowMark } from '../utils/recording-chat-ui.js';

export function useChat(state, utils) {
    const {
        showChat, isChatMaximized, chatMessages, chatInput,
        isChatLoading, chatMessagesRef, chatInputRef, selectedRecording
    } = state;

    const { showToast, onChatComplete, t, processedTranscription } = utils;
    const threads = state.chatThreads || null;
    const chatUtils = Object.assign({}, utils, {
        processedTranscription,
        // The phone layout is created after the chat; forward through the
        // mutable channel so the orchestrator can open/close the Chats sheet.
        openChatsSheet: (name) => (state.chatSheetOps && typeof state.chatSheetOps.open === 'function'
            ? state.chatSheetOps.open(name) : undefined),
        closeChatsSheet: () => (state.chatSheetOps && typeof state.chatSheetOps.close === 'function'
            ? state.chatSheetOps.close() : undefined),
    });

    // An answer finished in a recording that is no longer open: say where,
    // and open it on a click.
    const announce = (thread) => {
        if (!threads || !thread || thread.dropped || thread.incognito || threads.isCurrent(thread)) return;
        const list = thread.messages || [];
        const last = list[list.length - 1];
        if (!last || last.role !== 'assistant') return;
        const listed = (state.recordings && state.recordings.value || []).find((r) => String(r.id) === String(thread.recordingId));
        const title = (listed && listed.title) || thread.title || t('common.untitled');
        const params = { name: utils.assistantName || 'Ambrose', title };
        const open = utils.openRecordingById ? () => utils.openRecordingById(thread.recordingId) : null;
        if (last.failed) showToast(t('chat.answerFailedIn', params), 'fa-exclamation-circle', 6000, 'info', open);
        else showToast(t('chat.answeredIn', params), 'fa-comment-dots', 6000, 'info', open);
    };

    const isIncognito = () => !!(selectedRecording.value && selectedRecording.value.incognito === true);

    const request = ({ message, history, signal }) => {
        const recording = selectedRecording.value;
        if (isIncognito()) {
            // An incognito recording exists only in the browser: the
            // transcript travels with the question. No tools.
            return fetch('/api/recordings/incognito/chat', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                signal,
                body: JSON.stringify({
                    transcription: recording.transcription,
                    participants: recording.participants || '',
                    notes: recording.notes || '',
                    message,
                    message_history: history.map((m) => ({ role: m.role, content: m.content })),
                }),
            });
        }
        return fetch('/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            signal,
            body: JSON.stringify({
                recording_id: recording.id,
                message,
                message_history: history,
            }),
        });
    };

    const baseDisabled = () => !selectedRecording.value || selectedRecording.value.status !== 'COMPLETED' ||
        !!(processedTranscription && processedTranscription.value && processedTranscription.value.isError);

    // The recording a turn is about: its thread's, else the open one.
    const openRecordingId = (thread) => {
        if (threads && thread) return thread.recordingId;
        return selectedRecording.value && !isIncognito() ? selectedRecording.value.id : null;
    };

    // ---- Saved chats (persistent mode) ---------------------------------
    const orchestrator = state.chatStore ? useRecordingChats({
        store: state.chatStore,
        chatThreads: threads,
        config: state.chatConfig || { chatHistory: state.chatHistory || {} },
        runtimeDisabled: state.chatRuntimeDisabled,
        selectedRecording,
        processedTranscription,
        t,
        tc: utils.tc,
        showToast,
        assistantName: utils.assistantName || 'Ambrose',
        panelState: () => (state.chatPanelState ? state.chatPanelState.value : 'floating'),
        panelWidth: () => (state.chatPanelW ? state.chatPanelW.value : 480),
        legacyThread: () => (threads ? threads.current() : null),
        utils: chatUtils,
    }) : null;

    if (orchestrator) {
        if (state.chatTransport) orchestrator.setPersistHandler(state.chatTransport);
        if (state.chatView) {
            const syncView = (mode) => { state.chatView.value = mode ? orchestrator.viewRefs : null; };
            syncView(orchestrator.persistentMode.value);
            const Vue = typeof window !== 'undefined' ? window.Vue : null;
            if (Vue && typeof Vue.watch === 'function') {
                Vue.watch(() => orchestrator.persistentMode.value, syncView);
            }
        }
    }

    // ---- Tab-only chat (legacy) -----------------------------------------
    const assistant = useAssistantChat({
        messages: chatMessages, input: chatInput, loading: isChatLoading,
        scroller: chatMessagesRef, inputEl: chatInputRef,
        t, request, timestamps: true, toast: showToast,
        thread: threads ? () => threads.current() : undefined,
        // The recording a turn is about: its thread's, else the open one.
        openRecordingId,
        isDisabled: baseDisabled,
        onDone: (thread) => {
            if (onChatComplete) onChatComplete();
            if (threads) { threads.save(); announce(thread); }
        },
    });

    // ---- Saved chats assistant ------------------------------------------
    const announcePersisted = (thread) => {
        if (!thread || thread.removed || thread.incognito) return;
        const rec = selectedRecording.value;
        if (!thread.recordingId && thread.recordingId !== 0) return;
        if (rec && rec.id !== undefined && rec.id !== null && rec.id !== 'incognito'
                && String(rec.id) === String(thread.recordingId)) return;
        const list = thread.messages || [];
        const last = list[list.length - 1];
        if (!last || last.role !== 'assistant') return;
        if (last.streaming || last.status === 'streaming') return;
        const listed = (state.recordings && state.recordings.value || []).find((r) => String(r.id) === String(thread.recordingId));
        const title = (listed && listed.title) || (thread.chat && thread.chat.title) || t('common.untitled');
        const params = { name: utils.assistantName || 'Ambrose', title };
        const open = utils.openRecordingById ? () => utils.openRecordingById(thread.recordingId) : null;
        if (last.failed) showToast(t('chat.answerFailedIn', params), 'fa-exclamation-circle', 6000, 'info', open);
        else showToast(t('chat.answeredIn', params), 'fa-comment-dots', 6000, 'info', open);
    };

    const persistedAssistant = orchestrator ? useAssistantChat({
        messages: chatMessages, input: chatInput, loading: isChatLoading,
        scroller: chatMessagesRef, inputEl: chatInputRef,
        t, timestamps: true, toast: showToast,
        thread: () => orchestrator.activeThread.value,
        openRecordingId,
        historyLoading: orchestrator.openLoading,
        persist: orchestrator.persist,
        isDisabled: () => baseDisabled() || !!orchestrator.composerDisabled.value,
        onDone: (thread) => {
            if (onChatComplete) onChatComplete();
            orchestrator.persistDone(thread);
            if (threads) threads.save();
            if (thread && String(thread.key || '').startsWith('chat:')) announcePersisted(thread);
        },
    }) : null;

    if (orchestrator && persistedAssistant) {
        orchestrator.setRerender(() => persistedAssistant.rerenderCurrent());
        orchestrator.setThreadShown((focus) => {
            persistedAssistant.scrollToBottom();
            if (focus) persistedAssistant.focusInput();
        });
    }

    // The assistant the templates talk to: saved chats when the recording
    // uses them, the tab-only chat otherwise (persistence off, incognito,
    // or after a 403 turns persistence off for this tab).
    const activeAssistant = () => (orchestrator && orchestrator.persistentMode.value && persistedAssistant
        ? persistedAssistant
        : assistant);
    const assistantFacade = new Proxy({}, {
        get(_target, prop) {
            const target = activeAssistant();
            const value = target[prop];
            return typeof value === 'function' ? value.bind(target) : value;
        },
        set(_target, prop, value) {
            activeAssistant()[prop] = value;
            return true;
        },
        has(_target, prop) {
            return prop in activeAssistant();
        },
        ownKeys() {
            return Reflect.ownKeys(activeAssistant());
        },
        getOwnPropertyDescriptor(_target, prop) {
            const descriptor = Object.getOwnPropertyDescriptor(activeAssistant(), prop);
            if (descriptor) return Object.assign({}, descriptor, { configurable: true });
            return { configurable: true, enumerable: true, writable: true, value: undefined };
        },
    });

    const isChatScrolledToBottom = () => assistantFacade.following;
    const scrollChatToBottom = () => assistantFacade.scrollToBottom();
    const handleChatBubbleClick = (event) => assistantFacade.onTimelineClick(event);
    const chatMessageText = (message) => assistantFacade.messageText(message);
    const sendChatMessage = () => assistantFacade.send();
    const handleChatKeydown = (event) => assistantFacade.onKeydown(event);

    const toggleChatMaximize = () => {
        if (isChatMaximized.value) {
            isChatMaximized.value = false;
        } else {
            isChatMaximized.value = true;
            if (!showChat.value) {
                showChat.value = true;
            }
        }
    };

    // Clear empties the open recording's thread only. In saved-chat mode the
    // dialog's button is "New chat" instead (orchestrator.newChat).
    const clearChat = () => {
        if (orchestrator && orchestrator.persistentMode.value) {
            orchestrator.newChat();
            return;
        }
        if (chatMessages.value.length > 0) {
            if (threads) threads.clearCurrent();
            else { assistantFacade.stop(); chatMessages.value = []; }
            showToast(t('chat.cleared'), 'fa-broom');
        }
    };

    const downloadChat = async () => {
        if (!selectedRecording.value || chatMessages.value.length === 0) {
            showToast(t('chat.noMessagesToDownload'), 'fa-exclamation-circle');
            return;
        }
        await postChatDownload(chatMessages.value.map((m) => ({ ...m, content: chatMessageText(m) })));
    };

    // One response and the question before it, as chat-<title>-response.docx.
    const downloadChatResponse = async (index) => {
        const messages = responseWithQuestion(chatMessages.value, index);
        if (!selectedRecording.value || messages.length === 0) {
            showToast(t('chat.noMessagesToDownload'), 'fa-exclamation-circle');
            return;
        }
        await postChatDownload(messages.map((m) => ({ ...m, content: chatMessageText(m) })), 'response');
    };

    // scope 'response' marks a one-response download; it only changes the filename.
    const postChatDownload = async (messages, scope) => {
        try {
            const csrfTokenValue = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
            const response = await fetch(`/recording/${selectedRecording.value.id}/download/chat`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfTokenValue
                },
                body: JSON.stringify(scope ? { messages, scope } : { messages })
            });

            if (!response.ok) {
                const error = await response.json();
                showToast(error.error || t('chat.downloadFailed'), 'fa-exclamation-circle');
                return;
            }

            const blob = await response.blob();
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.style.display = 'none';
            a.href = url;

            const contentDisposition = response.headers.get('Content-Disposition');
            a.download = filenameFromContentDisposition(contentDisposition, scope ? 'chat-response.docx' : 'chat.docx');

            document.body.appendChild(a);
            a.click();
            window.URL.revokeObjectURL(url);
            document.body.removeChild(a);

            showToast(t('chat.downloadSuccess'));
        } catch (error) {
            console.error('Download failed:', error);
            showToast(t('chat.downloadFailed'), 'fa-exclamation-circle');
        }
    };

    // Copy any text with the chat's feedback (other views use this too).
    const copyMessage = (text, event) => {
        const button = event.currentTarget;

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text)
                .then(() => {
                    showToast(t('messages.copiedSuccessfully'));
                    animateCopyButton(button);
                })
                .catch(err => {
                    console.error('Copy failed:', err);
                    showToast(t('messages.copyFailed') + ': ' + err.message, 'fa-exclamation-circle');
                    fallbackCopyTextToClipboard(text, button);
                });
        } else {
            fallbackCopyTextToClipboard(text, button);
        }
    };

    const animateCopyButton = (button) => {
        button.classList.add('copy-success');
        const originalContent = button.innerHTML;
        button.innerHTML = '<i class="fas fa-check"></i>';
        setTimeout(() => {
            button.classList.remove('copy-success');
            button.innerHTML = originalContent;
        }, 1500);
    };

    const fallbackCopyTextToClipboard = (text, button = null) => {
        try {
            const textArea = document.createElement("textarea");
            textArea.value = text;
            textArea.style.position = "fixed";
            textArea.style.left = "-999999px";
            textArea.style.top = "-999999px";
            document.body.appendChild(textArea);
            textArea.focus();
            textArea.select();
            const successful = document.execCommand('copy');
            document.body.removeChild(textArea);

            if (successful) {
                showToast(t('messages.copiedSuccessfully'));
                if (button) animateCopyButton(button);
            } else {
                showToast(t('messages.copyNotSupported'), 'fa-exclamation-circle');
            }
        } catch (err) {
            console.error('Fallback copy failed:', err);
            showToast(t('messages.copyFailed') + ': ' + err.message, 'fa-exclamation-circle');
        }
    };

    // The chat mark on a recording's row in the list: 'answering' while
    // Ambrose answers in that recording's chat with another one open,
    // 'chat' when the recording has a chat, else null. Saved chats use the
    // recording's server list; tab-only chats keep chat-threads.js marks.
    const savedChatMark = (id) => {
        if (!orchestrator || !orchestrator.chatHistoryEnabled.value) return null;
        if (!/^\d+$/.test(String(id))) return null;
        const storeState = state.chatStore && state.chatStore.state;
        const scopeState = storeState && storeState.listByScope
            ? storeState.listByScope.get(recordingScope(id)) : null;
        const items = scopeState && Array.isArray(scopeState.items) ? scopeState.items : [];
        const answering = items.some((chat) => orchestrator.isChatAnswering(chat));
        const recordings = state.recordings && state.recordings.value;
        const recording = Array.isArray(recordings)
            ? recordings.find((item) => item && String(item.id) === String(id)) : null;
        return savedChatRowMark({
            listState: scopeState,
            hasSavedChats: !!(recording && recording.has_saved_chats),
            answering,
        });
    };
    const chatRowMark = (id) => {
        if (orchestrator && orchestrator.chatHistoryEnabled.value && /^\d+$/.test(String(id))) {
            return savedChatMark(id);
        }
        if (!threads) return null;
        if (threads.isAnsweringElsewhere(id)) return 'answering';
        return threads.hasChat(id) ? 'chat' : null;
    };

    const result = {
        assistant: assistantFacade,
        chatRowMark,
        isChatScrolledToBottom,
        scrollChatToBottom,
        handleChatBubbleClick,
        chatMessageText,
        toggleChatMaximize,
        sendChatMessage,
        handleChatKeydown,
        clearChat,
        downloadChat,
        downloadChatResponse,
        copyMessage,
        animateCopyButton,
        fallbackCopyTextToClipboard,
    };

    if (orchestrator) {
        Object.assign(result, orchestrator);
    } else {
        Object.assign(result, {
            persistentMode: { value: false },
            chatHistoryEnabled: { value: false },
            onRecordingChanged: () => {},
            onChatContextChanged: () => {},
            onRecordingsDeleted: () => {},
            onSignOut: () => {},
            dispose: () => {},
            hasUnsavedChatDraft: () => false,
            discardChatDraft: () => {},
            setPersistHandler: () => {},
            setDisabledHandler: () => {},
            setRerender: () => {},
            setThreadShown: () => {},
        });
    }
    return result;
}
