/**
 * The bulk tag add and remove name the recordings they skipped.
 *
 * POST /api/recordings/bulk-tags skips a recording that no longer exists,
 * that the user cannot see, or that the user may not change this tag on, and
 * lists it in `skipped`. Only the affected recordings change in the list, the
 * confirmation counts them, and a warning toast gives the number skipped.
 */

import { beforeAll, describe, expect, it, vi } from 'vitest';

const ref = (value) => ({ value });
let useBulkOperations;

beforeAll(async () => {
    globalThis.Vue = { ref, computed: (fn) => ({ get value() { return fn(); } }), watch: () => {} };
    globalThis.document = { querySelector: () => null };
    ({ useBulkOperations } = await import('./bulk-operations.js'));
});

const TAG = { id: 5, name: 'Budget', color: '#123456' };

function setup(reply, tagged = false) {
    const recordings = ref([1, 2, 3].map(id => ({ id, tags: tagged ? [{ ...TAG }] : [] })));
    const options = {
        selectedRecordingIds: ref(new Set([1, 2, 3])),
        selectedRecordings: ref([]),
        recordings,
        selectedRecording: ref(null),
        bulkActionInProgress: ref(false),
        availableTags: ref([TAG]),
        availableFolders: ref([]),
        showToast: vi.fn(),
        setGlobalError: vi.fn(),
        exitSelectionMode: vi.fn(),
        t: (key, params) => `${key}${params ? JSON.stringify(params) : ''}`,
    };
    globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => reply }));
    const bulk = useBulkOperations(options);
    // The bulk tag dialog picks the action and the tag, then runs the update
    bulk.run = async (tagId, action) => {
        bulk.bulkTagAction.value = action;
        bulk.bulkTagSelectedId.value = tagId;
        await bulk.executeBulkTag();
    };
    return { options, bulk };
}

describe('bulk tag update', () => {
    it('adds to the affected recordings only and says how many were skipped', async () => {
        const { options, bulk } = setup({
            success: true, affected_ids: [1], affected_count: 1,
            skipped: [{ id: 2, code: 'group_tag_apply_denied' }, { id: 3, code: 'recording_not_found' }],
        });
        await bulk.run(TAG.id, 'add');
        expect(options.recordings.value.map(r => r.tags.length)).toEqual([1, 0, 0]);
        const toasts = options.showToast.mock.calls;
        expect(toasts.map(c => c[0])).toEqual([
            'messages.tagAddedToRecordings{"count":1}',
            'messages.recordingsSkippedInTagUpdatePlural{"count":2}',
        ]);
        expect(toasts[1][3]).toBe('warning');
    });

    it('shows only the warning when every recording was skipped on a removal', async () => {
        const { options, bulk } = setup({
            success: true, affected_ids: [], affected_count: 0,
            skipped: [{ id: 1 }, { id: 2 }, { id: 3 }],
        }, true);
        await bulk.run(TAG.id, 'remove');
        expect(options.recordings.value.every(r => r.tags.length === 1)).toBe(true);
        expect(options.showToast.mock.calls.map(c => c[3])).toEqual(['warning']);
    });

    it('shows only the confirmation when nothing was skipped', async () => {
        const { options, bulk } = setup({ success: true, affected_ids: [1, 2, 3], affected_count: 3, skipped: [] }, true);
        await bulk.run(TAG.id, 'remove');
        expect(options.recordings.value.every(r => r.tags.length === 0)).toBe(true);
        expect(options.showToast.mock.calls.map(c => c[0])).toEqual(['messages.tagRemovedFromRecordingsPlural{"count":3}']);
    });
});
