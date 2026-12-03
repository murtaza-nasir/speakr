/**
 * The bulk reprocess names the recordings it skipped.
 *
 * POST /api/recordings/bulk-reprocess skips a recording that is processing,
 * that the user can only view, that no longer exists or that has nothing to
 * reprocess, and lists it in `skipped`. Only the queued recordings change
 * status in the list, and a warning toast gives the number skipped.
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
    const recordings = ref([{ id: 1, status: 'COMPLETED' }, { id: 2, status: 'COMPLETED' }, { id: 3, status: 'PROCESSING' }]);
    const options = {
        selectedRecordingIds: ref(new Set([1, 2, 3])),
        selectedRecordings: ref([]),
        recordings,
        selectedRecording: ref({ id: 2, status: 'COMPLETED' }),
        bulkActionInProgress: ref(false),
        availableTags: ref([]),
        availableFolders: ref([]),
        showToast: vi.fn(),
        setGlobalError: vi.fn(),
        exitSelectionMode: vi.fn(),
        startReprocessingPoll: vi.fn(),
        t: (key, params) => `${key}${params ? JSON.stringify(params) : ''}`,
    };
    globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => reply }));
    return { options, bulk: useBulkOperations(options) };
}

describe('executeBulkReprocess', () => {
    it('marks only the queued recordings and says how many were skipped', async () => {
        const { options, bulk } = setup({
            success: true, queued_ids: [1], queued_count: 1,
            skipped: [{ id: 2, code: 'recording_reprocess_denied' }, { id: 3, code: 'recording_already_processing' }],
        });
        await bulk.executeBulkReprocess();
        expect(options.recordings.value.map(r => r.status)).toEqual(['SUMMARIZING', 'COMPLETED', 'PROCESSING']);
        expect(options.selectedRecording.value.status).toBe('COMPLETED');
        expect(options.startReprocessingPoll.mock.calls).toEqual([[1]]);
        const toasts = options.showToast.mock.calls;
        expect(toasts).toHaveLength(2);
        expect(toasts[0][0]).toBe('bulkReprocessModal.queuedSummaryToast{"count":1}');
        expect(toasts[1][0]).toBe('messages.recordingsSkippedInReprocessPlural{"count":2}');
        expect(toasts[1][3]).toBe('warning');
    });

    it('shows only the warning when every recording was skipped', async () => {
        const { options, bulk } = setup({
            success: true, queued_ids: [], queued_count: 0,
            skipped: [{ id: 1 }, { id: 2 }, { id: 3 }],
        });
        await bulk.executeBulkReprocess();
        expect(options.recordings.value.map(r => r.status)).toEqual(['COMPLETED', 'COMPLETED', 'PROCESSING']);
        expect(options.showToast.mock.calls.map(c => c[3])).toEqual(['warning']);
        expect(options.showToast.mock.calls[0][0]).toBe('messages.recordingsSkippedInReprocessPlural{"count":3}');
    });

    it('uses the singular for one skipped recording', async () => {
        const { options, bulk } = setup({ success: true, queued_ids: [1, 2], queued_count: 2, skipped: [{ id: 3 }] });
        await bulk.executeBulkReprocess();
        expect(options.showToast.mock.calls.map(c => c[0])).toEqual([
            'bulkReprocessModal.queuedSummaryToastPlural{"count":2}',
            'messages.recordingsSkippedInReprocess{"count":1}',
        ]);
    });

    it('shows only the confirmation when nothing was skipped', async () => {
        const { options, bulk } = setup({ success: true, queued_ids: [1, 2, 3], queued_count: 3, skipped: [] });
        await bulk.executeBulkReprocess();
        expect(options.recordings.value.every(r => r.status === 'SUMMARIZING')).toBe(true);
        expect(options.showToast.mock.calls.map(c => c[3])).toEqual(['success']);
    });
});
