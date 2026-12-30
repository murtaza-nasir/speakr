/**
 * Version history of the open recording: the earlier versions of its
 * transcript, summary and notes, what a restore would change, what each edit
 * changed, Restore with Undo, and Delete history
 * (src/api/version_history.py). For the owner, while the history is on.
 */

import { formatExact } from '../asr-editor/helpers.js';
import { createApiClient } from '../utils/api.js';
import { confirmDialog } from '../utils/dialogs.js';
import { getPageConfig } from '../utils/page-config.js';
import { saveError, saveOnVersion, versionOf } from '../utils/text-conflict.js';
import { byDay, clock, snapshots, tagsOf } from '../utils/version-rows.js';

const UNDO_MS = 10000;
const COLUMNS = { transcript: 'transcription', summary: 'summary', notes: 'notes' };

export function useVersionHistory(state, { t, showToast }) {
    const { selectedRecording, recordings, csrfToken } = state;
    const { computed, reactive } = Vue;
    const api = createApiClient(csrfToken);

    const versionHistory = reactive({
        open: false, recordingId: null, title: '', field: '', counts: {},
        loading: false, error: '', versions: [], currentSince: null,
        selected: null, compare: 'restore', view: null, viewLoading: false, viewError: '',
        restoring: false,
    });
    const versionHistoryAvailable = computed(() => {
        const recording = selectedRecording.value;
        return !!getPageConfig().versionHistory && !!recording && !!recording.is_owner && !recording.incognito
            && recording.id !== 'incognito';
    });
    const locale = () => window.i18n?.getIntlLocale?.();
    const versionDays = computed(() => byDay(snapshots(versionHistory.versions), { t, locale: locale() }));
    const versionTime = (row) => (row.change ? clock(row.change.changed_at, locale()) : t('versionHistory.earliest'));
    const versionTags = (row) => tagsOf(row, t);
    /** The current text has nothing to restore, the earliest no known change. */
    const versionCompares = (row) => [...(row.restore ? ['restore'] : []), ...(row.change ? ['edit'] : [])];

    const versionSpan = (times) => times.map((time) => formatExact(time) || '?').join('–');

    const base = () => `/api/recordings/${versionHistory.recordingId}/versions`;
    const read = async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw saveError(data, t('errors.requestFailed', { status: response.status }));
        return data;
    };

    const loadVersion = async () => {
        const version = versionHistory.selected;
        if (!version) return;
        const { compare } = versionHistory;
        const asked = () => versionHistory.selected === version && versionHistory.compare === compare;
        versionHistory.view = null;
        versionHistory.viewError = '';
        versionHistory.viewLoading = true;
        try {
            const path = compare === 'edit' ? `${version.change.id}?compare=edit` : version.restore;
            const view = await read(await api.get(`${base()}/${path}`));
            if (asked()) versionHistory.view = view;
        } catch (error) {
            if (asked()) versionHistory.viewError = error.message;
        } finally {
            if (asked()) versionHistory.viewLoading = false;
        }
    };
    const selectVersion = (version) => {
        versionHistory.selected = version;
        [versionHistory.compare] = versionCompares(version);
        return loadVersion();
    };
    const compareVersion = (compare) => {
        if (versionHistory.compare === compare) return;
        versionHistory.compare = compare;
        loadVersion();
    };
    /** On a phone the list and one version are two screens. */
    const isPhone = () => window.matchMedia('(max-width: 767px)').matches;

    /** The versions of one text; without a field, of the text changed last. */
    let requests = 0;
    const showVersionsOf = async (field = '') => {
        requests += 1;
        const request = requests;
        Object.assign(versionHistory, { field, versions: [], selected: null, view: null, error: '', loading: true });
        const asked = () => request === requests;
        try {
            const { versions, counts, field: shown } = await read(await api.get(`${base()}?field=${field}`));
            if (!asked()) return;
            Object.assign(versionHistory, { versions, counts, field: shown, loading: false });
            if (versions.length && !isPhone()) await selectVersion(versionDays.value[0].rows[0]);
        } catch (error) {
            if (asked()) Object.assign(versionHistory, { error: error.message, field: field || 'transcript', loading: false });
        }
    };
    const openVersionHistory = () => {
        const recording = selectedRecording.value;
        if (!versionHistoryAvailable.value) return undefined;
        Object.assign(versionHistory, { open: true, recordingId: recording.id, title: recording.title || '', counts: {} });
        return showVersionsOf();
    };
    const closeVersionHistory = () => { versionHistory.open = false; };

    // The page shows the recording of a reply
    const show = (recording) => {
        if (selectedRecording.value && selectedRecording.value.id === recording.id) selectedRecording.value = recording;
        const index = recordings.value.findIndex((r) => r.id === recording.id);
        if (index !== -1) recordings.value[index] = { ...recordings.value[index], ...recording };
    };

    const askToReplace = async (undo) => (await confirmDialog({
        title: t('versionHistory.newerTitle'), message: t('versionHistory.newerMessage'),
        confirmLabel: t(undo ? 'versionHistory.undo' : 'versionHistory.restore'), danger: true, focusCancel: true,
    }) === true ? 'replace' : 'keep');

    // Resolves to the reply, or to null when the text changed meanwhile and
    // the user did not replace it. undo: the reply of the restore to undo.
    const putBack = async (recordingId, versionId, field, undo) => {
        const column = COLUMNS[field];
        // An undo is meant for the text of the restore, not for an edit after it
        const text = undo ? undo.recording : selectedRecording.value;
        const shown = text?.id === recordingId ? versionOf(text, column) : undefined;
        const { outcome, data } = await saveOnVersion(column, shown, async (on) => read(await api.post(
            `/api/recordings/${recordingId}/versions/${versionId}/restore`,
            { ...(undo ? { undo: true, participants: undo.participants_before } : {}), ...(on ? { base_versions: { [column]: on } } : {}) })),
        () => askToReplace(undo));
        if (outcome !== 'saved') return null;
        show(data.recording);
        return data;
    };

    const undoRestore = async (recordingId, restored, field) => {
        try {
            if (!await putBack(recordingId, restored.undo, field, restored)) return;
            showToast(t('versionHistory.undone'), 'fa-undo', 3000, 'success');
            // The dialog was opened again meanwhile: its list has the undone restore
            if (versionHistory.open && versionHistory.recordingId === recordingId) showVersionsOf(versionHistory.field);
        } catch (error) {
            showToast(error.message, 'fa-exclamation-circle', 5000, 'error');
        }
    };

    const restoreVersion = async () => {
        const { selected, field, recordingId } = versionHistory;
        if (!selected?.restore || versionHistory.restoring) return;
        versionHistory.restoring = true;
        try {
            const data = await putBack(recordingId, selected.restore, field, null);
            if (!data) return;
            closeVersionHistory();
            const message = t('versionHistory.restored');
            if (data.undo) {
                showToast({ text: message, actionLabel: t('versionHistory.undo') }, 'fa-check-circle', UNDO_MS, 'success',
                    () => undoRestore(recordingId, data, field));
            } else {
                showToast(message, 'fa-check-circle', 3000, 'success');
            }
        } catch (error) {
            showToast(error.message, 'fa-exclamation-circle', 5000, 'error');
        } finally {
            versionHistory.restoring = false;
        }
    };

    const deleteVersionHistory = async () => {
        const agreed = await confirmDialog({
            title: t('versionHistory.deleteTitle'), message: t('versionHistory.deleteMessage'),
            confirmLabel: t('versionHistory.delete'), danger: true,
        });
        if (agreed !== true) return;
        try {
            await read(await api.delete(base()));
            Object.assign(versionHistory, { versions: [], counts: {}, selected: null, view: null });
        } catch (error) {
            showToast(error.message, 'fa-exclamation-circle', 5000, 'error');
        }
    };

    return {
        versionHistory, versionHistoryAvailable, versionDays, versionTime, versionTags, versionCompares, versionSpan,
        openVersionHistory, closeVersionHistory, showVersionsOf, selectVersion, compareVersion,
        restoreVersion, deleteVersionHistory,
    };
}
