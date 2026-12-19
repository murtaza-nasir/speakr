/** Files belong to the recording: the owner adds and removes them, every viewer downloads them. */
import { createApiClient } from '../utils/api.js';
import { confirmDialog } from '../utils/dialogs.js';
import { attachmentIcon } from '../utils/attachment-list.js';

export function useAttachments(state, { t, showToast }) {
    const { selectedRecording, csrfToken, maxAttachmentSizeMB, maxAttachmentsPerRecording,
        allowedAttachmentExtensions, filesPosition } = state;
    const { computed, ref } = Vue;
    const api = createApiClient(csrfToken);
    const pending = ref(new Set());
    const busy = computed(() => pending.value.has(selectedRecording.value?.id));
    // Without the list in the recording, attachments are turned off: no part
    // of the page shows a file or a control for one.
    const available = computed(() => {
        const rec = selectedRecording.value;
        return !!rec?.id && !rec.incognito && Array.isArray(rec.attachments);
    });
    const attachments = computed(() => available.value ? selectedRecording.value.attachments : []);
    const canManageAttachments = computed(() => available.value && !!selectedRecording.value.is_owner);
    const filesAbove = computed(() => filesPosition?.value === 'above');
    // The fold of the files is closed until the reader opens it; the browser
    // keeps the choice, as it does for the speaker stats.
    const filesExpanded = ref(localStorage.getItem('filesExpanded') === 'true');
    const setFilesExpanded = (open) => {
        if (filesExpanded.value === !!open) return;
        filesExpanded.value = !!open;
        localStorage.setItem('filesExpanded', filesExpanded.value);
    };
    const filesFull = computed(() => {
        const max = maxAttachmentsPerRecording?.value;
        return !!max && attachments.value.length >= max;
    });
    // A list guides the picker. Empty and an unreadable list (null) leave the
    // picker open; the server still decides.
    const attachmentAccept = computed(() => {
        const list = allowedAttachmentExtensions?.value;
        if (!list) return null;
        return String(list).split(',').filter(Boolean).map((ext) => `.${ext}`).join(',');
    });

    const base = (id) => `/api/recordings/${id}/attachments`;
    const attachmentUrl = (item) => `${base(selectedRecording.value.id)}/${item.id}`;
    const attachLabel = computed(() => {
        if (filesFull.value) return t('attachments.full', { count: maxAttachmentsPerRecording.value });
        const size = maxAttachmentSizeMB.value;
        return size ? `${t('attachments.add')} (${t('attachments.limit', { size })})` : t('attachments.add');
    });
    const fail = (message) => showToast(message, 'fa-exclamation-circle', 5000, 'error');
    const errorMessage = async (response) => {
        if (response.status === 507) return t('errors.quotaExceeded');
        const body = await response.json().catch(() => null);
        return body?.error || t('errors.requestFailed', { status: response.status });
    };

    const uploadAttachments = async (event) => {
        const files = Array.from(event.target.files);
        event.target.value = ''; // Allow retrying the same file.
        if (!canManageAttachments.value || busy.value || !files.length) return;
        const { id } = selectedRecording.value;
        const max = maxAttachmentsPerRecording?.value;
        let count = attachments.value.length;
        pending.value.add(id);
        try {
            // One request per file. A change of selection must not redirect
            // the next file in this batch to a different recording.
            for (const file of files) {
                if (max && count >= max) {
                    fail(`${file.name}: ${t('attachments.full', { count: max })}`);
                    continue;
                }
                if (maxAttachmentSizeMB.value && file.size > maxAttachmentSizeMB.value * 1024 * 1024) {
                    fail(`${file.name}: ${t('errors.fileTooLargeMaxSize', { size: maxAttachmentSizeMB.value })}`);
                    continue;
                }
                const body = new FormData();
                body.append('file', file);
                const response = await api.postFormData(base(id), body);
                if (!response.ok) {
                    fail(`${file.name}: ${await errorMessage(response)}`);
                    continue;
                }
                const item = await response.json();
                count += 1;
                if (selectedRecording.value?.id === id && available.value
                        && !attachments.value.some((a) => a.id === item.id)) {
                    attachments.value.push(item);
                }
            }
        } catch {
            fail(t('errors.uploadFailed'));
        } finally {
            pending.value.delete(id);
        }
    };

    const deleteAttachment = async (item) => {
        if (!canManageAttachments.value || busy.value) return;
        const { id } = selectedRecording.value;
        const url = attachmentUrl(item);
        if (!await confirmDialog({
            message: t('attachments.confirmDelete', { name: item.filename }),
            confirmLabel: t('common.delete'), danger: true,
        })) return;
        pending.value.add(id);
        try {
            const response = await api.delete(url);
            if (!response.ok) return fail(await errorMessage(response));
            if (selectedRecording.value?.id === id && available.value) {
                selectedRecording.value.attachments = attachments.value.filter((a) => a.id !== item.id);
            }
        } catch {
            fail(t('errors.networkError'));
        } finally {
            pending.value.delete(id);
        }
    };

    return {
        attachments, canManageAttachments, attachmentsBusy: busy,
        filesAbove, filesExpanded, setFilesExpanded, filesFull, attachLabel, attachmentAccept,
        attachmentUrl, attachmentIcon, uploadAttachments, deleteAttachment,
    };
}
