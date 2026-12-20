/**
 * The merge dialog offers deleting the originals, or removing their audio,
 * only to a user who may delete recordings.
 *
 * POST /api/recordings/merge answers 403 to delete_originals and
 * remove_original_audio while users_can_delete is off, and a merge started
 * from a recording with either flag is not made. A storage quota answer
 * without merge_options (the originals were already to be deleted or to lose
 * their audio) is shown as an error; the dialog does not suggest removing
 * the audio again.
 */

import { beforeAll, describe, expect, it, vi } from 'vitest';

const ref = (value) => ({ value });
let useBulkOperations;

beforeAll(async () => {
    globalThis.Vue = { ref, computed: (fn) => ({ get value() { return fn(); } }), watch: () => {} };
    globalThis.document = { querySelector: () => null };
    ({ useBulkOperations } = await import('./bulk-operations.js'));
});

function setup(extra = {}) {
    const options = {
        selectedRecordingIds: ref(new Set([1, 2])),
        selectedRecordings: ref([{ id: 1 }, { id: 2 }]),
        recordings: ref([{ id: 1 }, { id: 2 }]),
        selectedRecording: ref(null),
        bulkActionInProgress: ref(false),
        availableTags: ref([]),
        availableFolders: ref([]),
        showToast: vi.fn(),
        setGlobalError: vi.fn(),
        exitSelectionMode: vi.fn(),
        t: (key, params) => `${key}${params ? JSON.stringify(params) : ''}`,
        ...extra,
    };
    return { bulk: useBulkOperations(options), options };
}

describe('what the merge dialog offers for the originals', () => {
    it('offers all three choices to a user who may delete recordings', () => {
        const { bulk } = setup({ canDeleteRecordings: ref(true) });
        expect(bulk.mergeOriginalsOptions.value).toEqual(['keep', 'remove_audio', 'delete']);
        bulk.openMergeForRecording();
        expect(bulk.mergeOriginals.value).toBe('delete');
        bulk.openMergeWith([{ id: 1 }], { deleteOriginals: true });
        expect(bulk.mergeOriginals.value).toBe('delete');
    });

    it('offers all three choices when the setting was not passed', () => {
        const { bulk } = setup();
        expect(bulk.mergeOriginalsOptions.value).toEqual(['keep', 'remove_audio', 'delete']);
    });

    it('offers only keeping the originals to a user who may not delete recordings', () => {
        const { bulk } = setup({ canDeleteRecordings: ref(false) });
        expect(bulk.mergeOriginalsOptions.value).toEqual(['keep']);
        bulk.openMergeForRecording();
        expect(bulk.mergeOriginals.value).toBe('keep');
        bulk.openMergeWith([{ id: 1 }], { deleteOriginals: true });
        expect(bulk.mergeOriginals.value).toBe('keep');
    });
});

describe('a storage quota answer to a merge', () => {
    const quota = { code: 'storage_quota_exceeded', error: 'Your storage quota is full.' };

    async function merge(reply, originals) {
        const { bulk, options } = setup({ canDeleteRecordings: ref(true) });
        globalThis.fetch = vi.fn(async () => ({ ok: false, status: 507, json: async () => reply }));
        bulk.openBulkMergeModal();
        bulk.mergeOriginals.value = originals;
        await bulk.executeBulkMerge();
        return { bulk, options };
    }

    it('suggests removing the audio when the originals were to be kept', async () => {
        const { bulk, options } = await merge({ ...quota, merge_options: ['remove_original_audio', 'delete_originals'] }, 'keep');
        expect(bulk.mergeOriginals.value).toBe('remove_audio');
        expect(bulk.mergeStorageNotice.value).not.toBe('');
        expect(options.setGlobalError).not.toHaveBeenCalled();
    });

    it('is shown as an error when the originals were already to be deleted', async () => {
        const { bulk, options } = await merge(quota, 'delete');
        expect(bulk.mergeOriginals.value).toBe('delete');
        expect(bulk.mergeStorageNotice.value).toBe('');
        expect(options.setGlobalError).toHaveBeenCalledTimes(1);
    });
});

describe('the notice that the files of deleted originals are moved', () => {
    function dialog(list, originals) {
        const { bulk } = setup({ canDeleteRecordings: ref(true) });
        bulk.openMergeWith(list);
        bulk.mergeOriginals.value = originals;
        return bulk;
    }
    const plain = { id: 1, attachment_count: 0 };
    const withFiles = { id: 2, attachment_count: 3 };

    it('is shown when the originals are deleted and one of them has a file', () => {
        expect(dialog([plain, withFiles], 'delete').mergeMovesFiles.value).toBe(true);
    });

    it('is not shown when no original has a file', () => {
        expect(dialog([plain, { id: 3 }], 'delete').mergeMovesFiles.value).toBe(false);
    });

    it('is not shown when the originals are kept, with or without their audio', () => {
        expect(dialog([plain, withFiles], 'keep').mergeMovesFiles.value).toBe(false);
        expect(dialog([plain, withFiles], 'remove_audio').mergeMovesFiles.value).toBe(false);
    });

    it('follows the choice and the list while the dialog is open', () => {
        const bulk = dialog([plain, withFiles], 'keep');
        bulk.mergeOriginals.value = 'delete';
        expect(bulk.mergeMovesFiles.value).toBe(true);
        bulk.removeMergeItem(1);
        expect(bulk.mergeMovesFiles.value).toBe(false);
        bulk.addMergeCandidate(withFiles);
        expect(bulk.mergeMovesFiles.value).toBe(true);
    });

    it('counts the files of an opened recording, which has the list itself', () => {
        const opened = { id: 4, attachment_count: 0, attachments: [{ id: 9 }] };
        expect(dialog([plain, opened], 'delete').mergeMovesFiles.value).toBe(true);
        const emptied = { id: 5, attachment_count: 2, attachments: [] };
        expect(dialog([plain, emptied], 'delete').mergeMovesFiles.value).toBe(false);
    });

    it('never counts the clip that was just recorded', () => {
        const { bulk } = setup({ canDeleteRecordings: ref(true) });
        bulk.openMergeForRecording();
        expect(bulk.mergeOriginals.value).toBe('delete');
        expect(bulk.mergeMovesFiles.value).toBe(false);
        bulk.addMergeCandidate(withFiles);
        expect(bulk.mergeMovesFiles.value).toBe(true);
    });
});

describe('the notice in the merge dialog', () => {
    it('is in the template, bound to mergeMovesFiles, with a sentence in every language', async () => {
        const { readFileSync, readdirSync } = await import('node:fs');
        const html = readFileSync('templates/modals/bulk-merge-modal.html', 'utf8');
        expect(html).toMatch(/v-if="mergeMovesFiles"[\s\S]{0,300}t\('mergeRecordings\.filesNote'\)/);
        const files = readdirSync('static/locales').filter((f) => f.endsWith('.json'));
        expect(files).toHaveLength(8);
        const en = JSON.parse(readFileSync('static/locales/en.json', 'utf8')).mergeRecordings.filesNote;
        expect(en).toBe('The files of the originals are moved to the merged recording.');
        for (const file of files) {
            const text = JSON.parse(readFileSync(`static/locales/${file}`, 'utf8')).mergeRecordings.filesNote;
            expect(text, file).toBeTruthy();
            if (file !== 'en.json') expect(text, file).not.toBe(en);
        }
    });
});
