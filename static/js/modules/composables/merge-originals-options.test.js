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
