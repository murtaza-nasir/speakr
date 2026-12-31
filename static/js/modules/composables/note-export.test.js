/**
 * Controller and dialog state for saving an Ambrose recording chat as a note.
 * The Markdown itself is covered by modules/assistant/note-export.test.js.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { canExportAnswer, canExportChat, useNoteExport } from './note-export.js';

const FIXED_NOW = new Date('2025-06-15T12:00:00Z');

const STRINGS = {
    'chatExport.heading': ({ name, when }) => `${name} chat - ${when}`,
    'chat.sources': () => 'Sources',
    'common.untitled': () => 'Untitled',
    'chatExport.quoteVerified': () => 'verified',
    'chat.quoteNotFound': () => 'Quote not found in the transcript',
    'chatExport.savedToast': ({ title }) => `Saved to notes in ${title}`,
    'chatExport.excluded': ({ count }) => `${count} answer left out`,
    'chatExport.excludedPlural': ({ count }) => `${count} answers left out`,
    'chatExport.tooLong': ({ count, limit }) =>
        `The resulting note has ${count} characters, over the ${limit} character limit. Switch to Replace or shorten the note.`,
    'chatExport.invalidSave': ({ error }) => `The note could not be saved: ${error}`,
};

const t = (key, params = {}) => {
    const value = STRINGS[key];
    if (typeof value === 'function') return value(params || {});
    return key;
};
const tc = (key, count, params = {}) => t(count === 1 ? key : `${key}Plural`, { ...(params || {}), count });

const messagesFixture = () => ([
    { role: 'user', content: 'What was decided?' },
    { role: 'assistant', content: 'The **budget** was approved.', thinking: '' },
]);

const successReply = (notes = 'Saved note', version = 'v2') => ({
    ok: true,
    status: 200,
    data: {
        success: true,
        recording: {
            id: 42,
            notes,
            notes_html: `<p>${notes}</p>`,
            text_versions: { notes: version },
        },
    },
});

function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
}

function harness(overrides = {}) {
    const control = {
        editorOpen: overrides.editorOpen !== undefined ? overrides.editorOpen : false,
        editorCheck: overrides.isNotesEditorOpen || null,
        saveOutcome: overrides.saveOutcome || 'saved',
        canOpenTarget: overrides.canOpenTarget !== undefined ? overrides.canOpenTarget : true,
        pageConfig: overrides.pageConfig !== undefined ? overrides.pageConfig : { versionHistory: true },
        locale: overrides.locale !== undefined ? overrides.locale : 'en-US',
        assistantName: overrides.assistantName !== undefined ? overrides.assistantName : 'Ambrose',
        now: overrides.now !== undefined ? overrides.now : FIXED_NOW,
    };
    const calls = {
        fetchDetail: [], saveNote: [], confirm: [], toast: [],
        updateRecording: [], openTarget: [], onTargetUnavailable: [],
        focusEditor: [], saveNotes: [],
    };
    const selectedRecording = {
        value: overrides.recording === undefined
            ? { id: 42, title: 'Weekly sync', incognito: false }
            : overrides.recording,
    };
    const chatMessages = { value: overrides.messages || messagesFixture() };
    const opener = overrides.opener || { focus: vi.fn(), isConnected: true };

    const defaultDetail = overrides.detail === undefined
        ? {
            id: 42,
            title: 'Weekly sync',
            notes: 'Existing note.',
            is_owner: true,
            text_versions: { notes: 'v1' },
        }
        : overrides.detail;

    const fetchDetail = vi.fn(async (id) => {
        calls.fetchDetail.push(id);
        if (typeof overrides.fetchDetail === 'function') {
            return overrides.fetchDetail(id, calls.fetchDetail.length);
        }
        return { ok: true, status: 200, data: defaultDetail };
    });

    const saveNote = vi.fn(async (payload) => {
        calls.saveNote.push(payload);
        if (typeof overrides.saveNote === 'function') {
            return overrides.saveNote(payload, calls.saveNote.length);
        }
        return successReply();
    });

    const confirmDialog = vi.fn(async (options) => {
        calls.confirm.push(options);
        if (typeof overrides.confirmDialog === 'function') return overrides.confirmDialog(options);
        return overrides.confirmResult === undefined ? true : overrides.confirmResult;
    });

    const showToast = vi.fn((...args) => { calls.toast.push(args); });

    const isNotesEditorOpen = vi.fn((id) => {
        if (typeof control.editorCheck === 'function') return !!control.editorCheck(id, control);
        return !!control.editorOpen;
    });

    const saveNotesAndContinue = vi.fn(async () => {
        calls.saveNotes.push(true);
        if (typeof overrides.saveNotesAndContinue === 'function') {
            return overrides.saveNotesAndContinue(control);
        }
        if (control.saveOutcome === 'saved' || control.saveOutcome === 'load') {
            control.editorOpen = false;
        }
        return control.saveOutcome;
    });

    const updateRecording = vi.fn((id, reply) => { calls.updateRecording.push({ id, reply }); });
    const openTarget = vi.fn((id) => { calls.openTarget.push(id); return Promise.resolve(); });
    const onTargetUnavailable = vi.fn((id) => { calls.onTargetUnavailable.push(id); });
    const focusEditor = vi.fn(() => { calls.focusEditor.push(true); });
    const canOpenTarget = vi.fn((id) => {
        calls.canOpenTarget = calls.canOpenTarget || [];
        calls.canOpenTarget.push(id);
        if (typeof control.canOpenTarget === 'function') return control.canOpenTarget(id);
        return control.canOpenTarget;
    });
    const getPageConfig = vi.fn(() => control.pageConfig);
    const now = vi.fn(() => control.now);

    const deps = {
        t, tc, showToast, confirmDialog,
        fetchDetail, saveNote,
        now,
        getLocale: () => control.locale,
        assistantName: () => control.assistantName,
        formatNumber: (value) => String(value),
        renderMarkdown: (text) => `<html>${text}</html>`,
        getPageConfig,
        updateRecording,
        canOpenTarget,
        openTarget,
        onTargetUnavailable,
        isNotesEditorOpen,
        saveNotesAndContinue,
        focusEditor,
        getActiveElement: () => opener,
        nextTick: (fn) => { if (typeof fn === 'function') fn(); return Promise.resolve(); },
        ...overrides.deps,
    };

    const ctrl = useNoteExport({ selectedRecording, chatMessages }, {}, deps);
    return {
        ctrl, control, calls, selectedRecording, chatMessages, opener,
        fetchDetail, saveNote, confirmDialog, showToast, getPageConfig,
        isNotesEditorOpen, saveNotesAndContinue, updateRecording, openTarget,
        onTargetUnavailable, focusEditor, canOpenTarget,
    };
}

describe('canExportChat and canExportAnswer', () => {
    it('accepts a finished assistant answer with text, including one with a sources tail', () => {
        const messages = [
            { role: 'user', content: 'Question' },
            { role: 'assistant', content: 'Answer with **markdown**.' },
            { role: 'assistant', content: 'Answer with sources.\n\n**Sources**\n- [1] quote' },
        ];
        expect(canExportChat(messages)).toBe(true);
        expect(canExportAnswer(messages, 1)).toBe(true);
        expect(canExportAnswer(messages, 2)).toBe(true);
    });

    it('rejects failed, streaming, empty, user, and malformed entries', () => {
        const messages = [
            { role: 'user', content: 'Question' },
            { role: 'assistant', content: 'Still writing', streaming: true },
            { role: 'assistant', content: 'Failed text', failed: true },
            { role: 'assistant', content: '   \n\t' },
            { role: 'assistant', content: '' },
            null,
        ];
        expect(canExportChat(messages)).toBe(false);
        expect(canExportAnswer(messages, 0)).toBe(false);
        expect(canExportAnswer(messages, 1)).toBe(false);
        expect(canExportAnswer(messages, 2)).toBe(false);
        expect(canExportAnswer(messages, 3)).toBe(false);
        expect(canExportAnswer(messages, -1)).toBe(false);
        expect(canExportAnswer(messages, 99)).toBe(false);
        expect(canExportAnswer(messages, '1')).toBe(false);
        expect(canExportAnswer(messages, 1.5)).toBe(false);
        expect(canExportChat(null)).toBe(false);
        expect(canExportAnswer(null, 0)).toBe(false);
    });
});

describe('open guards and the Notes editor gate', () => {
    beforeEach(() => {
        vi.unstubAllGlobals();
    });
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('rejects incognito recordings, missing ids, chats without exportable answers, and answer indices', async () => {
        for (const recording of [
            { id: 42, title: 'Incognito', incognito: true },
            { id: 'incognito', title: 'Incognito' },
            { id: null, title: 'No id' },
            null,
        ]) {
            const h = harness({ recording });
            expect(await h.ctrl.openChatAsNote()).toBe(false);
            expect(h.ctrl.open).toBe(false);
            expect(h.fetchDetail).not.toHaveBeenCalled();
        }

        const noAnswers = harness({ messages: [{ role: 'user', content: 'Question' }] });
        expect(await noAnswers.ctrl.openChatAsNote()).toBe(false);
        expect(noAnswers.ctrl.open).toBe(false);
        expect(noAnswers.fetchDetail).not.toHaveBeenCalled();

        const messages = messagesFixture();
        for (const index of [0, -1, 2, 1.5, '1', undefined, null]) {
            const h = harness({ messages });
            expect(await h.ctrl.openAnswerAsNote(index)).toBe(false);
            expect(h.ctrl.open).toBe(false);
            expect(h.fetchDetail).not.toHaveBeenCalled();
        }

        const h = harness({ messages });
        expect(await h.ctrl.openAnswerAsNote(1)).toBe(true);
        expect(h.ctrl.open).toBe(true);
        expect(await h.ctrl.openChatAsNote()).toBe(false);
        expect(h.fetchDetail).toHaveBeenCalledTimes(1);
    });

    it('loads the earlier messages of a saved chat first, for the whole chat only', async () => {
        const messages = messagesFixture();
        const loadWholeChat = vi.fn(async () => {
            messages.unshift({ role: 'user', content: 'Earlier question' }, { role: 'assistant', content: 'Earlier answer' });
            return true;
        });
        const h = harness({ messages, deps: { loadWholeChat } });
        expect(await h.ctrl.openChatAsNote()).toBe(true);
        await h.ctrl.save();
        expect(JSON.stringify(h.calls.saveNote[0])).toContain('Earlier answer');

        const answer = harness({ deps: { loadWholeChat } });
        expect(await answer.ctrl.openAnswerAsNote(1)).toBe(true);
        expect(loadWholeChat).toHaveBeenCalledTimes(1);

        const failed = harness({ deps: { loadWholeChat: async () => false } });
        expect(await failed.ctrl.openChatAsNote()).toBe(false);
        expect(failed.ctrl.open).toBe(false);
    });

    it('asks to save the open Notes editor and stops on Keep editing with focus in the editor', async () => {
        const h = harness({
            editorOpen: true,
            confirmDialog: async () => false,
        });
        expect(await h.ctrl.openChatAsNote()).toBe(false);
        expect(h.ctrl.open).toBe(false);
        expect(h.fetchDetail).not.toHaveBeenCalled();
        expect(h.confirmDialog).toHaveBeenCalledTimes(1);
        expect(h.confirmDialog.mock.calls[0][0]).toEqual({
            title: 'chatExport.editorOpenTitle',
            message: 'chatExport.editorOpenMessage',
            confirmLabel: 'chatExport.saveNotesAndContinue',
            cancelLabel: 'chatExport.keepEditing',
        });
        expect(h.saveNotesAndContinue).not.toHaveBeenCalled();
        expect(h.focusEditor).toHaveBeenCalledTimes(1);
    });

    it.each(['saved', 'load'])('continues after the editor gate outcome %s closes the editor', async (outcome) => {
        const h = harness({ editorOpen: true, saveOutcome: outcome });
        expect(await h.ctrl.openChatAsNote()).toBe(true);
        expect(h.saveNotesAndContinue).toHaveBeenCalledTimes(1);
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.loaded).toBe(true);
        expect(h.fetchDetail).toHaveBeenCalledWith(42);
        expect(h.focusEditor).not.toHaveBeenCalled();
    });

    it.each([
        ['keep', true],
        ['failed', true],
        ['saved', true],
    ])('aborts when the gate returns %s and the editor is still open (%s)', async (outcome, editorStaysOpen) => {
        const h = harness({
            editorOpen: true,
            saveOutcome: outcome,
            saveNotesAndContinue: (control) => {
                control.editorOpen = editorStaysOpen;
                return outcome;
            },
        });
        expect(await h.ctrl.openChatAsNote()).toBe(false);
        expect(h.ctrl.open).toBe(false);
        expect(h.fetchDetail).not.toHaveBeenCalled();
        expect(h.focusEditor).toHaveBeenCalledTimes(1);
    });

    it('does not gate on a Notes editor open for a different recording', async () => {
        const h = harness({
            isNotesEditorOpen: (id) => String(id) === '99',
        });
        expect(await h.ctrl.openChatAsNote()).toBe(true);
        expect(h.confirmDialog).not.toHaveBeenCalled();
        expect(h.ctrl.loaded).toBe(true);
    });

    it('aborts with focus in the editor if it opens while the latest detail is loading', async () => {
        const pending = deferred();
        const h = harness({
            editorOpen: false,
            fetchDetail: () => pending.promise,
        });
        const opening = h.ctrl.openChatAsNote();
        await Promise.resolve();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.loading).toBe(true);
        expect(h.fetchDetail).toHaveBeenCalledWith(42);
        h.control.editorOpen = true;
        pending.resolve({ ok: true, status: 200, data: { notes: 'Latest', text_versions: { notes: 'v1' } } });
        await opening;
        expect(h.ctrl.open).toBe(false);
        expect(h.ctrl.loading).toBe(false);
        expect(h.focusEditor).toHaveBeenCalledTimes(1);
    });
});

describe('latest detail loading and failures', () => {
    beforeEach(() => {
        vi.unstubAllGlobals();
    });
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('shows loading, then applies latest title, notes, owner flag, and base version', async () => {
        const pending = deferred();
        const h = harness({
            fetchDetail: () => pending.promise,
        });
        const opening = h.ctrl.openChatAsNote();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.loading).toBe(true);
        expect(h.ctrl.loaded).toBe(false);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.disabledReason).toBe('chatExport.loadingNotes');
        expect(h.ctrl.targetTitle).toBe('Weekly sync');
        expect(h.fetchDetail).toHaveBeenCalledWith(42);

        pending.resolve({
            ok: true,
            status: 200,
            data: {
                title: 'Latest title',
                notes: 'Latest existing notes.',
                is_owner: false,
                text_versions: { notes: 'v7' },
            },
        });
        await opening;
        expect(h.ctrl.loading).toBe(false);
        expect(h.ctrl.loaded).toBe(true);
        expect(h.ctrl.targetTitle).toBe('Latest title');
        expect(h.ctrl.isOwner).toBe(false);
        expect(h.ctrl.currentNotes).toBe('Latest existing notes.');
        expect(h.ctrl.baseVersion).toBe('v7');
        expect(h.ctrl.canSave).toBe(true);
        expect(h.ctrl.result).toContain('Latest existing notes.');
        expect(h.ctrl.result).toContain('The **budget** was approved.');
        expect(h.ctrl.notesEmpty).toBe(false);
    });

    it('uses Untitled when the latest detail has no title', async () => {
        const h = harness({ detail: { title: '   ', notes: '', is_owner: true, text_versions: { notes: 'v1' } } });
        await h.ctrl.openChatAsNote();
        expect(h.ctrl.targetTitle).toBe('Untitled');
    });

    it('turns a 404 into the unavailable state, notifies the page, and allows Close only', async () => {
        const h = harness({
            fetchDetail: async () => ({ ok: false, status: 404, data: { error: 'not found' } }),
        });
        await h.ctrl.openChatAsNote();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.loading).toBe(false);
        expect(h.ctrl.loaded).toBe(false);
        expect(h.ctrl.unavailable).toBe(true);
        expect(h.ctrl.loadFailed).toBe(false);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.disabledReason).toBe('chatExport.recordingUnavailable');
        expect(h.ctrl.result).toBe('');
        expect(h.onTargetUnavailable).toHaveBeenCalledWith(42);
        h.ctrl.close();
        expect(h.ctrl.open).toBe(false);
    });

    it('shows a load error with no stale preview and retries the detail fetch', async () => {
        let attempt = 0;
        const h = harness({
            fetchDetail: async () => {
                attempt += 1;
                if (attempt === 1) throw new Error('offline');
                return {
                    ok: true,
                    status: 200,
                    data: {
                        title: 'Weekly sync',
                        notes: 'Existing.',
                        is_owner: true,
                        text_versions: { notes: 'v2' },
                    },
                };
            },
        });
        await h.ctrl.openChatAsNote();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.loading).toBe(false);
        expect(h.ctrl.loadFailed).toBe(true);
        expect(h.ctrl.loaded).toBe(false);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.disabledReason).toBe('chatExport.loadFailed');
        expect(h.ctrl.result).toBe('');

        await h.ctrl.retryLoad();
        expect(h.fetchDetail).toHaveBeenCalledTimes(2);
        expect(h.ctrl.loadFailed).toBe(false);
        expect(h.ctrl.loaded).toBe(true);
        expect(h.ctrl.canSave).toBe(true);
        expect(h.ctrl.result).toContain('The **budget** was approved.');
    });

    it.each([
        ['a missing is_owner', { title: 'Weekly sync', notes: 'Existing.', text_versions: { notes: 'v1' } }],
        ['a non-boolean is_owner', { title: 'Weekly sync', notes: 'Existing.', is_owner: 'true', text_versions: { notes: 'v1' } }],
    ])('treats detail with %s as a load failure', async (_name, detail) => {
        const h = harness({
            fetchDetail: async () => ({ ok: true, status: 200, data: detail }),
        });
        await h.ctrl.openChatAsNote();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.loading).toBe(false);
        expect(h.ctrl.loaded).toBe(false);
        expect(h.ctrl.loadFailed).toBe(true);
        expect(h.ctrl.isOwner).toBe(null);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.disabledReason).toBe('chatExport.loadFailed');
        expect(h.ctrl.result).toBe('');
    });
});

describe('frozen snapshot, preview, controls, and warnings', () => {
    beforeEach(() => {
        vi.unstubAllGlobals();
    });
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('freezes the chat, timestamp, locale, and assistant name when opened', async () => {
        const messages = messagesFixture();
        let clock = new Date('2025-06-15T12:00:00Z');
        let assistant = 'Ambrose';
        const h = harness({
            messages,
            now: clock,
            assistantName: () => assistant,
        });
        // Replace the fixed clock with a mutable one for this test.
        const mutableNow = () => clock;
        h.ctrl = useNoteExport({ selectedRecording: h.selectedRecording, chatMessages: h.chatMessages }, {}, {
            t, tc,
            showToast: h.showToast, confirmDialog: h.confirmDialog,
            fetchDetail: h.fetchDetail, saveNote: h.saveNote,
            now: mutableNow,
            getLocale: () => 'en-US',
            assistantName: () => assistant,
            formatNumber: (value) => String(value),
            getPageConfig: h.getPageConfig,
            updateRecording: h.updateRecording,
            canOpenTarget: h.canOpenTarget,
            openTarget: h.openTarget,
            onTargetUnavailable: h.onTargetUnavailable,
            isNotesEditorOpen: h.isNotesEditorOpen,
            saveNotesAndContinue: h.saveNotesAndContinue,
            focusEditor: h.focusEditor,
            getActiveElement: () => h.opener,
            nextTick: (fn) => { if (typeof fn === 'function') fn(); return Promise.resolve(); },
        });

        await h.ctrl.openChatAsNote();
        const captured = h.ctrl.result;
        expect(captured).toContain('The **budget** was approved.');
        expect(captured).toContain('2025');
        expect(captured).toContain('Ambrose');

        messages[1].content = 'Rewritten later.';
        messages.push({ role: 'assistant', content: 'A later answer.' });
        clock = new Date('2026-06-15T12:00:00Z');
        assistant = 'Other assistant';
        h.ctrl.setMode('prepend');

        expect(h.ctrl.result).toContain('The **budget** was approved.');
        expect(h.ctrl.result).toContain('2025');
        expect(h.ctrl.result).not.toContain('2026');
        expect(h.ctrl.result).not.toContain('Rewritten later.');
        expect(h.ctrl.result).not.toContain('A later answer.');
        expect(h.ctrl.result).toContain('Ambrose');
        expect(h.ctrl.result).not.toContain('Other assistant');
    });

    it('builds the whole-chat preview of the added text and recomputes the result on mode changes', async () => {
        const messages = [
            { role: 'user', content: 'First question' },
            { role: 'assistant', content: 'First answer.' },
            { role: 'user', content: 'Second question' },
            { role: 'assistant', content: 'Second answer.' },
        ];
        const h = harness({
            messages,
            detail: {
                title: 'Weekly sync',
                notes: 'Existing note.',
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
        });
        await h.ctrl.openChatAsNote();

        const block = h.ctrl.previewBlock;
        expect(h.ctrl.previewHtml).toBe(`<html>${block}</html>`);
        expect(h.ctrl.previewHtml).not.toContain('Existing note.');
        expect(h.ctrl.scope).toBe('whole');
        expect(h.ctrl.mode).toBe('append');
        expect(h.ctrl.hasAnswerOption).toBe(false);
        expect(h.ctrl.scope).toBe('whole');
        expect(h.ctrl.result).toBe(`Existing note.\n\n${block}`);
        expect(h.ctrl.characterCount).toBe([...h.ctrl.result].length);
        expect(h.ctrl.notesEmpty).toBe(false);
        expect(h.ctrl.canSave).toBe(true);

        h.ctrl.setMode('prepend');
        expect(h.ctrl.mode).toBe('prepend');
        expect(h.ctrl.result).toBe(`${block}\n\nExisting note.`);
        expect(h.ctrl.announcement).toBe('chatExport.previewUpdated');

        h.ctrl.setMode('replace');
        expect(h.ctrl.result).toBe(block);

        h.ctrl.setScope('selected');
        expect(h.ctrl.scope).toBe('whole');
    });

    it.each(['append', 'prepend', 'replace'])('writes only the export block when notes are whitespace in %s mode', async (mode) => {
        const h = harness({
            detail: {
                title: 'Weekly sync',
                notes: '  \n\t ',
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
        });
        await h.ctrl.openChatAsNote();
        expect(h.ctrl.notesEmpty).toBe(true);
        h.ctrl.setMode(mode);
        expect(h.ctrl.result).toBe(h.ctrl.previewBlock);
        expect(h.ctrl.canSave).toBe(true);
    });

    it('opens an answer action with the selected answer and keeps mode when switching to the whole chat', async () => {
        const messages = [
            { role: 'user', content: 'First question' },
            { role: 'assistant', content: 'First answer.' },
            { role: 'user', content: 'Second question' },
            { role: 'assistant', content: 'Second answer.' },
        ];
        const h = harness({ messages, detail: { title: 'Weekly sync', notes: '', is_owner: true, text_versions: { notes: 'v1' } } });
        await h.ctrl.openAnswerAsNote(3);
        expect(h.ctrl.scope).toBe('selected');
        expect(h.ctrl.hasAnswerOption).toBe(true);
        expect(h.ctrl.selectedIndex).toBe(3);
        expect(h.ctrl.scope).toBe('selected');
        expect(h.ctrl.previewBlock).toContain('Second');

        h.ctrl.setMode('prepend');
        const selectedBlock = h.ctrl.previewBlock;
        h.ctrl.setScope('whole');
        expect(h.ctrl.scope).toBe('whole');
        expect(h.ctrl.mode).toBe('prepend');
        expect(h.ctrl.previewBlock).not.toBe(selectedBlock);
        expect(h.ctrl.previewBlock).toContain('First answer.');
        expect(h.ctrl.previewBlock).toContain('Second answer.');
        h.ctrl.setScope('selected');
        expect(h.ctrl.previewBlock).toBe(selectedBlock);
    });

    it('counts the unfinished, failed and empty answers that are left out', async () => {
        const messages = [
            { role: 'user', content: 'Question one' },
            { role: 'assistant', content: 'Usable answer.', thinking: 'private reasoning' },
            { role: 'user', content: 'Question two' },
            { role: 'assistant', content: '', failed: true },
            { role: 'user', content: 'Question three' },
            { role: 'assistant', content: 'Still streaming...', streaming: true },
            { role: 'user', content: 'Question four' },
            { role: 'assistant', content: '' },
            { role: 'user', content: 'Question without an answer' },
        ];
        const h = harness({ messages });
        await h.ctrl.openChatAsNote();

        expect(h.ctrl.excludedText).toBe('3 answers left out');
        expect(h.ctrl.includedCount).toBe(1);
        expect(h.ctrl.result).toContain('Usable answer.');
        expect(h.ctrl.result).not.toContain('private reasoning');
        expect(h.ctrl.result).not.toContain('Still streaming...');
    });

    it('offers the choice of the whole chat only when there is another answer', async () => {
        const one = harness();
        await one.ctrl.openAnswerAsNote(1);
        expect(one.ctrl.scope).toBe('selected');
        expect(one.ctrl.hasAnswerOption).toBe(false);
        expect(one.ctrl.result).toContain('The **budget** was approved.');
    });

    it.each([[true, true], [false, false], [undefined, false]])('warns about a public link with the notes: %s', async (flag, expected) => {
        const h = harness({ detail: { title: 'T', notes: '', is_owner: true, notes_on_public_link: flag, text_versions: { notes: 'v1' } } });
        await h.ctrl.openChatAsNote();
        expect(h.ctrl.notesArePublic).toBe(expected);
    });

    it('counts the whole result in code points, blocks over-limit saves, and never truncates', async () => {
        const blockHarness = harness({
            detail: { title: 'Weekly sync', notes: '', is_owner: true, text_versions: { notes: 'v1' } },
        });
        await blockHarness.ctrl.openChatAsNote();
        const blockLength = [...blockHarness.ctrl.previewBlock].length;

        const exact = harness({
            detail: {
                title: 'Weekly sync',
                notes: 'a'.repeat(200000 - blockLength - 2),
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
        });
        await exact.ctrl.openChatAsNote();
        expect(exact.ctrl.maxChars).toBe(200000);
        expect(exact.ctrl.characterCount).toBe(200000);
        expect(exact.ctrl.overLimit).toBe(false);
        expect(exact.ctrl.canSave).toBe(true);

        const tooLong = harness({
            detail: {
                title: 'Weekly sync',
                notes: 'a'.repeat(200001 - blockLength - 2),
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
        });
        await tooLong.ctrl.openChatAsNote();
        expect(tooLong.ctrl.characterCount).toBe(200001);
        expect(tooLong.ctrl.overLimit).toBe(true);
        expect(tooLong.ctrl.canSave).toBe(false);
        expect(tooLong.ctrl.disabledReason).toBe(t('chatExport.tooLong', {
            count: '200001',
            limit: '200000',
        }));
        expect([...tooLong.ctrl.result].length).toBe(200001);
        expect(tooLong.ctrl.result).toContain('The **budget** was approved.');

        const astral = harness({
            detail: {
                title: 'Weekly sync',
                notes: '😀'.repeat(5),
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
        });
        await astral.ctrl.openChatAsNote();
        expect(astral.ctrl.characterCount).toBe([...astral.ctrl.result].length);
        expect(astral.ctrl.characterCount).toBeLessThan(astral.ctrl.result.length);
    });
});

describe('saving and replace confirmation', () => {
    beforeEach(() => {
        vi.unstubAllGlobals();
    });
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('saves only notes and the notes base version, updates the target, closes, and toasts with Open Notes', async () => {
        const h = harness();
        await h.ctrl.openChatAsNote();
        const expectedResult = h.ctrl.result;
        await h.ctrl.save();

        expect(h.saveNote).toHaveBeenCalledTimes(1);
        expect(h.calls.saveNote[0]).toEqual({
            id: 42,
            notes: expectedResult,
            base_versions: { notes: 'v1' },
        });
        expect(h.calls.updateRecording).toHaveLength(1);
        expect(h.calls.updateRecording[0].id).toBe(42);
        expect(h.calls.updateRecording[0].reply).toEqual({
            id: 42,
            notes: 'Saved note',
            notes_html: '<p>Saved note</p>',
            text_versions: { notes: 'v2' },
        });
        expect(h.ctrl.open).toBe(false);
        expect(h.calls.toast).toHaveLength(1);
        const [message, icon, duration, type, action] = h.calls.toast[0];
        expect(message).toEqual({
            text: 'Saved to notes in Weekly sync',
            actionLabel: 'chatExport.openNotes',
        });
        expect(icon).toBe('fa-check-circle');
        expect(duration).toBe(6000);
        expect(type).toBe('success');
        expect(typeof action).toBe('function');
        action();
        expect(h.openTarget).toHaveBeenCalledWith(42);
        expect(h.opener.focus).toHaveBeenCalled();
    });

    it('names the latest title in the toast and omits the action when the target cannot open', async () => {
        const h = harness({
            detail: {
                title: 'Latest title',
                notes: '',
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
            canOpenTarget: false,
        });
        await h.ctrl.openChatAsNote();
        await h.ctrl.save();
        expect(h.calls.toast).toHaveLength(1);
        const args = h.calls.toast[0];
        expect(args).toHaveLength(4);
        expect(args[0]).toBe('Saved to notes in Latest title');
        expect(h.openTarget).not.toHaveBeenCalled();
    });

    it('does not update recording state when the Notes editor is open at save completion', async () => {
        const h = harness({
            saveNote: async () => {
                h.control.editorOpen = true;
                return successReply();
            },
        });
        await h.ctrl.openChatAsNote();
        await h.ctrl.save();
        expect(h.updateRecording).not.toHaveBeenCalled();
        expect(h.ctrl.open).toBe(false);
        expect(h.calls.toast).toHaveLength(1);
    });

    it('asks before replacing non-whitespace notes only in Replace mode and stops on Cancel', async () => {
        const h = harness({
            detail: {
                title: 'Weekly sync',
                notes: 'Keep these notes.',
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
            pageConfig: { versionHistory: true },
            confirmDialog: async () => false,
        });
        await h.ctrl.openChatAsNote();
        await h.ctrl.save();
        expect(h.confirmDialog).not.toHaveBeenCalled();
        expect(h.saveNote).toHaveBeenCalledTimes(1);

        const replace = harness({
            detail: {
                title: 'Weekly sync',
                notes: 'Keep these notes.',
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
            pageConfig: { versionHistory: true },
            confirmDialog: async () => false,
        });
        await replace.ctrl.openChatAsNote();
        const resultBefore = replace.ctrl.result;
        replace.ctrl.setMode('replace');
        await replace.ctrl.save();
        expect(replace.confirmDialog).toHaveBeenCalledTimes(1);
        expect(replace.confirmDialog.mock.calls[0][0]).toEqual({
            title: 'chatExport.replaceConfirmTitle',
            message: 'chatExport.replaceConfirmMessage chatExport.replaceHistoryHint',
            warning: '',
            confirmLabel: 'chatExport.replace',
            cancelLabel: 'common.cancel',
            danger: true,
            focusCancel: true,
        });
        expect(replace.saveNote).not.toHaveBeenCalled();
        expect(replace.ctrl.open).toBe(true);
        expect(replace.ctrl.canSave).toBe(true);
        expect(replace.ctrl.result).toBe(replace.ctrl.previewBlock);
        expect(replace.ctrl.result).not.toBe(resultBefore);
    });

    it.each([
        ['recipient takes precedence over history', false, { versionHistory: true }, 'chatExport.replaceNoHistoryHint'],
        ['owner with history on', true, { versionHistory: true }, 'chatExport.replaceHistoryHint'],
        ['owner with history off', true, { versionHistory: false }, 'chatExport.replaceNoHistoryHint'],
        ['owner with history missing', true, {}, 'chatExport.replaceNoHistoryHint'],
        ['owner with non-boolean history', true, { versionHistory: 'yes' }, 'chatExport.replaceNoHistoryHint'],
    ])('uses the accurate Replace warning: %s', async (_name, isOwner, pageConfig, expectedHint) => {
        const detail = {
            title: 'Weekly sync',
            notes: 'Keep these notes.',
            is_owner: isOwner,
            text_versions: { notes: 'v1' },
        };
        const h = harness({ detail, pageConfig });
        await h.ctrl.openChatAsNote();
        h.ctrl.setMode('replace');
        await h.ctrl.save();
        expect(h.confirmDialog).toHaveBeenCalledTimes(1);
        // Only the loss without a way back is shown as a warning
        const { message, warning } = h.confirmDialog.mock.calls[0][0];
        const restorable = expectedHint === 'chatExport.replaceHistoryHint';
        expect(message).toBe(restorable ? `chatExport.replaceConfirmMessage ${expectedHint}` : 'chatExport.replaceConfirmMessage');
        expect(warning).toBe(restorable ? '' : expectedHint);
        expect(h.saveNote).toHaveBeenCalledTimes(1);
    });

    it('does not confirm Replace when notes are empty', async () => {
        const h = harness({
            detail: {
                title: 'Weekly sync',
                notes: ' \t\n',
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
        });
        await h.ctrl.openChatAsNote();
        h.ctrl.setMode('replace');
        await h.ctrl.save();
        expect(h.confirmDialog).not.toHaveBeenCalled();
        expect(h.saveNote).toHaveBeenCalledTimes(1);
    });

    it('ignores a repeated Save while the Replace confirmation is pending', async () => {
        const pendingConfirm = deferred();
        const h = harness({
            detail: {
                title: 'Weekly sync',
                notes: 'Keep these notes.',
                is_owner: true,
                text_versions: { notes: 'v1' },
            },
            confirmDialog: () => pendingConfirm.promise,
        });
        await h.ctrl.openChatAsNote();
        h.ctrl.setMode('replace');
        const first = h.ctrl.save();
        await Promise.resolve();
        expect(h.confirmDialog).toHaveBeenCalledTimes(1);
        const second = h.ctrl.save();
        pendingConfirm.resolve(true);
        await Promise.all([first, second]);
        expect(h.saveNote).toHaveBeenCalledTimes(1);
    });

    it('shows the server structured error for 400 and keeps the dialog and draft', async () => {
        const h = harness({
            saveNote: async () => ({ ok: false, status: 400, data: { error: 'Value too long' } }),
        });
        await h.ctrl.openChatAsNote();
        const draft = h.ctrl.result;
        await h.ctrl.save();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.saveErrorKind).toBe('invalid');
        expect(h.ctrl.saveErrorText).toBe('The note could not be saved: Value too long');
        expect(h.ctrl.result).toBe(draft);
        expect(h.ctrl.canSave).toBe(true);
        expect(h.calls.updateRecording).toHaveLength(0);
        expect(h.calls.toast).toHaveLength(0);
    });

    it('handles 409 by reloading latest notes, keeping mode and block, and requiring a second Save and Replace confirmation', async () => {
        const details = [
            { ok: true, status: 200, data: { title: 'Weekly sync', notes: 'Old notes.', is_owner: true, text_versions: { notes: 'v1' } } },
            { ok: true, status: 200, data: { title: 'Weekly sync', notes: 'New notes from another tab.', is_owner: true, text_versions: { notes: 'v2' } } },
        ];
        const replies = [
            { ok: false, status: 409, data: { code: 'text_changed', versions: { notes: 'v2' } } },
            successReply('Final notes', 'v3'),
        ];
        const h = harness({
            fetchDetail: async () => details.shift(),
            saveNote: async () => replies.shift(),
        });
        await h.ctrl.openChatAsNote();
        h.ctrl.setMode('replace');
        const block = h.ctrl.previewBlock;
        await h.ctrl.save();

        expect(h.confirmDialog).toHaveBeenCalledTimes(1);
        expect(h.saveNote).toHaveBeenCalledTimes(1);
        expect(h.calls.saveNote[0].base_versions).toEqual({ notes: 'v1' });
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.saving).toBe(false);
        expect(h.ctrl.reloading).toBe(false);
        expect(h.ctrl.conflictReloadFailed).toBe(false);
        expect(h.ctrl.conflictNotice).toBe('chatExport.notesChangedUpdated');
        expect(h.ctrl.currentNotes).toBe('New notes from another tab.');
        expect(h.ctrl.baseVersion).toBe('v2');
        expect(h.ctrl.mode).toBe('replace');
        expect(h.ctrl.previewBlock).toBe(block);
        expect(h.ctrl.result).toBe(block);
        expect(h.ctrl.canSave).toBe(true);
        expect(h.fetchDetail).toHaveBeenCalledTimes(2);
        expect(h.updateRecording).not.toHaveBeenCalled();

        const secondDraft = h.ctrl.result;
        await h.ctrl.save();
        expect(h.confirmDialog).toHaveBeenCalledTimes(2);
        expect(h.saveNote).toHaveBeenCalledTimes(2);
        expect(h.calls.saveNote[1]).toEqual({
            id: 42,
            notes: secondDraft,
            base_versions: { notes: 'v2' },
            replaces_notes: true,
        });
        expect(h.ctrl.open).toBe(false);
    });

    it('disables Save after a failed 409 reload and recovers only through Retry', async () => {
        let saveCount = 0;
        let detailCount = 0;
        const h = harness({
            fetchDetail: async () => {
                detailCount += 1;
                if (detailCount === 1) {
                    return { ok: true, status: 200, data: { title: 'Weekly sync', notes: 'Old notes.', is_owner: true, text_versions: { notes: 'v1' } } };
                }
                if (detailCount === 2) return { ok: false, status: 0, networkError: true, data: null };
                return { ok: true, status: 200, data: { title: 'Weekly sync', notes: 'Latest notes.', is_owner: true, text_versions: { notes: 'v2' } } };
            },
            saveNote: async () => {
                saveCount += 1;
                if (saveCount === 1) return { ok: false, status: 409, data: { code: 'text_changed', versions: { notes: 'v2' } } };
                return successReply();
            },
        });
        await h.ctrl.openChatAsNote();
        const draft = h.ctrl.result;
        await h.ctrl.save();

        expect(h.saveNote).toHaveBeenCalledTimes(1);
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.reloading).toBe(false);
        expect(h.ctrl.conflictReloadFailed).toBe(true);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.disabledReason).toBe('chatExport.notesChangedReloadFailed');
        expect(h.ctrl.conflictNotice).toBe('chatExport.notesChangedReloadFailed');
        expect(h.ctrl.currentNotes).toBe('Old notes.');
        expect(h.ctrl.baseVersion).toBe('v1');
        expect(h.ctrl.result).toBe(draft);

        await h.ctrl.save();
        expect(h.saveNote).toHaveBeenCalledTimes(1);

        await h.ctrl.retryReload();
        expect(h.fetchDetail).toHaveBeenCalledTimes(3);
        expect(h.ctrl.conflictReloadFailed).toBe(false);
        expect(h.ctrl.conflictNotice).toBe('chatExport.notesChangedUpdated');
        expect(h.ctrl.currentNotes).toBe('Latest notes.');
        expect(h.ctrl.baseVersion).toBe('v2');
        expect(h.ctrl.canSave).toBe(true);
        expect(h.saveNote).toHaveBeenCalledTimes(1);
    });

    it('fails a conflict reload whose detail is missing is_owner and keeps the old base', async () => {
        let detailCount = 0;
        const h = harness({
            fetchDetail: async () => {
                detailCount += 1;
                if (detailCount === 1) {
                    return { ok: true, status: 200, data: { title: 'Weekly sync', notes: 'Old notes.', is_owner: true, text_versions: { notes: 'v1' } } };
                }
                return { ok: true, status: 200, data: { title: 'Weekly sync', notes: 'New notes.', text_versions: { notes: 'v2' } } };
            },
            saveNote: async () => ({ ok: false, status: 409, data: { code: 'text_changed', versions: { notes: 'v2' } } }),
        });
        await h.ctrl.openChatAsNote();
        await h.ctrl.save();
        expect(h.ctrl.conflictReloadFailed).toBe(true);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.currentNotes).toBe('Old notes.');
        expect(h.ctrl.baseVersion).toBe('v1');
        expect(h.ctrl.isOwner).toBe(true);
    });

    it('turns a 404 during save into the unavailable state and notifies the page', async () => {
        const h = harness({
            saveNote: async () => ({ ok: false, status: 404, data: { error: 'not found' } }),
        });
        await h.ctrl.openChatAsNote();
        await h.ctrl.save();
        expect(h.saveNote).toHaveBeenCalledTimes(1);
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.unavailable).toBe(true);
        expect(h.ctrl.loaded).toBe(false);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.disabledReason).toBe('chatExport.recordingUnavailable');
        expect(h.onTargetUnavailable).toHaveBeenCalledWith(42);
        expect(h.updateRecording).not.toHaveBeenCalled();
        expect(h.calls.toast).toHaveLength(0);
        h.ctrl.close();
        expect(h.ctrl.open).toBe(false);
    });

    it('keeps the same base, block, and mode after an ambiguous network failure and retries safely', async () => {
        let saveCount = 0;
        const h = harness({
            saveNote: async (payload) => {
                saveCount += 1;
                if (saveCount === 1) throw new Error('network reset');
                return successReply();
            },
        });
        await h.ctrl.openChatAsNote();
        h.ctrl.setMode('prepend');
        const block = h.ctrl.previewBlock;
        const draft = h.ctrl.result;
        await h.ctrl.save();

        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.saveErrorKind).toBe('network');
        expect(h.ctrl.saveErrorText).toBe('chatExport.unconfirmedSave');
        expect(h.ctrl.mode).toBe('prepend');
        expect(h.ctrl.previewBlock).toBe(block);
        expect(h.ctrl.result).toBe(draft);
        expect(h.ctrl.canSave).toBe(true);
        expect(h.saveNote).toHaveBeenCalledTimes(1);
        expect(h.calls.saveNote[0]).toEqual({
            id: 42,
            notes: draft,
            base_versions: { notes: 'v1' },
        });

        await h.ctrl.save();
        expect(h.saveNote).toHaveBeenCalledTimes(2);
        expect(h.calls.saveNote[1]).toEqual(h.calls.saveNote[0]);
        expect(h.ctrl.open).toBe(false);
    });

    it('distinguishes an offline save failure', async () => {
        vi.stubGlobal('navigator', { onLine: false });
        const h = harness({
            saveNote: async () => { throw new Error('offline'); },
        });
        await h.ctrl.openChatAsNote();
        await h.ctrl.save();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.saveErrorKind).toBe('offline');
        expect(h.ctrl.saveErrorText).toBe('chatExport.offlineSave');
        expect(h.ctrl.canSave).toBe(true);
    });

    it.each([
        ['500 JSON', { ok: false, status: 500, data: { error: 'boom' } }],
        ['non-JSON success response', { ok: true, status: 200, json: async () => { throw new SyntaxError('bad json'); } }],
        ['missing body object', { ok: true, status: 200, data: null }],
        ['non-JSON 409', { ok: false, status: 409, json: async () => { throw new SyntaxError('bad json'); } }],
        ['409 with no code', { ok: false, status: 409, data: {} }],
        ['409 with another code', { ok: false, status: 409, data: { code: 'other_conflict' } }],
    ])('shows a generic save error for %s and keeps the draft', async (_name, response) => {
        const h = harness({
            saveNote: async () => response,
        });
        await h.ctrl.openChatAsNote();
        const draft = h.ctrl.result;
        await h.ctrl.save();
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.saveErrorKind).toBe('server');
        expect(h.ctrl.saveErrorText).toBe('chatExport.saveFailed');
        expect(h.ctrl.result).toBe(draft);
        expect(h.ctrl.canSave).toBe(true);
        expect(h.ctrl.reloading).toBe(false);
        expect(h.ctrl.conflictNotice).toBe('');
        expect(h.fetchDetail).toHaveBeenCalledTimes(1);
        expect(h.updateRecording).not.toHaveBeenCalled();
        expect(h.calls.toast).toHaveLength(0);
    });

    it('locks all controls while a 409 conflict reload is pending and unlocks after it', async () => {
        let reloadStartedResolve;
        const reloadStarted = new Promise((resolve) => { reloadStartedResolve = resolve; });
        const pendingDetail = deferred();
        let detailCount = 0;
        const h = harness({
            fetchDetail: () => {
                detailCount += 1;
                if (detailCount === 1) {
                    return Promise.resolve({
                        ok: true,
                        status: 200,
                        data: { title: 'Weekly sync', notes: 'Old notes.', is_owner: true, text_versions: { notes: 'v1' } },
                    });
                }
                reloadStartedResolve();
                return pendingDetail.promise;
            },
            saveNote: async () => ({ ok: false, status: 409, data: { code: 'text_changed', versions: { notes: 'v2' } } }),
        });
        await h.ctrl.openChatAsNote();
        const saving = h.ctrl.save();
        await reloadStarted;

        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.saving).toBe(false);
        expect(h.ctrl.reloading).toBe(true);
        expect(h.ctrl.controlsLocked).toBe(true);
        expect(h.ctrl.canSave).toBe(false);
        h.ctrl.close();
        expect(h.ctrl.open).toBe(true);
        const escape = { key: 'Escape', preventDefault: vi.fn(), stopPropagation: vi.fn() };
        h.ctrl.onKeydown(escape);
        expect(escape.preventDefault).toHaveBeenCalled();
        expect(h.ctrl.open).toBe(true);
        h.ctrl.setMode('replace');
        expect(h.ctrl.mode).toBe('append');
        await h.ctrl.save();
        expect(h.saveNote).toHaveBeenCalledTimes(1);

        pendingDetail.resolve({
            ok: true,
            status: 200,
            data: { title: 'Weekly sync', notes: 'New notes.', is_owner: true, text_versions: { notes: 'v2' } },
        });
        await saving;
        expect(h.ctrl.open).toBe(true);
        expect(h.ctrl.reloading).toBe(false);
        expect(h.ctrl.controlsLocked).toBe(false);
        expect(h.ctrl.canSave).toBe(true);
        expect(h.ctrl.currentNotes).toBe('New notes.');
        expect(h.ctrl.baseVersion).toBe('v2');
    });

    it('locks Save, Close, and Escape while a save is in flight', async () => {
        const pending = deferred();
        const h = harness({
            saveNote: () => pending.promise,
        });
        await h.ctrl.openChatAsNote();
        const saving = h.ctrl.save();
        expect(h.ctrl.saving).toBe(true);
        expect(h.ctrl.controlsLocked).toBe(true);
        expect(h.ctrl.canSave).toBe(false);
        expect(h.ctrl.close).toBeDefined();
        h.ctrl.close();
        expect(h.ctrl.open).toBe(true);
        const escape = { key: 'Escape', preventDefault: vi.fn(), stopPropagation: vi.fn() };
        h.ctrl.onKeydown(escape);
        expect(escape.preventDefault).toHaveBeenCalled();
        expect(h.ctrl.open).toBe(true);
        await h.ctrl.save();
        expect(h.saveNote).toHaveBeenCalledTimes(1);

        pending.resolve(successReply());
        await saving;
        expect(h.saveNote).toHaveBeenCalledTimes(1);
        expect(h.ctrl.saving).toBe(false);
        expect(h.ctrl.open).toBe(false);
    });
});

describe('focus and dialog controls', () => {
    beforeEach(() => {
        vi.unstubAllGlobals();
    });
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it('closes on Escape when idle and restores focus to the opener', async () => {
        const h = harness();
        await h.ctrl.openChatAsNote();
        const event = { key: 'Escape', preventDefault: vi.fn(), stopPropagation: vi.fn() };
        h.ctrl.onKeydown(event);
        expect(event.preventDefault).toHaveBeenCalled();
        expect(event.stopPropagation).toHaveBeenCalled();
        expect(h.ctrl.open).toBe(false);
        expect(h.ctrl.loaded).toBe(false);
        expect(h.opener.focus).toHaveBeenCalled();
    });

    it('moves focus into the panel and alert elements when set', async () => {
        const h = harness();
        await h.ctrl.openChatAsNote();
        const panel = {
            focus: vi.fn(),
            querySelector: () => null,
            querySelectorAll: () => [],
            contains: () => false,
        };
        h.ctrl.setPanel(panel);
        expect(panel.focus).toHaveBeenCalledTimes(1);

        const alert = { focus: vi.fn() };
        h.ctrl.setAlert(alert);
        expect(alert.focus).toHaveBeenCalledTimes(1);
    });
});
