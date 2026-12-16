import { afterEach, describe, expect, it, vi } from 'vitest';
import { useAttachments } from './attachments.js';

const ref = (value) => ({ value });
function setup(recording = {}) {
    vi.stubGlobal('Vue', { ref, computed: (fn) => ({ get value() { return fn(); } }) });
    vi.stubGlobal('fetch', vi.fn());
    const selectedRecording = ref({ id: 1, is_owner: true, attachments: [], ...recording });
    const showToast = vi.fn();
    const ui = useAttachments({ selectedRecording, csrfToken: ref('csrf'), maxAttachmentSizeMB: ref(1) },
        { t: (key) => key, showToast });
    return { ...ui, selectedRecording, showToast };
}
const pick = (...files) => ({ target: { files, value: files[0].name } });
const slides = () => new File(['slides'], 'slides.pdf');
afterEach(() => vi.unstubAllGlobals());

describe('recording materials', () => {
    it('counts the viewer’s note once, and only visible files', () => {
        const { selectedRecording, materialsCount } = setup({ notes: '  \n ' });
        expect(materialsCount.value).toBe(0);
        selectedRecording.value.notes = 'A note with many words';
        expect(materialsCount.value).toBe(1);
        selectedRecording.value.attachments = [{}, {}];
        expect(materialsCount.value).toBe(3);
        selectedRecording.value.notes = '';
        expect(materialsCount.value).toBe(2);
        selectedRecording.value = null;
        expect(materialsCount.value).toBe(0);
    });

    it.each([{ is_owner: false }, { incognito: true }, { attachments: undefined }])(
        'does not offer or send uploads for %o', async (rec) => {
            const ui = setup(rec);
            expect(ui.canManageAttachments.value).toBeFalsy();
            await ui.uploadAttachments(pick(slides()));
            expect(fetch).not.toHaveBeenCalled();
        });

    it('skips oversize files, reports server refusals and permits retrying', async () => {
        const ui = setup();
        fetch.mockResolvedValueOnce(Response.json({}, { status: 507 }));
        const event = pick(new File([new Uint8Array(1024 * 1024 + 1)], 'large.pdf'), slides());
        await ui.uploadAttachments(event);
        expect(event.target.value).toBe('');
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(ui.showToast.mock.calls.map(([text]) => text)).toEqual([
            'large.pdf — errors.fileTooLargeMaxSize', 'slides.pdf — errors.quotaExceeded',
        ]);
        expect(ui.attachmentsBusy.value).toBe(false);
        expect(ui.materialsCount.value).toBe(0);
    });

    it('keeps a batch on its original recording even when selection changes', async () => {
        const ui = setup();
        fetch.mockImplementation(async () => Response.json({ id: 'a' }, { status: 201 }));
        const done = ui.uploadAttachments(pick(slides(), slides()));
        expect(ui.attachmentsBusy.value).toBe(true);
        ui.selectedRecording.value = { id: 2, is_owner: true, attachments: [] };
        expect(ui.attachmentsBusy.value).toBe(false);
        await done;
        expect(fetch).toHaveBeenCalledTimes(2);
        for (const [url, options] of fetch.mock.calls) {
            expect(url).toBe('/api/recordings/1/attachments');
            expect(options.headers['X-CSRFToken']).toBe('csrf');
            expect(options.body.get('file').name).toBe('slides.pdf');
        }
        expect(ui.attachments.value).toEqual([]);
    });
});
