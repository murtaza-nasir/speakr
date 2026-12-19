/**
 * The upload composable's handling of a recording whose upload failed
 * (#650): it is saved once, uploaded once, and its other copies (the
 * crash-recovery session, the server session) go with that upload, so that
 * nothing is offered or uploaded a second time at the next start.
 *
 * The composable runs with a minimal Vue (ref/computed), a fake
 * XMLHttpRequest that plays the server, and in-memory stand-ins for the
 * IndexedDB modules.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const store = new Map();
let nextId = 1;
vi.mock('../db/failed-uploads.js', () => ({
    storeFailedUpload: vi.fn(async (data) => {
        const id = nextId++;
        store.set(id, {
            id, clientId: data.clientId, fileName: data.file?.name || data.fileName, fileSize: data.file?.size || 0,
            notes: data.notes, tags: data.tags, asrOptions: data.asrOptions, retryCount: 0,
            fileData: new ArrayBuffer(8), mimeType: data.file?.type || 'audio/webm', timestamp: Date.now(),
            fromRecorder: !!data.fromRecorder, recordingSessionStartTime: data.recordingSessionStartTime || null,
            serverSessionId: data.serverSessionId || null, ownerId: data.ownerId ? String(data.ownerId) : null,
            folderId: data.folderId || null, duration: data.duration ?? null,
            reason: data.reason || null, quota: data.quota || null,
        });
        return id;
    }),
    getFailedUploads: vi.fn(async () => [...store.values()].map((r) => ({ ...r }))),
    deleteFailedUpload: vi.fn(async (id) => { store.delete(id); }),
    updateRetryCount: vi.fn(async (id, retryCount) => {
        if (store.has(id)) Object.assign(store.get(id), { retryCount, reason: null, quota: null });
    }),
    markQuotaBlocked: vi.fn(async (id, quota) => {
        if (store.has(id)) Object.assign(store.get(id), { reason: 'storage_quota', quota });
    }),
    triggerLocalDownload: vi.fn(() => true),
}));
// The crash-recovery copy and the remembered server session, as the tests set them.
const local = { session: null, remembered: null };
vi.mock('../db/recording-persistence.js', () => ({
    clearRecordingSessionIfStartedAt: vi.fn(async (startTime) => {
        if (local.session && local.session.startTime === startTime) { local.session = null; return true; }
        return false;
    }),
    checkForRecoverableRecording: vi.fn(async () => local.session),
}));
vi.mock('../db/server-recording-sessions.js', () => ({
    discardSession: vi.fn(async () => ({ ok: true })),
    getRememberedSession: vi.fn(() => local.remembered),
    forgetActiveSession: vi.fn(() => { local.remembered = null; }),
}));
vi.mock('../db/incognito-storage.js', () => ({
    saveIncognitoRecording: vi.fn(),
}));
vi.mock('../csrf.js', () => ({
    getUploadCsrfToken: vi.fn(async () => 'token'),
    isCsrfRejection: () => false,
}));
const sliced = { on: false };
vi.mock('../db/sliced-file-upload.js', () => ({
    shouldSliceUpload: () => sliced.on,
    uploadFileInSlices: vi.fn(),
    followSlicedUpload: vi.fn(),
    followJoinGroup: vi.fn(),
}));
const confirmDialog = vi.fn(async () => false);
vi.mock('../utils/dialogs.js', () => ({ confirmDialog: (...args) => confirmDialog(...args) }));

const FailedUploads = await import('../db/failed-uploads.js');
const RecordingDB = await import('../db/recording-persistence.js');
const ServerSessions = await import('../db/server-recording-sessions.js');
const SlicedUpload = await import('../db/sliced-file-upload.js');

// ---- a server behind a fake XMLHttpRequest ------------------------------

const server = {
    mode: 'ok',          // 'ok' | 'network' | 'timeout' | 'hang' | 'quota' | 'replay'
    existing: { id: 55, title: 'Board meeting', status: 'COMPLETED' },   // the recording a 'replay' answers with
    quota: { used: 900, quota: 1000, file: 300 },   // the numbers of a 'quota' refusal
    stored: [],          // client_upload_id of each recording the server keeps
    sends: [],           // every request: { clientId, fromRecorder, recordingSessionId }
    nextRecordingId: 100,
};

class FakeXHR {
    constructor() { this.upload = {}; this.headers = {}; }
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader(name, value) { this.headers[name] = value; }
    getResponseHeader(name) { return name.toLowerCase() === 'content-type' ? 'application/json' : null; }
    send(form) {
        const clientId = form.get('client_upload_id');
        server.sends.push({ clientId, fromRecorder: form.get('from_recorder'),
            recordingSessionId: form.get('recording_session_id'), allowDuplicate: form.get('allow_duplicate') });
        const mode = server.mode;
        queueMicrotask(() => {
            if (mode === 'hang') return;
            if (mode === 'network') { this.onerror?.(); return; }
            if (mode === 'quota') {
                // The storage is full (#744): refused, nothing stored
                this.upload.onload?.();
                this.status = 507;
                this.responseText = JSON.stringify({
                    error: 'This upload would exceed your storage quota.', code: 'storage_quota_exceeded',
                    used_bytes: server.quota.used, quota_bytes: server.quota.quota, file_bytes: server.quota.file,
                });
                this.onload?.();
                return;
            }
            if (mode === 'replay' && form.get('allow_duplicate') !== 'true') {
                // replay_duplicate_uploads: the user already has this file
                this.upload.onload?.();
                this.status = 202;
                this.responseText = JSON.stringify({
                    ...server.existing, duplicate_replay: true, duplicate_of: server.existing.id,
                    ignored: { tag_ids: [], folder_id: null, fields: [] },
                });
                this.onload?.();
                return;
            }
            // The request reached the server: it keeps the recording once per
            // client_upload_id and answers a repeat with the same one (#626).
            let recording = server.stored.find((r) => r.clientId === clientId);
            if (!recording) {
                recording = { clientId, id: server.nextRecordingId++ };
                server.stored.push(recording);
            }
            if (mode === 'timeout') { this.ontimeout?.(); return; }
            this.upload.onload?.();
            this.status = 202;
            this.responseText = JSON.stringify({ id: recording.id, title: 'T' });
            this.onload?.();
        });
    }
    abort() { this.onabort?.(); }
}

// ---- a minimal Vue -------------------------------------------------------

const ref = (value) => ({ value });
globalThis.Vue = {
    ref,
    computed: (fn) => ({ get value() { return fn(); } }),
    nextTick: async () => {},
    markRaw: (x) => x,
};

const { useUpload } = await import('./upload.js');

const flush = async () => {
    for (let i = 0; i < 30; i++) await new Promise((resolve) => setTimeout(resolve, 0));
};

function makeComposable({ userId = '1', t = (key) => key } = {}) {
    const state = {
        uploadQueue: ref([]), currentlyProcessingFile: ref(null), processingProgress: ref(0), processingMessage: ref(''),
        isProcessingActive: ref(false), pollInterval: ref(null), progressPopupMinimized: ref(false),
        maxFileSizeMB: ref(250), chunkingEnabled: ref(false), chunkingMode: ref('size'), chunkingLimit: ref(20),
        maxConcurrentUploads: ref(3), recordings: ref([]), selectedRecording: ref(null), totalRecordings: ref(0),
        globalError: ref(null), selectedTagIds: ref([]), uploadLanguage: ref(''), uploadMinSpeakers: ref(''),
        uploadMaxSpeakers: ref(''), uploadHotwords: ref(''), uploadInitialPrompt: ref(''), uploadTranscriptionModel: ref(''),
        uploadPromptVariables: {}, transcriptionModelOptions: ref([]), useAsrEndpoint: ref(false),
        connectorSupportsDiarization: ref(false), asrLanguage: ref(''), asrMinSpeakers: ref(''), asrMaxSpeakers: ref(''),
        dragover: ref(false), availableTags: ref([]), uploadTagSearchFilter: ref(''), availableFolders: ref([]),
        selectedFolderId: ref(null), incognitoMode: ref(false), incognitoRecording: ref(null), incognitoProcessing: ref(false),
        videoRetentionEnabled: ref(false), keepAudioOnly: ref(false), maxAudioOnlyVideoSizeMB: ref(0),
        currentView: ref('upload'), showUploadModal: ref(false), uploadDisclaimer: ref(''), showUploadDisclaimerModal: ref(false),
        isRecording: ref(false),
    };
    const utils = {
        setGlobalError: vi.fn(), showToast: vi.fn(), formatFileSize: (n) => `${n} B`, onChatComplete: vi.fn(),
        t, currentUserId: () => userId,
    };
    return { state, utils, upload: useUpload(state, utils) };
}

const recordingItem = (overrides = {}) => ({
    file: new File([new Uint8Array(16)], 'recording-2026-11-20T10-00-00-000Z.webm', { type: 'audio/webm' }),
    notes: '', tags: [], asrOptions: {}, preserveOptions: true, status: 'ready', recordingId: null,
    clientId: 'client-1763600000000-abcdefg', error: null, willAutoSummarize: false,
    fromInProgressRecording: true, recordingSessionStartTime: '2026-11-20T10:00:00.000Z',
    ...overrides,
});

beforeEach(() => {
    store.clear();
    nextId = 1;
    Object.assign(server, { mode: 'ok', stored: [], sends: [], nextRecordingId: 100,
        quota: { used: 900, quota: 1000, file: 300 },
        existing: { id: 55, title: 'Board meeting', status: 'COMPLETED' } });
    sliced.on = false;
    globalThis.XMLHttpRequest = FakeXHR;
    Object.defineProperty(globalThis, 'navigator', {
        value: { onLine: true },
        configurable: true,
    });
    vi.clearAllMocks();
    confirmDialog.mockImplementation(async () => false);
    local.session = null;
    local.remembered = null;
});

afterEach(() => {
    delete globalThis.XMLHttpRequest;
});

describe('an incognito upload from the queue', () => {
    it('sends trim_start and trim_end when the range control drops part of the file', async () => {
        const { state, upload } = makeComposable();
        const sent = [];
        globalThis.fetch = vi.fn(async (url, opts) => {
            sent.push({ url, form: opts.body });
            return {
                ok: true,
                headers: { get: () => 'application/json' },
                json: async () => ({ transcription: 'kept', title: 'Incognito' }),
            };
        });
        state.uploadQueue.value.push({
            file: new File([new Uint8Array([1, 2, 3])], 'clip.wav', { type: 'audio/wav' }),
            status: 'queued',
            clientId: 'inc-1',
            duration: 6.2,
            trimOn: true,
            trimStart: 2,
            trimEnd: 5,
            asrOptions: {},
        });

        await upload.startIncognitoUpload();

        expect(sent).toHaveLength(1);
        expect(sent[0].url).toBe('/api/recordings/incognito');
        expect(sent[0].form.get('trim_start')).toBe('2');
        expect(sent[0].form.get('trim_end')).toBe('5');
        delete globalThis.fetch;
    });

    it('sends no range when the control still covers the whole file', async () => {
        const { state, upload } = makeComposable();
        const sent = [];
        globalThis.fetch = vi.fn(async (url, opts) => {
            sent.push(opts.body);
            return {
                ok: true,
                headers: { get: () => 'application/json' },
                json: async () => ({ transcription: 'whole' }),
            };
        });
        state.uploadQueue.value.push({
            file: new File([new Uint8Array([1])], 'clip.wav', { type: 'audio/wav' }),
            status: 'queued',
            clientId: 'inc-2',
            duration: 6.2,
            trimOn: true,
            trimStart: 0,
            trimEnd: 7,
            asrOptions: {},
        });

        await upload.startIncognitoUpload();

        expect(sent[0].get('trim_start')).toBeNull();
        expect(sent[0].get('trim_end')).toBeNull();
        delete globalThis.fetch;
    });
});

describe('a queued range the server would refuse (#699)', () => {
    it('starts no upload, keeps the files queued and names the file', async () => {
        const { state, utils, upload } = makeComposable();
        const sent = [];
        globalThis.fetch = vi.fn(async (url, opts) => { sent.push(url); return { ok: true, json: async () => ({}) }; });
        const queued = (name, trimStart, trimEnd) => ({
            file: new File([new Uint8Array([1, 2, 3])], name, { type: 'audio/wav' }),
            status: 'queued', clientId: `id-${name}`, duration: 6.2, asrOptions: {},
            trimOn: true, trimStart, trimEnd,
        });
        state.uploadQueue.value.push(queued('fine.wav', 1, 5), queued('bad.wav', 4, 2));

        upload.startUpload();
        await new Promise((resolve) => setTimeout(resolve, 0));

        expect(state.uploadQueue.value.map((item) => item.status)).toEqual(['queued', 'queued']);
        expect(server.sends).toHaveLength(0);
        expect(sent).toHaveLength(0);
        expect(utils.setGlobalError).toHaveBeenCalledWith('bad.wav: server.apiError.trim_invalid_range');
        expect(upload.queueTrimMessage(state.uploadQueue.value[1])).toBe('server.apiError.trim_invalid_range');
        expect(upload.queueTrimMessage(state.uploadQueue.value[0])).toBe('');
        delete globalThis.fetch;
    });

    it('sends nothing from incognito either', async () => {
        const { state, utils, upload } = makeComposable();
        state.incognitoMode.value = true;
        const sent = [];
        globalThis.fetch = vi.fn(async (url) => { sent.push(url); return { ok: true, json: async () => ({}) }; });
        state.uploadQueue.value.push({
            file: new File([new Uint8Array([1])], 'clip.wav', { type: 'audio/wav' }),
            status: 'queued', clientId: 'inc-3', duration: 6.5, asrOptions: {},
            trimOn: true, trimStart: 6, trimEnd: 7,
        });
        await upload.startIncognitoUpload();
        expect(sent).toHaveLength(0);
        expect(state.incognitoProcessing.value).toBe(false);
        expect(utils.setGlobalError).toHaveBeenCalledWith('clip.wav: server.apiError.trim_too_short');
        delete globalThis.fetch;
    });
});

describe('a recording whose upload failed (#650)', () => {
    it('is saved once with its ties, and its crash-recovery copy goes', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'network';
        const item = recordingItem({ serverSessionId: 'sess-1' });
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();

        expect(item.status).toBe('failed');
        expect(FailedUploads.storeFailedUpload).toHaveBeenCalledTimes(1);
        const [record] = store.values();
        expect(record).toMatchObject({
            clientId: item.clientId, fromRecorder: true, recordingSessionStartTime: '2026-11-20T10:00:00.000Z',
            serverSessionId: 'sess-1', ownerId: '1',
        });
        expect(item._failedUploadId).toBe(record.id);
        // The record holds the whole recording; the chunks saved while recording would be a second copy.
        expect(RecordingDB.clearRecordingSessionIfStartedAt).toHaveBeenCalledWith('2026-11-20T10:00:00.000Z');
        expect(server.stored).toHaveLength(0);
    });

    it('is uploaded once when the connection is back, and nothing is left to upload or offer at the next start', async () => {
        const first = makeComposable();
        server.mode = 'network';
        first.state.uploadQueue.value.push(recordingItem({ serverSessionId: 'sess-1' }));
        first.upload.startProcessingQueue();
        await flush();

        // The browser reports a connection: the record is sent again.
        server.mode = 'ok';
        await first.upload.resurfaceFailedUploads();
        await flush();
        expect(server.stored).toHaveLength(1);
        expect(server.sends.map((s) => s.fromRecorder)).toEqual(['true', 'true']);
        // The session opened when the recording started goes with it (#744)
        expect(server.sends.map((s) => s.recordingSessionId)).toEqual(['sess-1', 'sess-1']);
        expect(store.size).toBe(0);
        expect(RecordingDB.clearRecordingSessionIfStartedAt).toHaveBeenLastCalledWith('2026-11-20T10:00:00.000Z');
        expect(ServerSessions.discardSession).toHaveBeenCalledWith('sess-1');
        expect(first.state.uploadQueue.value.filter((i) => i.status !== 'failed')).toHaveLength(1);
        // Sent again after the connection came back: the app stays where it is.
        expect(first.state.currentView.value).toBe('upload');

        // The next two starts of the app: nothing to send.
        for (let start = 0; start < 2; start++) {
            const next = makeComposable();
            await next.upload.resurfaceFailedUploads();
            await flush();
            expect(next.state.uploadQueue.value).toHaveLength(0);
            expect(await next.upload.pendingUploadCovers({ startTime: '2026-11-20T10:00:00.000Z' })).toBe(false);
        }
        expect(server.sends).toHaveLength(2);
        expect(server.stored).toHaveLength(1);
    });

    it('is not sent twice when the page loads and the browser reports a connection at once', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'network';
        state.uploadQueue.value.push(recordingItem());
        upload.startProcessingQueue();
        await flush();
        server.mode = 'hang';
        await Promise.all([upload.resurfaceFailedUploads(), upload.resurfaceFailedUploads()]);
        await flush();
        await upload.resurfaceFailedUploads();
        await flush();
        expect(server.sends).toHaveLength(2); // the failed one and one retry, in flight
        expect(state.uploadQueue.value).toHaveLength(1);
        expect(state.uploadQueue.value[0].status).toBe('uploading');
    });

    it('is stored once by the server when the first request arrived but its answer was lost', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'timeout';
        state.uploadQueue.value.push(recordingItem());
        upload.startProcessingQueue();
        await flush();
        expect(server.stored).toHaveLength(1);
        expect(store.size).toBe(1);

        server.mode = 'ok';
        await upload.resurfaceFailedUploads();
        await flush();
        // The same client_upload_id: the server answers with the recording it already has.
        expect(server.sends.map((s) => s.clientId)).toEqual([server.stored[0].clientId, server.stored[0].clientId]);
        expect(server.stored).toHaveLength(1);
        expect(store.size).toBe(0);
        expect(state.recordings.value.map((r) => r.id)).toEqual([server.stored[0].id]);
    });

    it('marks an upload of a file from disk as not recorded here and stores nothing for it', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'network';
        state.uploadQueue.value.push(recordingItem({ fromInProgressRecording: false, recordingSessionStartTime: null }));
        upload.startProcessingQueue();
        await flush();
        expect(FailedUploads.storeFailedUpload).not.toHaveBeenCalled();
        expect(server.sends[0].fromRecorder).toBeNull();
        expect(server.sends[0].recordingSessionId).toBeNull();
    });
});

describe('copies of another account (#650)', () => {
    const seed = (ownerId) => FailedUploads.storeFailedUpload({
        file: new File([new Uint8Array(4)], 'recording-a.webm', { type: 'audio/webm' }),
        clientId: `client-${ownerId}-1234567`, fromRecorder: true, ownerId, source: 'offline',
    });

    it('are deleted when another account signs in, with a notice and no question, and never uploaded', async () => {
        await seed('2');
        await seed('2');
        await seed('1');
        const { upload, utils } = makeComposable({ userId: '1' });
        await upload.resurfaceFailedUploads();
        await flush();
        expect(server.sends.map((s) => s.clientId)).toEqual(['client-1-1234567']);
        // Made offline: no server session to send (#744)
        expect(server.sends[0].fromRecorder).toBe('true');
        expect(server.sends[0].recordingSessionId).toBeNull();
        expect(confirmDialog).not.toHaveBeenCalled();
        await flush();
        expect(utils.showToast).toHaveBeenCalledWith('upload.otherAccountCopiesDeleted', 'fa-trash', 8000);
        expect([...store.values()].filter((r) => r.ownerId === '2')).toHaveLength(0);
    });

    it('include the crash-recovery copy and the remembered server session of that account', async () => {
        await seed('2');
        local.session = { startTime: 'T2', ownerId: '2', chunks: [1] };
        local.remembered = { session_id: 's2', owner_id: '2' };
        const { upload, utils } = makeComposable({ userId: '1' });
        expect(await upload.removeOtherAccountsCopies()).toBe(3);
        await flush();
        expect(local.session).toBeNull();
        expect(local.remembered).toBeNull();
        expect(store.size).toBe(0);
        expect(utils.showToast).toHaveBeenCalledTimes(1);
        expect(utils.showToast.mock.calls[0][0]).toBe('upload.otherAccountCopiesDeleted');
        // Nothing left: no second notice.
        expect(await upload.removeOtherAccountsCopies()).toBe(0);
        await flush();
        expect(utils.showToast).toHaveBeenCalledTimes(1);
    });

    it('says "1 recording" for one', async () => {
        await seed('2');
        const { upload, utils } = makeComposable({ userId: '1' });
        expect(await upload.removeOtherAccountsCopies()).toBe(1);
        await flush();
        expect(utils.showToast).toHaveBeenCalledWith('upload.otherAccountCopiesDeletedOne', 'fa-trash', 8000);
    });

    it('leave this account\'s copies and those of an earlier release alone', async () => {
        await seed('1');
        await FailedUploads.storeFailedUpload({ file: new File([new Uint8Array(4)], 'old.webm'), clientId: 'client-old-1234567' });
        local.session = { startTime: 'T1', ownerId: '1', chunks: [1] };
        local.remembered = { session_id: 's0' };  // no owner: an earlier release
        const { upload, utils } = makeComposable({ userId: '1' });
        expect(await upload.removeOtherAccountsCopies()).toBe(0);
        expect(store.size).toBe(2);
        expect(local.session).not.toBeNull();
        expect(local.remembered).not.toBeNull();
        expect(utils.showToast).not.toHaveBeenCalled();
        // Without a known account nothing is deleted.
        await seed('9');
        expect(await makeComposable({ userId: '' }).upload.removeOtherAccountsCopies()).toBe(0);
        expect(store.size).toBe(3);
    });

    it('are uploaded by the account they belong to, and a record of an earlier release by anyone', async () => {
        await seed('2');
        await FailedUploads.storeFailedUpload({ file: new File([new Uint8Array(4)], 'old.webm'), clientId: 'client-old-1234567' });
        const { upload } = makeComposable({ userId: '2' });
        await upload.resurfaceFailedUploads();
        await flush();
        expect(server.sends.map((s) => s.clientId).sort()).toEqual(['client-2-1234567', 'client-old-1234567']);
        expect(store.size).toBe(0);
    });

    it('do not hide this account\'s copy from the recovery check, nor cover another account\'s', async () => {
        await FailedUploads.storeFailedUpload({ file: new File([1], 'a.webm'), clientId: 'client-a-1234567', recordingSessionStartTime: 'T', ownerId: '1' });
        expect(await makeComposable({ userId: '1' }).upload.pendingUploadCovers({ startTime: 'T' })).toBe(true);
        expect(await makeComposable({ userId: '2' }).upload.pendingUploadCovers({ startTime: 'T' })).toBe(false);
    });
});


describe('a recording refused because the storage is full (#744)', () => {
    const seedRecord = (overrides = {}) => FailedUploads.storeFailedUpload({
        file: new File([new Uint8Array(16)], 'recording-b.webm', { type: 'audio/webm' }),
        clientId: 'client-quota-1', fromRecorder: true, ownerId: '1', ...overrides,
    }).then((id) => { Object.assign(store.get(id), overrides); return id; });

    it('is saved until there is room: not a retry, no hand-off, no reconnect toast', async () => {
        const said = [];
        const { state, utils, upload } = makeComposable({
            t: (key, params) => { said.push({ key, params }); return key; },
        });
        server.mode = 'quota';
        const item = recordingItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();

        expect(item.status).toBe('failed');
        expect(item.quotaBlocked).toEqual({ used: 900, quota: 1000, file: 300 });
        expect(item.error).toBe('storageQuota.recordingUploadBlocked');
        // 900 + 300 - 1000: 200 to free
        expect(said.find((s) => s.key === 'storageQuota.recordingUploadBlocked').params)
            .toEqual({ used: '900 B', quota: '1000 B', file: '300 B', needed: '200 B' });
        const [record] = store.values();
        expect(record).toMatchObject({ reason: 'storage_quota', quota: { used: 900, quota: 1000, file: 300 }, retryCount: 0 });
        expect(FailedUploads.updateRetryCount).not.toHaveBeenCalled();
        expect(FailedUploads.triggerLocalDownload).not.toHaveBeenCalled();
        expect(utils.showToast).not.toHaveBeenCalledWith('toasts.uploadFailedWillRetry', expect.anything());
        expect(utils.setGlobalError).toHaveBeenCalledWith('storageQuota.recordingUploadBlocked');
    });

    it('asks to free at least the file when the quota is smaller than the file', async () => {
        const said = [];
        const { state, upload } = makeComposable({
            t: (key, params) => { said.push({ key, params }); return key; },
        });
        server.mode = 'quota';
        server.quota = { used: 0, quota: 100, file: 300 };
        state.uploadQueue.value.push(recordingItem());
        upload.startProcessingQueue();
        await flush();
        expect(said.find((s) => s.key === 'storageQuota.recordingUploadBlocked').params.needed).toBe('300 B');
    });

    it('stays saved when it is refused again after a reload, whatever its retry count', async () => {
        const id = await seedRecord({ reason: 'storage_quota', quota: { used: 1, quota: 1, file: 1 }, retryCount: 3 });
        const { state, upload } = makeComposable();
        server.mode = 'quota';
        await upload.resurfaceFailedUploads();
        await flush();

        expect(server.sends).toHaveLength(1);
        expect(FailedUploads.markQuotaBlocked).toHaveBeenCalledWith(id, { used: 900, quota: 1000, file: 300 }, expect.any(String));
        expect(FailedUploads.updateRetryCount).not.toHaveBeenCalled();
        expect(FailedUploads.triggerLocalDownload).not.toHaveBeenCalled();
        expect(store.get(id)).toMatchObject({ retryCount: 3, reason: 'storage_quota', quota: { used: 900, quota: 1000, file: 300 } });
        expect(state.uploadQueue.value[0].quotaBlocked).toEqual({ used: 900, quota: 1000, file: 300 });
    });

    it('is sent again after recordings were deleted, and goes once it is uploaded', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'quota';
        const item = recordingItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();
        // Saved by an earlier page and not in this queue
        const other = await seedRecord({ clientId: 'client-quota-2', reason: 'storage_quota', quota: { used: 1, quota: 1, file: 1 } });
        // A record that failed for the network is not sent by a delete
        await seedRecord({ clientId: 'client-net-1', retryCount: 1 });

        server.mode = 'ok';
        expect(await upload.retryQuotaBlockedUploads()).toBe(2);
        await flush();

        expect(server.stored.map((r) => r.clientId).sort()).toEqual([item.clientId, 'client-quota-2'].sort());
        expect(item.status).toBe('pending');
        expect(item.quotaBlocked).toBeNull();
        expect(store.has(item._failedUploadId)).toBe(false);
        expect(store.has(other)).toBe(false);
        expect([...store.values()].map((r) => r.clientId)).toEqual(['client-net-1']);
    });

    it('shows the new numbers when it still does not fit after a delete', async () => {
        const said = [];
        const { state, upload } = makeComposable({
            t: (key, params) => { said.push({ key, params }); return key; },
        });
        server.mode = 'quota';
        const item = recordingItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();
        server.quota = { used: 800, quota: 1000, file: 300 };
        await upload.retryQuotaBlockedUploads();
        await flush();
        expect(item.status).toBe('failed');
        expect(item.quotaBlocked).toEqual({ used: 800, quota: 1000, file: 300 });
        const last = said.filter((s) => s.key === 'storageQuota.recordingUploadBlocked').pop();
        expect(last.params.needed).toBe('100 B');
        expect(store.get(item._failedUploadId).quota).toEqual({ used: 800, quota: 1000, file: 300 });
    });

    it('Upload again sends it now', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'quota';
        const item = recordingItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();
        server.mode = 'ok';
        expect(upload.uploadQuotaBlockedAgain(item.clientId)).toBe(true);
        await flush();
        expect(server.stored).toHaveLength(1);
        expect(store.size).toBe(0);
    });

    it('Save to Downloads removes the record once the download was triggered', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'quota';
        const item = recordingItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();
        const recordId = item._failedUploadId;

        FailedUploads.triggerLocalDownload.mockReturnValueOnce(false);
        expect(await upload.saveQuotaBlockedToDownloads(item.clientId)).toBe(false);
        expect(store.has(recordId)).toBe(true);
        expect(state.uploadQueue.value).toContain(item);

        expect(await upload.saveQuotaBlockedToDownloads(item.clientId)).toBe(true);
        expect(FailedUploads.triggerLocalDownload).toHaveBeenLastCalledWith(item.file, item.file.name);
        expect(store.has(recordId)).toBe(false);
        expect(state.uploadQueue.value).not.toContain(item);
    });

    it('a network failure still counts retries and goes to Downloads at the cap', async () => {
        const id = await seedRecord({ clientId: 'client-net-2', retryCount: 2 });
        const { upload, utils } = makeComposable();
        server.mode = 'network';
        await upload.resurfaceFailedUploads();
        await flush();
        expect(FailedUploads.updateRetryCount).toHaveBeenCalledWith(id, 3, expect.any(String));
        expect(FailedUploads.markQuotaBlocked).not.toHaveBeenCalled();
        expect(FailedUploads.triggerLocalDownload).toHaveBeenCalledTimes(1);
        expect(store.has(id)).toBe(false);
        expect(utils.showToast).toHaveBeenCalledWith('toasts.uploadRetriesExhaustedDownloaded', 'fa-file-download');
    });

    it('a recording refused for storage that then fails for the network counts retries again', async () => {
        const id = await seedRecord({ clientId: 'client-q-net', reason: 'storage_quota', quota: { used: 1, quota: 1, file: 1 } });
        const { upload } = makeComposable();
        server.mode = 'network';
        await upload.resurfaceFailedUploads();
        await flush();
        expect(FailedUploads.updateRetryCount).toHaveBeenCalledWith(id, 1, expect.any(String));
        expect(store.get(id)).toMatchObject({ retryCount: 1, reason: null });
    });
});

describe('a file the user already has (replay_duplicate_uploads)', () => {
    const fileItem = (overrides = {}) => recordingItem({
        file: new File([new Uint8Array(16)], 'board.mp3', { type: 'audio/mpeg' }),
        fromInProgressRecording: false, recordingSessionStartTime: null, ...overrides,
    });

    it('turns the row into the earlier recording and keeps the file for a copy', async () => {
        const { state, utils, upload } = makeComposable();
        state.recordings.value = [{ id: 55, title: 'Board meeting' }, { id: 54, title: 'Other' }];
        state.totalRecordings.value = 2;
        server.mode = 'replay';
        const item = fileItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();

        expect(item.duplicateReplay).toBe(true);
        expect(item.status).toBe('completed');
        expect(item.recordingId).toBe(55);
        expect(item.displayName).toBe('Board meeting');
        expect(item.file.name).toBe('board.mp3');
        expect(item.duplicateWarning).toBeUndefined();
        // Nothing new in the list, and the count is the one before
        expect(state.recordings.value.map((r) => r.id)).toEqual([55, 54]);
        expect(state.totalRecordings.value).toBe(2);
        expect(utils.showToast).toHaveBeenCalledWith('progressQueue.alreadyUploaded', 'fa-clone');
        expect(store.size).toBe(0);
    });

    it('does not put an earlier recording that is not on the loaded page at the top of the list', async () => {
        const { state, upload } = makeComposable();
        state.recordings.value = [{ id: 54, title: 'Other' }];
        state.totalRecordings.value = 9;
        server.mode = 'replay';
        state.uploadQueue.value.push(fileItem());
        upload.startProcessingQueue();
        await flush();
        expect(state.recordings.value.map((r) => r.id)).toEqual([54]);
        expect(state.totalRecordings.value).toBe(9);
    });

    it('leaves a recording that is still in work to its job', async () => {
        const { state, upload } = makeComposable();
        server.mode = 'replay';
        server.existing = { id: 55, title: 'Board meeting', status: 'PROCESSING' };
        const item = fileItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();
        expect(item.duplicateReplay).toBe(true);
        expect(item.status).toBe('pending');
        expect(item.recordingId).toBe(55);
    });

    it('Upload as a new copy sends the same file again with allow_duplicate and stores a second recording', async () => {
        const { state, upload } = makeComposable();
        state.recordings.value = [{ id: 55, title: 'Board meeting' }];
        state.totalRecordings.value = 1;
        server.mode = 'replay';
        const item = fileItem();
        const file = item.file;
        const firstClientId = item.clientId;
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();
        expect(server.sends).toHaveLength(1);
        expect(server.sends[0].allowDuplicate).toBeNull();

        expect(upload.uploadAsNewCopy(firstClientId)).toBe(true);
        await flush();
        expect(server.sends).toHaveLength(2);
        expect(server.sends[1].allowDuplicate).toBe('true');
        // A new upload for the server, not a retry of the first one
        expect(server.sends[1].clientId).not.toBe(firstClientId);
        expect(item.clientId).toBe(server.sends[1].clientId);
        expect(item.file).toBe(file);
        expect(item.duplicateReplay).toBe(false);
        expect(item.recordingId).toBe(100);
        expect(item.status).toBe('pending');
        expect(state.recordings.value.map((r) => r.id)).toEqual([100, 55]);
        expect(state.totalRecordings.value).toBe(2);
        // The button is for a replayed row only
        expect(upload.uploadAsNewCopy(item.clientId)).toBe(false);
        expect(server.sends).toHaveLength(2);
    });

    it('does nothing for a row that was not answered as a duplicate', async () => {
        const { state, upload } = makeComposable();
        const item = fileItem();
        state.uploadQueue.value.push(item);
        upload.startProcessingQueue();
        await flush();
        expect(item.duplicateReplay).toBeUndefined();
        expect(upload.uploadAsNewCopy(item.clientId)).toBe(false);
        expect(server.sends).toHaveLength(1);
    });

    describe('sent in slices', () => {
        const placeholder = { id: 200, title: 'board.mp3', status: 'STITCHING' };
        const existing = { id: 55, title: 'Board meeting', status: 'COMPLETED' };

        beforeEach(() => {
            sliced.on = true;
            SlicedUpload.uploadFileInSlices.mockImplementation(async (file, form, options) => {
                options.onSession('sess-9');
                return { ...placeholder };
            });
            globalThis.fetch = vi.fn(async (url) => ({
                ok: url === '/api/recordings/55', status: url === '/api/recordings/55' ? 200 : 404,
                json: async () => ({ ...existing }),
            }));
        });
        afterEach(() => { delete globalThis.fetch; });

        it('follows the upload from its placeholder to the earlier recording, without a request for the placeholder', async () => {
            let settle;
            SlicedUpload.followSlicedUpload.mockImplementation(() => new Promise((resolve) => { settle = resolve; }));
            const { state, upload } = makeComposable();
            state.totalRecordings.value = 1;
            state.recordings.value = [{ ...existing }];
            const item = fileItem();
            state.uploadQueue.value.push(item);
            upload.startProcessingQueue();
            await flush();

            // The answer of the finalize: a placeholder at the top of the list
            expect(item.recordingId).toBe(200);
            expect(state.recordings.value.map((r) => r.id)).toEqual([200, 55]);
            expect(state.totalRecordings.value).toBe(2);
            expect(SlicedUpload.followSlicedUpload).toHaveBeenCalledWith('sess-9', expect.any(Object));
            state.selectedRecording.value = state.recordings.value[0];

            // The server found the earlier recording and removed the placeholder
            settle(55);
            await flush();
            expect(item.recordingId).toBe(55);
            expect(item.duplicateReplay).toBe(true);
            expect(item.status).toBe('completed');
            expect(item.displayName).toBe('Board meeting');
            expect(state.recordings.value.map((r) => r.id)).toEqual([55]);
            expect(state.totalRecordings.value).toBe(1);
            expect(state.selectedRecording.value.id).toBe(55);
            expect(globalThis.fetch.mock.calls.map((call) => call[0])).toEqual(['/api/recordings/55']);
        });

        it('changes nothing when the upload was stored in its placeholder', async () => {
            SlicedUpload.followSlicedUpload.mockResolvedValue(200);
            const { state, upload } = makeComposable();
            const item = fileItem();
            state.uploadQueue.value.push(item);
            upload.startProcessingQueue();
            await flush();
            expect(item.recordingId).toBe(200);
            expect(item.duplicateReplay).toBeUndefined();
            expect(item.status).toBe('pending');
            expect(state.recordings.value.map((r) => r.id)).toEqual([200]);
            expect(globalThis.fetch).not.toHaveBeenCalled();
        });

        it('changes nothing when the session failed or could not be followed', async () => {
            SlicedUpload.followSlicedUpload.mockResolvedValue(null);
            const { state, upload } = makeComposable();
            const item = fileItem();
            state.uploadQueue.value.push(item);
            upload.startProcessingQueue();
            await flush();
            expect(item.recordingId).toBe(200);
            expect(item.duplicateReplay).toBeUndefined();
            expect(state.recordings.value.map((r) => r.id)).toEqual([200]);
        });
    });
});

describe('a sliced join whose parts finish in background jobs', () => {
    const fileItem = (name, index, overrides = {}) => recordingItem({
        file: new File([new Uint8Array(16)], name, { type: 'audio/mpeg' }),
        fromInProgressRecording: false, recordingSessionStartTime: null,
        clientId: `client-join-${index}`,
        join: { group: 'group-abcdefgh', index, count: 2, title: 'Combined' },
        displayName: `${name} · ${index + 1}/2`,
        ...overrides,
    });
    const joinPending = (index, received = 0, total = 2) => ({
        join_pending: true, join_group: 'group-abcdefgh', join_index: index,
        received, total,
    });

    beforeEach(() => {
        sliced.on = true;
        SlicedUpload.followJoinGroup.mockReset();
        SlicedUpload.uploadFileInSlices.mockReset();
        delete globalThis.fetch;
    });

    it('polls the group off the upload slots and collapses its rows once joined', async () => {
        let resolveGroup;
        let pollArgs;
        SlicedUpload.followJoinGroup.mockImplementation((group, options) => {
            pollArgs = { group, options };
            return new Promise((resolve) => { resolveGroup = resolve; });
        });
        SlicedUpload.uploadFileInSlices.mockImplementation(async (file, form) =>
            joinPending(Number(form.get('join_index')), 0, 2));

        const { state, upload } = makeComposable();
        state.recordings.value = [{ id: 9, title: 'Existing' }];
        state.totalRecordings.value = 1;
        const first = fileItem('part1.mp3', 0);
        const second = fileItem('part2.mp3', 1);
        state.uploadQueue.value.push(first, second);

        upload.startProcessingQueue();
        await flush();

        expect(SlicedUpload.followJoinGroup).toHaveBeenCalledTimes(1);
        expect(pollArgs.group).toBe('group-abcdefgh');
        expect([first.status, second.status]).toEqual(['pending', 'pending']);
        expect([first.joinWaiting, second.joinWaiting]).toEqual([
            { received: 0, total: 2 }, { received: 0, total: 2 },
        ]);
        // The group poll does not hold an upload slot.
        expect(state.isProcessingActive.value).toBe(false);

        pollArgs.options.onUpdate({ state: 'pending', received: 1, total: 2 });
        expect(first.joinWaiting).toEqual({ received: 1, total: 2 });
        expect(second.joinWaiting).toEqual({ received: 1, total: 2 });

        resolveGroup({
            state: 'joined', recording_id: 42, received: 2, total: 2,
            recording: { id: 42, title: 'Combined meeting', status: 'QUEUED' },
        });
        await flush();

        expect(state.uploadQueue.value).toEqual([first]);
        expect(first.recordingId).toBe(42);
        expect(first.displayName).toBe('Combined meeting');
        expect(first.status).toBe('pending');
        expect(first.progress).toBe(100);
        expect(first.joinWaiting).toBeNull();
        expect(state.recordings.value.map((r) => r.id)).toEqual([42, 9]);
        expect(state.totalRecordings.value).toBe(2);
    });

    it('marks the pending rows failed and discards the group when the join fails', async () => {
        let resolveGroup;
        SlicedUpload.followJoinGroup.mockImplementation(() => new Promise((resolve) => { resolveGroup = resolve; }));
        SlicedUpload.uploadFileInSlices.mockImplementation(async (file, form) =>
            joinPending(Number(form.get('join_index')), 0, 2));
        const deleted = [];
        globalThis.fetch = vi.fn(async (url, opts) => {
            deleted.push({ url, opts });
            return { ok: true, status: 200, json: async () => ({ success: true, removed: 2 }) };
        });

        const { state, utils, upload } = makeComposable();
        const first = fileItem('part1.mp3', 0);
        const second = fileItem('part2.mp3', 1);
        state.uploadQueue.value.push(first, second);
        upload.startProcessingQueue();
        await flush();

        resolveGroup({ state: 'failed', received: 1, total: 2, error: 'Reassembled 0 bytes from 0 slices' });
        await flush();

        expect([first.status, second.status]).toEqual(['failed', 'failed']);
        expect([first.error, second.error]).toEqual([
            'Reassembled 0 bytes from 0 slices', 'Reassembled 0 bytes from 0 slices',
        ]);
        expect(first.joinWaiting).toBeNull();
        expect(second.joinWaiting).toBeNull();
        expect(utils.setGlobalError).toHaveBeenCalledWith('Reassembled 0 bytes from 0 slices');
        expect(state.recordings.value).toEqual([]);
        expect(deleted).toHaveLength(1);
        expect(deleted[0].url).toBe('/upload/join/group-abcdefgh');
        expect(deleted[0].opts.method).toBe('DELETE');
    });

    it('ignores a joined answer when its group was canceled and removed meanwhile', async () => {
        let resolveGroup;
        let pollArgs;
        SlicedUpload.followJoinGroup.mockImplementation((group, options) => {
            pollArgs = { group, options };
            return new Promise((resolve) => { resolveGroup = resolve; });
        });
        SlicedUpload.uploadFileInSlices.mockImplementation((file, form, options) => {
            if (file.name === 'part1.mp3') return Promise.resolve(joinPending(0, 0, 2));
            return new Promise((resolve, reject) => {
                options.onXhr({ abort: () => reject(new Error('Upload canceled')) });
            });
        });
        const deleted = [];
        globalThis.fetch = vi.fn(async (url, opts) => {
            deleted.push({ url, opts });
            return { ok: true, status: 200, json: async () => ({ success: true, removed: 1 }) };
        });

        const { state, upload } = makeComposable();
        const first = fileItem('part1.mp3', 0);
        const second = fileItem('part2.mp3', 1);
        state.uploadQueue.value.push(first, second);
        upload.startProcessingQueue();
        await flush();
        expect(second.status).toBe('uploading');
        expect(state.uploadQueue.value).toContain(first);

        expect(await upload.cancelUpload(second.clientId)).toMatchObject({ ok: true, action: 'abort' });
        expect(state.uploadQueue.value).toEqual([]);
        expect(pollArgs.options.isCanceled()).toBe(true);

        resolveGroup({ state: 'joined', recording_id: 99, recording: { id: 99, title: 'Late' } });
        await flush();

        expect(state.recordings.value).toEqual([]);
        expect(state.totalRecordings.value).toBe(0);
    });

    it('leaves the ordinary synchronous join path without a group poll', async () => {
        sliced.on = false;
        delete globalThis.fetch;
        globalThis.XMLHttpRequest = class {
            constructor() { this.upload = {}; this.headers = {}; }
            open(method, url) { this.url = url; }
            setRequestHeader(key, value) { this.headers[key] = value; }
            getResponseHeader() { return 'application/json'; }
            send(form) {
                const index = Number(form.get('join_index'));
                queueMicrotask(() => {
                    this.upload.onload?.();
                    this.status = 202;
                    this.responseText = JSON.stringify(index === 0
                        ? joinPending(0, 1, 2)
                        : { id: 77, title: 'Joined sync', joined_parts: 2 });
                    this.onload?.();
                });
            }
            abort() {}
        };

        const { state, upload } = makeComposable();
        const first = fileItem('part1.mp3', 0);
        const second = fileItem('part2.mp3', 1);
        state.uploadQueue.value.push(first, second);
        upload.startProcessingQueue();
        await flush();

        expect(SlicedUpload.followJoinGroup).not.toHaveBeenCalled();
        expect(state.uploadQueue.value).toHaveLength(1);
        expect(state.uploadQueue.value[0].recordingId).toBe(77);
        expect(state.uploadQueue.value[0].displayName).toBe('Joined sync');
        expect(state.recordings.value.map((r) => r.id)).toEqual([77]);
        expect(state.totalRecordings.value).toBe(1);
    });
});
