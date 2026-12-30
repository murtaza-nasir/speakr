/**
 * Export an Ambrose recording chat into the viewer's own Notes.
 *
 * The dialog state, open guards, Notes-editor gate, latest-detail fetch,
 * preview derivation, replace confirmation, /save request, 409 reload cycle,
 * field-level state update, toast action and focus handling. The Markdown
 * itself comes from the pure formatter (modules/assistant/note-export.js).
 * Inputs are injected so the controller runs without Vue or the DOM in tests.
 */

import {
    MAX_NOTE_CHARS, buildChatNote, codePointLength, normalizeLegacyWarning,
} from '../assistant/note-export.js';
import { stripWrittenSourcesMarkdown } from '../assistant/sources-tail.js';
import { confirmDialog as defaultConfirmDialog } from '../utils/dialogs.js';
import { getPageConfig } from '../utils/page-config.js';
import { showToast as defaultShowToast } from '../utils/toast.js';

const EMPTY_WARNINGS = () => ({ streaming: 0, failed: 0, stoppedEmpty: 0, unpairedQuestions: 0, thinking: 0 });

function hasAnswerText(message) {
    if (!message || message.role !== 'assistant') return false;
    if (message.failed === true || message.streaming === true) return false;
    const raw = typeof message.content === 'string' ? message.content : '';
    let content = raw.replace(/\r\n?/g, '\n').replace(/\s+$/, '');
    content = normalizeLegacyWarning(content).content.replace(/\s+$/, '');
    content = stripWrittenSourcesMarkdown(content).replace(/\s+$/, '');
    return content.trim() !== '';
}

/** Whether an answer can be exported (finished, not failed, has text after cleanup). */
export function canExportAnswer(messages, index) {
    if (!Array.isArray(messages)) return false;
    if (!Number.isInteger(index) || index < 0 || index >= messages.length) return false;
    return hasAnswerText(messages[index]);
}

/** Whether a chat has at least one exportable answer. */
export function canExportChat(messages) {
    if (!Array.isArray(messages)) return false;
    for (let i = 0; i < messages.length; i++) {
        if (hasAnswerText(messages[i])) return true;
    }
    return false;
}

function countExportableAnswers(messages) {
    if (!Array.isArray(messages)) return 0;
    let count = 0;
    for (let i = 0; i < messages.length; i++) {
        if (hasAnswerText(messages[i])) count += 1;
    }
    return count;
}

function cloneValue(value, seen = new WeakMap()) {
    if (value === null || typeof value !== 'object') return value;
    if (value instanceof Date) return new Date(value.getTime());
    if (seen.has(value)) return seen.get(value);
    if (Array.isArray(value)) {
        const out = [];
        seen.set(value, out);
        for (const item of value) out.push(cloneValue(item, seen));
        return out;
    }
    const out = {};
    seen.set(value, out);
    for (const key of Object.keys(value)) out[key] = cloneValue(value[key], seen);
    return out;
}

function deepFreeze(value, seen = new WeakSet()) {
    if (value === null || typeof value !== 'object') return value;
    if (seen.has(value)) return value;
    seen.add(value);
    if (Array.isArray(value)) {
        for (const item of value) deepFreeze(item, seen);
    } else {
        for (const key of Object.keys(value)) deepFreeze(value[key], seen);
    }
    return Object.freeze(value);
}

function initialFields() {
    return {
        open: false,
        loading: false,
        loaded: false,
        loadFailed: false,
        unavailable: false,
        targetId: null,
        targetTitle: '',
        isOwner: null,
        currentNotes: '',
        baseVersion: undefined,
        scope: 'whole',
        selectedIndex: null,
        hasAnswerOption: false,
        fromAnswer: false,
        wholeCount: 0,
        mode: 'append',
        previewView: 'result',
        previewBlock: '',
        block: '',
        previewText: '',
        result: '',
        characterCount: 0,
        overLimit: false,
        includedCount: 0,
        warnings: EMPTY_WARNINGS(),
        warningLines: [],
        snapshotHasStreaming: false,
        conflictNotice: '',
        conflictReloadFailed: false,
        reloading: false,
        saveErrorText: '',
        saveErrorKind: '',
        disabledReason: '',
        canSave: false,
        controlsLocked: false,
        saving: false,
        announcement: '',
        maxChars: MAX_NOTE_CHARS,
        notesEmpty: false,
    };
}

async function normalizeHttpResult(result) {
    if (!result) return { ok: false, status: 0, data: null, networkError: true };
    if (typeof result.json === 'function' && !Object.prototype.hasOwnProperty.call(result, 'data')) {
        let data = null;
        let invalidJson = false;
        try { data = await result.json(); } catch (_) { invalidJson = true; }
        return {
            ok: result.ok === true,
            status: typeof result.status === 'number' ? result.status : 0,
            data,
            invalidJson,
        };
    }
    if (typeof result === 'object') {
        if (typeof result.ok === 'boolean' || 'data' in result || 'networkError' in result || 'status' in result) {
            return {
                ok: result.ok === true,
                status: typeof result.status === 'number' ? result.status : 0,
                data: result.data === undefined ? null : result.data,
                networkError: result.networkError === true,
                invalidJson: result.invalidJson === true,
            };
        }
        return { ok: true, status: 200, data: result, invalidJson: false };
    }
    return { ok: false, status: 0, data: null, networkError: true };
}

async function defaultFetchDetail(id) {
    const response = await fetch(`/api/recordings/${encodeURIComponent(String(id))}`);
    let data = null;
    let invalidJson = false;
    try { data = await response.json(); } catch (_) { invalidJson = true; }
    return {
        ok: response.ok === true,
        status: typeof response.status === 'number' ? response.status : 0,
        data,
        invalidJson,
    };
}

async function defaultSaveNote({ id, notes, base_versions: baseVersions }) {
    const csrf = typeof document !== 'undefined'
        ? document.querySelector('meta[name="csrf-token"]')?.getAttribute('content')
        : null;
    const response = await fetch('/save', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrf,
        },
        body: JSON.stringify({ id, notes, base_versions: baseVersions }),
    });
    let data = null;
    let invalidJson = false;
    try { data = await response.json(); } catch (_) { invalidJson = true; }
    return {
        ok: response.ok === true,
        status: typeof response.status === 'number' ? response.status : 0,
        data,
        invalidJson,
    };
}

function isOffline() {
    return typeof navigator !== 'undefined' && navigator.onLine === false;
}

/**
 * state: the app state (selectedRecording, chatMessages refs)
 * utils: app utilities (t, tc, showToast, nextTick)
 * deps: injected t/tc/showToast/confirmDialog/fetchDetail/saveNote/now/getLocale/
 *       assistantName/getPageConfig/updateRecording/openTarget/canOpenTarget/
 *       onTargetUnavailable/isNotesEditorOpen/saveNotesAndContinue/focusEditor
 */
export function useNoteExport(state = {}, utils = {}, deps = {}) {
    const reactive = (typeof window !== 'undefined' && window.Vue && typeof window.Vue.reactive === 'function')
        ? window.Vue.reactive
        : (object) => object;
    const selectedRecording = state.selectedRecording || { value: null };
    const chatMessages = state.chatMessages || { value: [] };

    const t = deps.t || utils.t || ((key, params) => {
        if (typeof window !== 'undefined' && window.i18n && typeof window.i18n.t === 'function') {
            return window.i18n.t(key, params);
        }
        return key;
    });
    const tc = deps.tc || utils.tc || ((key, count, params) => {
        const pluralKey = count === 1 ? key : `${key}Plural`;
        return t(pluralKey, { ...(params || {}), count });
    });
    const showToast = deps.showToast || utils.showToast || defaultShowToast;
    const confirmFn = deps.confirmDialog || utils.confirmDialog || defaultConfirmDialog;
    const fetchDetailFn = deps.fetchDetail || deps.loadRecordingDetail || defaultFetchDetail;
    const saveNoteFn = deps.saveNote || deps.saveRecording || defaultSaveNote;
    const updateRecordingFn = deps.updateRecording || utils.updateRecording;
    const openTargetFn = deps.openTarget || utils.openTarget;
    const canOpenTargetFn = deps.canOpenTarget || utils.canOpenTarget;
    const onTargetUnavailableFn = deps.onTargetUnavailable || utils.onTargetUnavailable;
    const isEditorOpenFn = deps.isNotesEditorOpen || utils.isNotesEditorOpen || (() => false);
    const saveNotesFn = deps.saveNotesAndContinue || deps.saveEditorNotes
        || utils.saveNotesAndContinue || utils.saveEditorNotes || null;
    const focusEditorFn = deps.focusEditor || utils.focusEditor || (() => {});
    const nextTickFn = deps.nextTick || utils.nextTick || ((fn) => {
        if (typeof queueMicrotask === 'function') queueMicrotask(fn);
        else Promise.resolve().then(fn);
        return undefined;
    });

    const s = reactive(initialFields());

    let opening = false;
    let pendingSave = false;
    let loadToken = 0;
    let panelEl = null;
    let focusGuardAttached = false;
    let externalDialog = false;
    let session = { snapshot: null, now: null, locale: undefined, assistantName: 'Ambrose', opener: null };

    const safeT = (key, params) => t(key, params);

    function getLocale() {
        try {
            if (typeof deps.getLocale === 'function') return deps.getLocale();
            if (typeof deps.locale === 'function') return deps.locale();
            if (typeof deps.locale === 'string') return deps.locale;
            if (typeof window !== 'undefined' && typeof window.i18n?.getIntlLocale === 'function') {
                return window.i18n?.getIntlLocale?.();
            }
        } catch (_) { /* no locale */ }
        return undefined;
    }

    function resolveAssistantName() {
        try {
            if (typeof deps.assistantName === 'function') return deps.assistantName();
            if (typeof deps.assistantName === 'string' && deps.assistantName.trim()) return deps.assistantName;
            if (typeof utils.assistantName === 'string' && utils.assistantName.trim()) return utils.assistantName;
            if (typeof window !== 'undefined' && window.speakrAssistantName) return window.speakrAssistantName;
        } catch (_) { /* fall back */ }
        return 'Ambrose';
    }

    function currentTime() {
        if (typeof deps.now === 'function') return deps.now();
        if (deps.now instanceof Date) return new Date(deps.now.getTime());
        if (typeof deps.clock === 'function') return deps.clock();
        return new Date();
    }

    function formatNumber(value) {
        if (typeof deps.formatNumber === 'function') return deps.formatNumber(value);
        const locale = session.locale || getLocale();
        try {
            if (typeof Intl !== 'undefined' && Intl.NumberFormat) {
                return new Intl.NumberFormat(locale || undefined).format(value);
            }
        } catch (_) { /* fall back */ }
        return String(value);
    }

    function readPageConfig() {
        try {
            if (typeof deps.getPageConfig === 'function') return deps.getPageConfig() || {};
            if (typeof document === 'undefined') return {};
            return getPageConfig(document) || {};
        } catch (_) {
            return {};
        }
    }

    function isEditorOpen(targetId) {
        try {
            return !!(isEditorOpenFn && isEditorOpenFn(targetId));
        } catch (_) {
            return false;
        }
    }

    function modeLabel(mode = s.mode) {
        const key = mode === 'prepend' ? 'chatExport.modePrepend'
            : mode === 'replace' ? 'chatExport.modeReplace' : 'chatExport.modeAppend';
        return safeT(key);
    }

    function buildWarningLines(warnings, snapshotHasStreaming) {
        const lines = [];
        const w = warnings || EMPTY_WARNINGS();
        if (w.streaming > 0) lines.push(tc('chatExport.excludedStreaming', w.streaming));
        if (w.failed > 0) lines.push(tc('chatExport.excludedFailed', w.failed));
        if (w.stoppedEmpty > 0) lines.push(tc('chatExport.excludedStoppedEmpty', w.stoppedEmpty));
        if (w.unpairedQuestions > 0) lines.push(tc('chatExport.excludedUnpairedQuestions', w.unpairedQuestions));
        if (w.thinking > 0) lines.push(safeT('chatExport.excludedThinking'));
        if (snapshotHasStreaming) lines.push(safeT('chatExport.streamingSnapshotNote'));
        return lines;
    }

    function computeDisabledReason() {
        if (s.saving) return '';
        if (!s.loaded) {
            if (s.unavailable) return safeT('chatExport.recordingUnavailable');
            if (s.loadFailed) return safeT('chatExport.loadFailed');
            if (s.loading) return safeT('chatExport.loadingNotes');
            return '';
        }
        if (s.reloading) return safeT('chatExport.notesChangedReloaded');
        if (s.conflictReloadFailed) return safeT('chatExport.notesChangedReloadFailed');
        if (s.includedCount === 0) return safeT('chat.noMessages');
        if (s.overLimit) {
            return safeT('chatExport.tooLong', {
                count: formatNumber(s.characterCount),
                limit: formatNumber(s.maxChars),
            });
        }
        return '';
    }

    function isLocked() {
        return !!(s.saving || pendingSave || s.reloading);
    }

    function fieldsSubmittable() {
        return !!(s.loaded && !s.loading && !s.unavailable && !s.loadFailed && !s.saving
            && !s.reloading && !s.conflictReloadFailed && !s.overLimit
            && s.includedCount > 0);
    }

    function refreshDerived() {
        s.controlsLocked = isLocked();
        s.disabledReason = computeDisabledReason();
        s.canSave = !!(fieldsSubmittable() && !pendingSave);
    }

    function recompute({ announce = false } = {}) {
        if (!session.snapshot) {
            s.result = '';
            s.previewBlock = '';
            s.block = '';
            s.previewText = '';
            s.characterCount = 0;
            s.overLimit = false;
            s.includedCount = 0;
            s.warnings = EMPTY_WARNINGS();
            s.warningLines = [];
            s.snapshotHasStreaming = false;
            s.notesEmpty = !/\S/.test(s.currentNotes || '');
            refreshDerived();
            return;
        }
        const built = buildChatNote({
            messages: session.snapshot,
            targetTitle: s.targetTitle,
            assistantName: session.assistantName,
            scope: s.scope,
            selectedIndex: s.selectedIndex === null ? undefined : s.selectedIndex,
            now: session.now,
            locale: session.locale,
            t,
            existingNotes: s.currentNotes,
            mode: s.mode,
        });
        s.previewBlock = built.block;
        s.block = built.block;
        s.result = built.result;
        s.previewText = s.previewView === 'block' ? built.block : built.result;
        s.characterCount = built.characterCount;
        s.overLimit = built.overLimit;
        s.includedCount = built.includedCount;
        s.warnings = { ...built.warnings };
        s.warningLines = buildWarningLines(built.warnings, built.snapshotHasStreaming);
        s.snapshotHasStreaming = built.snapshotHasStreaming;
        s.notesEmpty = !/\S/.test(s.currentNotes || '');
        refreshDerived();
        if (announce) {
            s.announcement = safeT('chatExport.previewUpdated', {
                mode: modeLabel(),
                count: formatNumber(s.characterCount),
            });
        }
    }

    function clearSaveError() {
        if (s.saveErrorText || s.saveErrorKind) {
            s.saveErrorText = '';
            s.saveErrorKind = '';
        }
    }

    function setSaveError(kind, text) {
        s.saveErrorKind = kind;
        s.saveErrorText = text;
        s.announcement = text;
        refreshDerived();
    }

    function hasValidDetail(data) {
        return !!(data && typeof data === 'object' && typeof data.is_owner === 'boolean');
    }

    function applyDetail(detail, { initial = false } = {}) {
        const data = detail && typeof detail === 'object' ? detail : {};
        s.currentNotes = typeof data.notes === 'string' ? data.notes : '';
        s.baseVersion = data.text_versions ? data.text_versions.notes : undefined;
        if (typeof data.is_owner === 'boolean') s.isOwner = data.is_owner;
        else if (initial) s.isOwner = null;
        if (initial && typeof data.title === 'string') {
            s.targetTitle = data.title.trim() ? data.title : safeT('common.untitled');
        }
        s.notesEmpty = !/\S/.test(s.currentNotes);
    }

    function handleUnavailable(targetId = s.targetId) {
        s.loading = false;
        s.loaded = false;
        s.loadFailed = false;
        s.unavailable = true;
        s.reloading = false;
        s.conflictReloadFailed = false;
        s.conflictNotice = '';
        s.saveErrorText = '';
        s.saveErrorKind = '';
        s.canSave = false;
        s.disabledReason = safeT('chatExport.recordingUnavailable');
        s.announcement = s.disabledReason;
        if (typeof onTargetUnavailableFn === 'function') {
            try { onTargetUnavailableFn(targetId); } catch (_) { /* ignore */ }
        }
    }

    function detachFocusGuard() {
        if (!focusGuardAttached) return;
        focusGuardAttached = false;
        if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
            document.removeEventListener('focusin', onDocumentFocusIn);
        }
    }

    function attachFocusGuard() {
        if (focusGuardAttached) return;
        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
            document.addEventListener('focusin', onDocumentFocusIn);
            focusGuardAttached = true;
        }
    }

    function focusableElements() {
        if (!panelEl || typeof panelEl.querySelectorAll !== 'function') return [];
        const selector = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), '
            + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
        return Array.from(panelEl.querySelectorAll(selector)).filter((el) => !el.hasAttribute('disabled'));
    }

    function onDocumentFocusIn(event) {
        if (!s.open || !panelEl || externalDialog) return;
        const target = event && event.target;
        if (!target || target === panelEl) return;
        if (typeof panelEl.contains === 'function' && panelEl.contains(target)) return;
        if (typeof document !== 'undefined' && typeof document.querySelector === 'function'
            && document.querySelector('.app-dialog')) return;
        const focusables = focusableElements();
        const to = focusables[0] || panelEl;
        if (to && typeof to.focus === 'function') {
            try { to.focus(); } catch (_) { /* ignore */ }
        }
    }

    function restoreOpenerFocus() {
        const opener = session.opener;
        session.opener = null;
        if (!opener || typeof opener.focus !== 'function') return;
        if (opener.isConnected === false) return;
        nextTickFn(() => {
            try { opener.focus(); } catch (_) { /* ignore */ }
        });
    }

    function resetFields() {
        Object.assign(s, initialFields());
    }

    function closeInternal({ restoreFocus = true, focusEditor = false } = {}) {
        loadToken += 1;
        detachFocusGuard();
        panelEl = null;
        resetFields();
        if (focusEditor) focusEditorFn();
        else if (restoreFocus) restoreOpenerFocus();
        session = { snapshot: null, now: null, locale: undefined, assistantName: 'Ambrose', opener: null };
    }

    function abortForEditor() {
        closeInternal({ restoreFocus: false, focusEditor: true });
    }

    async function callFetchDetail(id) {
        try {
            const raw = await fetchDetailFn(id);
            return await normalizeHttpResult(raw);
        } catch (error) {
            return { ok: false, status: 0, data: null, networkError: true, error };
        }
    }

    async function callSaveNote(payload) {
        try {
            const raw = await saveNoteFn(payload);
            return await normalizeHttpResult(raw);
        } catch (error) {
            return { ok: false, status: 0, data: null, networkError: true, error };
        }
    }

    async function confirmWith(options) {
        externalDialog = true;
        try {
            return await confirmFn(options);
        } catch (_) {
            return false;
        } finally {
            externalDialog = false;
        }
    }

    async function loadInitial(token) {
        s.loading = true;
        s.loaded = false;
        s.loadFailed = false;
        s.unavailable = false;
        s.announcement = safeT('chatExport.loadingNotes');
        refreshDerived();
        const res = await callFetchDetail(s.targetId);
        if (token !== loadToken || !s.open) return;
        if (isEditorOpen(s.targetId)) {
            abortForEditor();
            return;
        }
        if (res.status === 404) {
            handleUnavailable(s.targetId);
            return;
        }
        s.loading = false;
        if (res.networkError || !res.ok || res.invalidJson || !hasValidDetail(res.data)) {
            s.loadFailed = true;
            s.announcement = safeT('chatExport.loadFailed');
            refreshDerived();
            return;
        }
        applyDetail(res.data, { initial: true });
        s.loaded = true;
        s.loadFailed = false;
        s.unavailable = false;
        recompute({ announce: true });
    }

    async function reloadAfterConflict(targetId) {
        const token = loadToken;
        s.reloading = true;
        s.conflictReloadFailed = false;
        s.conflictNotice = safeT('chatExport.notesChangedReloaded');
        s.announcement = s.conflictNotice;
        refreshDerived();
        const res = await callFetchDetail(targetId);
        if (token !== loadToken || !s.open) return;
        if (isEditorOpen(targetId)) {
            abortForEditor();
            return;
        }
        s.reloading = false;
        if (res.status === 404) {
            handleUnavailable(targetId);
            return;
        }
        if (res.networkError || !res.ok || res.invalidJson || !hasValidDetail(res.data)) {
            s.conflictReloadFailed = true;
            s.conflictNotice = safeT('chatExport.notesChangedReloadFailed');
            s.announcement = s.conflictNotice;
            refreshDerived();
            return;
        }
        applyDetail(res.data, { initial: false });
        s.conflictReloadFailed = false;
        s.conflictNotice = safeT('chatExport.notesChangedUpdated');
        s.announcement = s.conflictNotice;
        recompute({ announce: false });
    }

    async function editorGate(targetId) {
        if (!isEditorOpen(targetId)) return true;
        const confirmed = await confirmWith({
            title: safeT('chatExport.editorOpenTitle'),
            message: safeT('chatExport.editorOpenMessage'),
            confirmLabel: safeT('chatExport.saveNotesAndContinue'),
            cancelLabel: safeT('chatExport.keepEditing'),
        });
        if (confirmed !== true) {
            focusEditorFn();
            return false;
        }
        if (!isEditorOpen(targetId)) return true;
        if (typeof saveNotesFn !== 'function') {
            focusEditorFn();
            return false;
        }
        let outcome;
        try {
            outcome = await saveNotesFn();
        } catch (_) {
            outcome = 'failed';
        }
        if (outcome !== 'saved' && outcome !== 'load') {
            focusEditorFn();
            return false;
        }
        if (isEditorOpen(targetId)) {
            focusEditorFn();
            return false;
        }
        return true;
    }

    function getActiveElement() {
        if (typeof deps.getActiveElement === 'function') return deps.getActiveElement();
        return typeof document !== 'undefined' ? document.activeElement : null;
    }

    async function attemptOpen(fromAnswer, answerIndex) {
        if (s.open || opening) return false;
        opening = true;
        let released = false;
        const release = () => {
            if (released) return;
            released = true;
            opening = false;
        };
        try {
            const recording = selectedRecording.value;
            if (!recording || recording.incognito === true || recording.id === 'incognito' || recording.id == null) {
                return false;
            }
            const messages = chatMessages.value;
            if (!canExportChat(messages)) return false;
            if (fromAnswer) {
                if (!Number.isInteger(answerIndex) || !canExportAnswer(messages, answerIndex)) return false;
            }
            const targetId = recording.id;

            if (isEditorOpen(targetId)) {
                if (!(await editorGate(targetId))) return false;
            }
            if (isEditorOpen(targetId)) {
                focusEditorFn();
                return false;
            }

            const current = selectedRecording.value;
            if (!current || current.incognito === true || current.id === 'incognito' || current.id == null
                || String(current.id) !== String(targetId)) {
                return false;
            }
            const liveMessages = chatMessages.value;
            if (!canExportChat(liveMessages)) return false;
            if (fromAnswer && !canExportAnswer(liveMessages, answerIndex)) return false;
            if (isEditorOpen(targetId)) {
                focusEditorFn();
                return false;
            }

            const opener = getActiveElement();
            const snapshot = deepFreeze(cloneValue(liveMessages));
            session = {
                snapshot,
                now: currentTime(),
                locale: getLocale(),
                assistantName: resolveAssistantName(),
                opener,
            };
            const from = !!fromAnswer;
            const initialTitle = typeof current.title === 'string' && current.title.trim()
                ? current.title : safeT('common.untitled');

            loadToken += 1;
            const token = loadToken;
            resetFields();
            s.open = true;
            s.loading = true;
            s.targetId = targetId;
            s.targetTitle = initialTitle;
            s.fromAnswer = from;
            s.hasAnswerOption = from;
            s.selectedIndex = from ? answerIndex : null;
            s.scope = from ? 'selected' : 'whole';
            s.mode = 'append';
            s.previewView = 'result';
            s.wholeCount = countExportableAnswers(snapshot);
            s.announcement = safeT('chatExport.loadingNotes');
            s.maxChars = MAX_NOTE_CHARS;
            refreshDerived();
            release();
            await loadInitial(token);
            return true;
        } finally {
            release();
        }
    }

    function openChatAsNote() {
        return attemptOpen(false, null);
    }

    function openAnswerAsNote(index) {
        return attemptOpen(true, index);
    }

    async function retryLoad() {
        if (!s.open || s.loading || s.unavailable || s.targetId == null || isLocked()) return;
        const token = ++loadToken;
        await loadInitial(token);
    }

    async function retryReload() {
        if (!s.open || isLocked() || !s.conflictReloadFailed) return;
        await reloadAfterConflict(s.targetId);
    }

    function setScope(value) {
        if (isLocked()) return;
        if (value !== 'whole' && value !== 'selected') return;
        if (value === 'selected' && !s.hasAnswerOption) return;
        if (s.scope === value) return;
        s.scope = value;
        clearSaveError();
        recompute({ announce: true });
    }

    function setMode(value) {
        if (isLocked()) return;
        if (value !== 'append' && value !== 'prepend' && value !== 'replace') return;
        if (s.mode === value) return;
        s.mode = value;
        clearSaveError();
        recompute({ announce: true });
    }

    function setPreviewView(value) {
        if (isLocked()) return;
        if (value !== 'result' && value !== 'block') return;
        if (s.previewView === value) return;
        s.previewView = value;
        s.previewText = value === 'block' ? s.previewBlock : s.result;
    }

    function replaceHintKey() {
        if (s.isOwner === false) return 'chatExport.replacePersonalHint';
        if (s.isOwner !== true) return 'chatExport.replaceHistoryUnknownHint';
        const history = readPageConfig().versionHistory;
        if (history === true) return 'chatExport.replaceHistoryHint';
        if (history === false) return 'chatExport.replaceNoHistoryHint';
        return 'chatExport.replaceHistoryUnknownHint';
    }

    function targetOpenable() {
        if (typeof canOpenTargetFn === 'function') return !!canOpenTargetFn(s.targetId);
        return typeof openTargetFn === 'function';
    }

    async function save() {
        if (!s.open || isLocked() || !s.canSave) return;
        pendingSave = true;
        refreshDerived();
        try {
            if (s.mode === 'replace' && /\S/.test(s.currentNotes || '')) {
                const agreed = await confirmWith({
                    title: safeT('chatExport.replaceConfirmTitle'),
                    message: safeT('chatExport.replaceConfirmMessage'),
                    warning: safeT(replaceHintKey()),
                    confirmLabel: safeT('chatExport.replaceConfirmButton'),
                    cancelLabel: safeT('common.cancel'),
                    danger: true,
                    focusCancel: true,
                });
                if (agreed !== true) return;
                if (!s.open || !fieldsSubmittable()) return;
            }
            if (!s.open || !fieldsSubmittable()) return;

            s.saving = true;
            s.saveErrorText = '';
            s.saveErrorKind = '';
            s.conflictNotice = '';
            s.conflictReloadFailed = false;
            refreshDerived();

            const targetId = s.targetId;
            const payload = {
                id: targetId,
                notes: s.result,
                base_versions: { notes: s.baseVersion },
            };
            const res = await callSaveNote(payload);
            s.saving = false;
            if (!s.open) return;

            if (res.networkError || res.status === 0) {
                const offline = isOffline();
                setSaveError(offline ? 'offline' : 'network',
                    safeT(offline ? 'chatExport.offlineSave' : 'chatExport.unconfirmedSave'));
                return;
            }
            if (res.invalidJson) {
                setSaveError('server', safeT('chatExport.saveFailed'));
                return;
            }
            if (res.status === 404) {
                handleUnavailable(targetId);
                return;
            }
            if (res.status === 409 && res.data && typeof res.data === 'object'
                && res.data.code === 'text_changed') {
                await reloadAfterConflict(targetId);
                return;
            }
            if (res.status === 400) {
                const serverMessage = res.data && (res.data.error || res.data.message);
                const text = serverMessage
                    ? safeT('chatExport.invalidSave', { error: serverMessage })
                    : safeT('chatExport.saveFailed');
                setSaveError('invalid', text);
                return;
            }
            if (!res.ok || !res.data || typeof res.data !== 'object') {
                setSaveError('server', safeT('chatExport.saveFailed'));
                return;
            }

            const reply = res.data.recording && typeof res.data.recording === 'object'
                ? res.data.recording : res.data;
            const title = s.targetTitle || safeT('common.untitled');
            const openable = targetOpenable();
            if (typeof updateRecordingFn === 'function' && !isEditorOpen(targetId)) {
                updateRecordingFn(targetId, reply);
            }
            closeInternal({ restoreFocus: true });
            const message = safeT('chatExport.savedToast', { title });
            if (openable && typeof openTargetFn === 'function') {
                const action = () => {
                    try {
                        const result = openTargetFn(targetId);
                        if (result && typeof result.catch === 'function') result.catch(() => {});
                    } catch (_) { /* ignore */ }
                };
                showToast({ text: message, actionLabel: safeT('chatExport.openNotes') },
                    'fa-check-circle', 6000, 'success', action);
            } else {
                showToast(message, 'fa-check-circle', 6000, 'success');
            }
        } finally {
            s.saving = false;
            pendingSave = false;
            if (s.open) refreshDerived();
        }
    }

    function close() {
        if (isLocked()) return;
        if (!s.open) return;
        closeInternal({ restoreFocus: true });
    }

    function onKeydown(event) {
        if (!s.open || !event) return;
        if (event.key === 'Escape' || event.key === 'Esc') {
            if (typeof event.preventDefault === 'function') event.preventDefault();
            if (typeof event.stopPropagation === 'function') event.stopPropagation();
            if (isLocked()) return;
            close();
            return;
        }
        if (event.key !== 'Tab' || !panelEl) return;
        const focusables = focusableElements();
        if (!focusables.length) {
            if (typeof event.preventDefault === 'function') event.preventDefault();
            if (panelEl && typeof panelEl.focus === 'function') {
                try { panelEl.focus(); } catch (_) { /* ignore */ }
            }
            return;
        }
        const active = typeof document !== 'undefined' ? document.activeElement : null;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const inside = focusables.includes(active);
        if (event.shiftKey) {
            if (!inside || active === first || active === panelEl) {
                if (typeof event.preventDefault === 'function') event.preventDefault();
                try { last.focus(); } catch (_) { /* ignore */ }
            }
        } else if (!inside || active === last) {
            if (typeof event.preventDefault === 'function') event.preventDefault();
            try { first.focus(); } catch (_) { /* ignore */ }
        }
    }

    function setPanel(el) {
        if (panelEl && panelEl !== el) detachFocusGuard();
        panelEl = el || null;
        if (!el) {
            detachFocusGuard();
            return;
        }
        attachFocusGuard();
        nextTickFn(() => {
            if (!s.open || panelEl !== el) return;
            const target = typeof el.querySelector === 'function'
                ? (el.querySelector('[data-note-export-autofocus]') || el)
                : el;
            if (target && typeof target.focus === 'function') {
                try { target.focus(); } catch (_) { /* ignore */ }
            }
        });
    }

    function setAlert(el) {
        if (!el || typeof el.focus !== 'function') return;
        const active = typeof document !== 'undefined' ? document.activeElement : null;
        if (active === el) return;
        const tag = active && active.tagName ? String(active.tagName).toUpperCase() : '';
        if (active && panelEl && typeof panelEl.contains === 'function' && panelEl.contains(active)
            && (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT')) {
            return;
        }
        try { el.focus({ preventScroll: false }); } catch (_) {
            try { el.focus(); } catch (_) { /* ignore */ }
        }
    }

    Object.assign(s, {
        openChatAsNote,
        openAnswerAsNote,
        retryLoad,
        retryReload,
        save,
        close,
        setScope,
        setMode,
        setPreviewView,
        onKeydown,
        setPanel,
        setAlert,
        canExportChat,
        canExportAnswer,
    });

    return s;
}
