import { afterEach, describe, expect, it, vi } from 'vitest';
import { useAttachments } from './attachments.js';

const ref = (value) => ({ value });
const watchers = [];
// What the browser has stored (localStorage); a new browser unless keep is set
const stored = new Map();
function setup(recording = {}, { maxFiles = 20, position = null, keep = false } = {}) {
    watchers.length = 0;
    if (!keep) stored.clear();
    vi.stubGlobal('localStorage', {
        getItem: (key) => (stored.has(key) ? stored.get(key) : null),
        setItem: (key, value) => { stored.set(key, String(value)); },
    });
    vi.stubGlobal('Vue', {
        ref,
        computed: (fn) => ({ get value() { return fn(); } }),
        watch: (source, run) => { watchers.push({ source, run, last: source() }); },
    });
    vi.stubGlobal('fetch', vi.fn());
    const selectedRecording = ref({ id: 1, is_owner: true, attachments: [], ...recording });
    const showToast = vi.fn();
    const filesPosition = ref(position);
      const maxAttachmentsPerRecording = ref(maxFiles);
      const allowedAttachmentExtensions = ref(null);
      const ui = useAttachments({
          selectedRecording, csrfToken: ref('csrf'), maxAttachmentSizeMB: ref(1), maxAttachmentsPerRecording,
          allowedAttachmentExtensions, filesPosition,
      }, { t: (key, params) => (params?.count ? `${key}:${params.count}` : key), showToast });
      return { ...ui, selectedRecording, showToast, filesPosition, maxAttachmentsPerRecording, allowedAttachmentExtensions };
}
// What Vue does after a change: run the watchers whose source has a new value
const flush = () => watchers.forEach((w) => {
    const now = w.source();
    if (now !== w.last) { w.last = now; w.run(now); }
});
const pick = (...files) => ({ target: { files, value: files[0].name } });
const slides = () => new File(['slides'], 'slides.pdf');
const rows = (count) => Array.from({ length: count }, (_, i) => ({ id: `f${i}`, filename: `file-${i}.pdf`, file_size: 10 }));
afterEach(() => vi.unstubAllGlobals());

describe('recording files', () => {
    it('lists the files of the recording, and none while attachments are off', () => {
        const { selectedRecording, attachments, canManageAttachments } = setup({ notes: 'A note with many words' });
        expect(attachments.value).toEqual([]);
        selectedRecording.value.attachments = [{}, {}];
        expect(attachments.value).toHaveLength(2);
        expect(canManageAttachments.value).toBe(true);
        // The server leaves the list out while attachments are turned off
        selectedRecording.value = { id: 1, is_owner: true, notes: 'A note' };
        expect(attachments.value).toEqual([]);
        expect(canManageAttachments.value).toBe(false);
        selectedRecording.value = null;
        expect(attachments.value).toEqual([]);
        expect(canManageAttachments.value).toBeFalsy();
    });

    it.each([{ is_owner: false }, { incognito: true }, { attachments: undefined }])(
        'does not offer or send uploads for %o', async (rec) => {
            const ui = setup(rec);
            expect(ui.canManageAttachments.value).toBeFalsy();
            await ui.uploadAttachments(pick(slides()));
            expect(fetch).not.toHaveBeenCalled();
        });

      it('offers the picker only the extensions in a readable list', () => {
          const ui = setup();
          expect(ui.attachmentAccept.value).toBeNull();
          ui.allowedAttachmentExtensions.value = '';
          expect(ui.attachmentAccept.value).toBeNull();
          ui.allowedAttachmentExtensions.value = 'doc,docx';
          expect(ui.attachmentAccept.value).toBe('.doc,.docx');
      });

      it('skips oversize files, reports server refusals and permits retrying', async () => {
        const ui = setup();
        fetch.mockResolvedValueOnce(Response.json({}, { status: 507 }));
        const event = pick(new File([new Uint8Array(1024 * 1024 + 1)], 'large.pdf'), slides());
        await ui.uploadAttachments(event);
        expect(event.target.value).toBe('');
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(ui.showToast.mock.calls.map(([text]) => text)).toEqual([
            'large.pdf: errors.fileTooLargeMaxSize', 'slides.pdf: errors.quotaExceeded',
        ]);
        expect(ui.attachmentsBusy.value).toBe(false);
        expect(ui.attachments.value).toEqual([]);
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

    it('is below the notes unless the account asks for above', () => {
        const ui = setup();
        expect(ui.filesAbove.value).toBe(false);
        ui.filesPosition.value = 'below';
        expect(ui.filesAbove.value).toBe(false);
        ui.filesPosition.value = 'above';
        expect(ui.filesAbove.value).toBe(true);
    });

    it('keeps the fold of the files closed until it is opened, and the browser keeps the choice', () => {
        const ui = setup({ attachments: rows(5) });
        expect(ui.filesExpanded.value).toBe(false);
        // Every file is in the list: no row is held back behind a button
        expect(ui.attachments.value.map((a) => a.id)).toEqual(['f0', 'f1', 'f2', 'f3', 'f4']);
        expect(ui.visibleAttachments).toBeUndefined();
        ui.setFilesExpanded(true);
        expect(ui.filesExpanded.value).toBe(true);
        expect(stored.get('filesExpanded')).toBe('true');
        // The next recording, and the next page, have it open as well
        ui.selectedRecording.value = { id: 2, is_owner: true, attachments: rows(4) };
        flush();
        expect(ui.filesExpanded.value).toBe(true);
        expect(setup({ attachments: rows(2) }, { keep: true }).filesExpanded.value).toBe(true);
        ui.setFilesExpanded(false);
        expect(stored.get('filesExpanded')).toBe('false');
        expect(setup({ attachments: rows(2) }, { keep: true }).filesExpanded.value).toBe(false);
    });

    it('sends no file past the limit of a recording and says why', async () => {
        const ui = setup({ attachments: rows(1) }, { maxFiles: 2 });
        expect(ui.filesFull.value).toBe(false);
        expect(ui.attachLabel.value).toBe('attachments.add (attachments.limit)');
        fetch.mockImplementation(async () => Response.json({ id: 'new', filename: 'slides.pdf' }, { status: 201 }));
        await ui.uploadAttachments(pick(slides(), new File(['b'], 'budget.xlsx')));
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(ui.showToast.mock.calls.map(([text]) => text)).toEqual(['budget.xlsx: attachments.full:2']);
        expect(ui.attachments.value).toHaveLength(2);
        expect(ui.filesFull.value).toBe(true);
        expect(ui.attachLabel.value).toBe('attachments.full:2');
        // The server's own refusal (another tab attached a file meanwhile) is shown as it is
        ui.maxAttachmentsPerRecording.value = 5;
        fetch.mockResolvedValueOnce(Response.json({ error: 'At most 2 files' }, { status: 409 }));
        await ui.uploadAttachments(pick(slides()));
        expect(ui.showToast.mock.calls.at(-1)[0]).toBe('slides.pdf: At most 2 files');
        expect(ui.attachments.value).toHaveLength(2);
    });
});
