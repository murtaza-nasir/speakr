/**
 * The bulk folder move names the recordings it skipped.
 *
 * POST /api/recordings/bulk/folder skips a recording that no longer exists
 * or that the user can only view, and lists it in `skipped`. Only the other
 * recordings change folder in the list, and a warning toast gives the
 * number skipped.
 */

import { beforeAll, describe, expect, it, vi } from 'vitest';

const ref = (value) => ({ value });
let useBulkOperations;

beforeAll(async () => {
    globalThis.Vue = { ref, computed: (fn) => ({ get value() { return fn(); } }), watch: () => {} };
    globalThis.document = { querySelector: () => null };
    ({ useBulkOperations } = await import('./bulk-operations.js'));
});

function setup(reply) {
    const recordings = ref([{ id: 1, folder_id: null }, { id: 2, folder_id: null }, { id: 3, folder_id: null }]);
    const options = {
        selectedRecordingIds: ref(new Set([1, 2, 3])),
        selectedRecordings: ref([]),
        recordings,
        selectedRecording: ref({ id: 2, folder_id: null }),
        bulkActionInProgress: ref(false),
        availableTags: ref([]),
        availableFolders: ref([{ id: 9, name: 'Projects' }]),
        showToast: vi.fn(),
        setGlobalError: vi.fn(),
        exitSelectionMode: vi.fn(),
        t: (key, params) => `${key}${params ? JSON.stringify(params) : ''}`,
    };
    globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => reply }));
    return { options, bulk: useBulkOperations(options) };
}

describe('bulkAssignFolder', () => {
    it('moves only the recordings the server did not skip and says how many were skipped', async () => {
        const { options, bulk } = setup({
            success: true, updated_count: 1,
            skipped: [{ id: 2, code: 'permission_denied' }, { id: 3, code: 'recording_not_found' }],
        });
        await bulk.bulkAssignFolder(9);
        expect(options.recordings.value.map(r => r.folder_id)).toEqual([9, null, null]);
        expect(options.selectedRecording.value.folder_id).toBe(null);
        const toasts = options.showToast.mock.calls;
        expect(toasts).toHaveLength(2);
        expect(toasts[0][0]).toBe('messages.recordingsMovedToFolder{"count":1,"name":"Projects"}');
        expect(toasts[1][0]).toBe('messages.recordingsSkippedInFolderMovePlural{"count":2}');
        expect(toasts[1][3]).toBe('warning');
    });

    it('shows only the warning when every recording was skipped', async () => {
        const { options, bulk } = setup({ success: true, updated_count: 0, skipped: [{ id: 1 }, { id: 2 }, { id: 3 }] });
        await bulk.bulkAssignFolder(null);
        expect(options.recordings.value.every(r => r.folder_id === null)).toBe(true);
        expect(options.showToast.mock.calls.map(c => c[3])).toEqual(['warning']);
    });

    it('shows only the confirmation when nothing was skipped', async () => {
        const { options, bulk } = setup({ success: true, updated_count: 3, skipped: [] });
        await bulk.bulkAssignFolder(9);
        expect(options.recordings.value.map(r => r.folder_id)).toEqual([9, 9, 9]);
        expect(options.showToast.mock.calls.map(c => c[3])).toEqual(['success']);
    });
});
