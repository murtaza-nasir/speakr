/** The tag dialog and the folder menus offer what the server allows on a shared recording. */

import { beforeAll, describe, expect, it, vi } from 'vitest';

const ref = (value) => ({ value });
let useRecordingOptions;
let run;

beforeAll(async () => {
    globalThis.Vue = {
        ref, computed: (fn) => ({ get value() { return fn(); } }),
        watch: (source, callback) => { run = callback; callback(); },
    };
    ({ useRecordingOptions } = await import('./recording-options.js'));
});

const folders = ref([{ id: 1 }, { id: 2 }]);
const ids = (o) => o.foldersForRecording.value.map(f => f.id);

describe('useRecordingOptions', () => {
    it('offers everything on an own recording, without a request', () => {
        globalThis.fetch = vi.fn();
        const o = useRecordingOptions({ selectedRecording: ref({ id: 5, is_shared: false }), availableFolders: folders });
        expect(fetch).not.toHaveBeenCalled();
        expect([o.canApplyTag({ id: 9 }), o.canRemoveTag({ id: 9 }), o.canLeaveFolder.value]).toEqual([true, true, true]);
        expect(ids(o)).toEqual([1, 2]);
    });

    it('offers only what the server names on a shared recording, and nothing before the answer', async () => {
        globalThis.fetch = vi.fn(async () => ({
            ok: true, json: async () => ({ tag_ids: [7], removable_tag_ids: [8], folder_ids: [2], no_folder: false }),
        }));
        const o = useRecordingOptions({ selectedRecording: ref({ id: 5, is_shared: true }), availableFolders: folders });
        expect([o.canApplyTag({ id: 7 }), ids(o)]).toEqual([false, []]);
        await vi.waitFor(() => expect(o.canApplyTag({ id: 7 })).toBe(true));
        expect(fetch).toHaveBeenCalledWith('/api/recordings/5/options');
        expect([o.canApplyTag({ id: 8 }), o.canRemoveTag({ id: 8 }), o.canRemoveTag({ id: 7 })]).toEqual([false, true, false]);
        expect([o.canLeaveFolder.value, ids(o)]).toEqual([false, [2]]);
    });

    it('has no folder menu when no folder can be chosen', async () => {
        const menu = async (answer, folderId) => {
            globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => answer }));
            const o = useRecordingOptions({
                selectedRecording: ref({ id: 5, is_shared: true, folder_id: folderId }), availableFolders: folders });
            await new Promise(resolve => setTimeout(resolve, 5));
            return o.canChangeFolder.value;
        };
        expect(await menu({ folder_ids: [], no_folder: true }, null)).toBe(false);
        expect(await menu({ folder_ids: [], no_folder: false }, 1)).toBe(false);
        expect(await menu({ folder_ids: [], no_folder: true }, 1)).toBe(true);
        expect(await menu({ folder_ids: [2], no_folder: false }, null)).toBe(true);
    });

    it('offers everything when there is no answer: the server still refuses', async () => {
        vi.spyOn(console, 'warn').mockImplementation(() => {});
        globalThis.fetch = vi.fn(async () => { throw new Error('offline'); });
        const o = useRecordingOptions({ selectedRecording: ref({ id: 5, is_shared: true }), availableFolders: folders });
        await vi.waitFor(() => expect(o.canApplyTag({ id: 7 })).toBe(true));
    });

    it('drops the answer for a recording that is no longer open', async () => {
        const answers = [];
        globalThis.fetch = vi.fn(() => new Promise(resolve => answers.push(resolve)));
        const selected = ref({ id: 5, is_shared: true });
        const o = useRecordingOptions({ selectedRecording: selected, availableFolders: folders });
        selected.value = { id: 6, is_shared: true };
        run();
        const reply = (tag) => ({ ok: true, json: async () => ({ tag_ids: [tag] }) });
        answers[1](reply(66));
        await vi.waitFor(() => expect(o.canApplyTag({ id: 66 })).toBe(true));
        answers[0](reply(55));
        await new Promise(resolve => setTimeout(resolve, 5));
        expect([o.canApplyTag({ id: 55 }), o.canApplyTag({ id: 66 })]).toEqual([false, true]);
    });
});
