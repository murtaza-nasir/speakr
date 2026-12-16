/** Files belong to the recording. Notes and the resulting count are per viewer. */
import { createApiClient } from '../utils/api.js';
import { confirmDialog } from '../utils/dialogs.js';

export function useAttachments({ selectedRecording, csrfToken, maxAttachmentSizeMB }, { t, showToast }) {
    const { computed, ref } = Vue;
    const api = createApiClient(csrfToken);
    const pending = ref(new Set());
    const busy = computed(() => pending.value.has(selectedRecording.value?.id));
    const available = computed(() => {
        const rec = selectedRecording.value;
        return !!rec?.id && !rec.incognito && Array.isArray(rec.attachments);
    });
    const attachments = computed(() => available.value ? selectedRecording.value.attachments : []);
    const canManageAttachments = computed(() => available.value && selectedRecording.value.is_owner);
    const noteCount = computed(() => selectedRecording.value?.notes?.trim() ? 1 : 0);
    const materialsCount = computed(() => noteCount.value + attachments.value.length);
    const materialsHint = computed(() => available.value
        ? `${t('notes.title')} ${noteCount.value} · ${t('attachments.title')} ${attachments.value.length}`
        : t('notes.title'));

    const base = (id) => `/api/recordings/${id}/attachments`;
    const attachmentUrl = (item) => `${base(selectedRecording.value.id)}/${item.id}`;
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
        pending.value.add(id);
        try {
            // One request per file. A change of selection must not redirect
            // the next file in this batch to a different recording.
            for (const file of files) {
                if (maxAttachmentSizeMB.value && file.size > maxAttachmentSizeMB.value * 1024 * 1024) {
                    fail(`${file.name} — ${t('errors.fileTooLargeMaxSize', { size: maxAttachmentSizeMB.value })}`);
                    continue;
                }
                const body = new FormData();
                body.append('file', file);
                const response = await api.postFormData(base(id), body);
                if (!response.ok) {
                    fail(`${file.name} — ${await errorMessage(response)}`);
                    continue;
                }
                const item = await response.json();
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
        attachments, canManageAttachments, attachmentsBusy: busy, materialsCount, materialsHint,
        attachmentUrl, uploadAttachments, deleteAttachment,
    };
}
