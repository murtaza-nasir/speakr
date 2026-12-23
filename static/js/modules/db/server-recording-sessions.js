/**
 * Client wrapper around the server-side recording-session API (#287 c/d).
 *
 * Pairs with src/api/recording_sessions.py on the backend. While the user
 * is recording in-browser, every MediaRecorder chunk is POSTed to
 * /upload/session/{id}/chunks/{N}. On Stop + Upload, the client calls
 * /finalize and the backend stitch worker assembles the file via
 * ffmpeg concat demux.
 *
 * This module owns:
 *   - Session lifecycle: createSession, finalizeSession, abortSession,
 *     getSessionStatus.
 *   - The retry queue: chunks that fail to POST are pushed onto an
 *     in-memory queue and re-tried with exponential backoff. While the
 *     queue is non-empty, callers can read `getSyncBacklog()` to drive
 *     a "X chunks waiting to sync" banner.
 *   - CSRF: every POST/DELETE attaches the page's meta csrf-token.
 *
 * Feature-flagged off by default; the audio composable checks
 * `state.serverRecordingChunksEnabled` before opening a session.
 */

const SESSION_BASE = '/upload/session';

const PENDING_KEY = 'speakr.serverRecordingSession';

/** Read the CSRF token written into the page by Flask-WTF. */
function csrfToken() {
    const el = document.querySelector('meta[name="csrf-token"]');
    return el ? el.getAttribute('content') : '';
}

/** Persist the active session id so we can resume after refresh. */
function rememberActiveSession(sessionId, mimeType) {
    let ownerId = null;
    try {
        const el = typeof document !== 'undefined' && document.getElementById ? document.getElementById('app') : null;
        ownerId = (el && el.dataset && el.dataset.currentUserId) || null;
    } catch (_) { ownerId = null; }
    try {
        localStorage.setItem(PENDING_KEY, JSON.stringify({
            session_id: sessionId,
            mime_type: mimeType,
            // The account that opened it; another account signing in on
            // this browser forgets the pointer (#650).
            owner_id: ownerId,
            stamped_at: Date.now(),
        }));
    } catch (_) { /* private mode: best-effort */ }
}

export function forgetActiveSession() {
    try { localStorage.removeItem(PENDING_KEY); } catch (_) { /* ignore */ }
}

export function getRememberedSession() {
    try {
        const raw = localStorage.getItem(PENDING_KEY);
        if (!raw) return null;
        const parsed = JSON.parse(raw);
        if (!parsed || !parsed.session_id) return null;
        return parsed;
    } catch (_) {
        return null;
    }
}

/**
 * POST /upload/session  →  { session_id, expires_at, max_chunk_bytes, ... }
 */
// The messages below reach the user (setGlobalError). Guarded: tests and
// early page code run without i18n.js.
const t = (key, params, fallback) => (typeof window !== 'undefined' && window.i18n ? window.i18n.t(key, params) : fallback);

export async function createSession(mimeType = 'audio/webm') {
    const resp = await fetch(SESSION_BASE, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrfToken(),
        },
        credentials: 'same-origin',
        body: JSON.stringify({ mime_type: mimeType }),
    });
    if (!resp.ok) {
        const body = await safeJson(resp);
        const err = new Error(body?.error || t('errors.recordingSessionOpenFailed', { status: resp.status }, `Could not open recording session (HTTP ${resp.status})`));
        err.status = resp.status;
        err.body = body;
        throw err;
    }
    const data = await resp.json();
    rememberActiveSession(data.session_id, data.mime_type);
    return data;
}

/**
 * POST /upload/session/{id}/chunks/{N} with the raw blob body.
 * Returns true on 204, throws otherwise.
 */
export async function uploadChunk(sessionId, chunkIndex, blob) {
    const resp = await fetch(`${SESSION_BASE}/${encodeURIComponent(sessionId)}/chunks/${chunkIndex}`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/octet-stream',
            'X-CSRFToken': csrfToken(),
        },
        credentials: 'same-origin',
        body: blob,
    });
    if (resp.status === 204) return { ok: true };
    if (resp.status === 409) {
        // Out of order; the body tells us the expected index so we can
        // resync. The caller decides whether to back off and replay.
        const body = await safeJson(resp);
        const err = new Error(body?.error || 'Chunk out of order');
        err.status = 409;
        err.expectedChunkIndex = body?.expected_chunk_index;
        err.body = body;
        throw err;
    }
    const body = await safeJson(resp);
    const err = new Error(body?.error || t('errors.recordingChunkFailed', { status: resp.status }, `Chunk POST failed (HTTP ${resp.status})`));
    err.status = resp.status;
    err.body = body;
    throw err;
}

/**
 * After a reload: send the parts of the recording that are still in this
 * browser and not on the server. The session had ended, or the server could
 * not be reached, when they were recorded.
 *
 * `local` is the crash-recovery copy (recording-persistence.js). Its chunk
 * `index` counts from 0; serverStartIndex is the number the first of them has
 * on the server. Only parts that follow the last one on the server without a
 * gap are sent. Throws when a part cannot be sent; the copy is not changed.
 * Returns the number of parts on the server and the bytes added.
 */
export async function sendWaitingParts(sessionId, local, chunkCount) {
    let count = chunkCount || 0;
    let bytes = 0;
    if (!local || local.serverSessionId !== sessionId || !Array.isArray(local.chunks)) return { chunkCount: count, bytes };
    const first = local.serverStartIndex || 1;
    for (const chunk of [...local.chunks].sort((a, b) => a.index - b.index)) {
        const number = first + chunk.index;
        if (number !== count + 1) continue;
        await uploadChunk(sessionId, number, new Blob([chunk.data], { type: local.mimeType || 'audio/webm' }));
        count = number;
        bytes += chunk.size || 0;
    }
    return { chunkCount: count, bytes };
}

/**
 * GET /upload/session/{id}  →  status payload from the server.
 */
export async function getSessionStatus(sessionId) {
    const resp = await fetch(`${SESSION_BASE}/${encodeURIComponent(sessionId)}`, {
        method: 'GET',
        credentials: 'same-origin',
        headers: { 'X-CSRFToken': csrfToken() },
    });
    if (resp.status === 404) return null;
    if (!resp.ok) {
        const body = await safeJson(resp);
        throw new Error(body?.error || t('errors.recordingSessionStatusFailed', { status: resp.status }, `Could not read session status (HTTP ${resp.status})`));
    }
    return resp.json();
}

/**
 * POST /upload/session/{id}/finalize with the user's metadata.
 * Returns { recording_id, status } from the backend.
 */
export async function finalizeSession(sessionId, metadata = {}) {
    const resp = await fetch(`${SESSION_BASE}/${encodeURIComponent(sessionId)}/finalize`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrfToken(),
        },
        credentials: 'same-origin',
        body: JSON.stringify(metadata || {}),
    });
    const body = await safeJson(resp);
    if (resp.status === 202) {
        forgetActiveSession();
        return body;
    }
    const err = new Error(body?.error || t('errors.recordingFinalizeFailed', { status: resp.status }, `Finalize failed (HTTP ${resp.status})`));
    err.status = resp.status;
    err.body = body;
    throw err;
}

/**
 * DELETE /upload/session/{id} to abort. 204 on success, 404 if gone.
 */
export async function abortSession(sessionId) {
    const resp = await fetch(`${SESSION_BASE}/${encodeURIComponent(sessionId)}`, {
        method: 'DELETE',
        credentials: 'same-origin',
        headers: { 'X-CSRFToken': csrfToken() },
    });
    forgetActiveSession();
    if (resp.status === 204 || resp.status === 404) return { ok: true };
    const body = await safeJson(resp);
    throw new Error(body?.error || t('errors.recordingAbortFailed', { status: resp.status }, `Abort failed (HTTP ${resp.status})`));
}

/**
 * Remove a session whose recording reached the server another way: in one
 * piece through POST /upload after finalize failed, offline at Stop (#650).
 * DELETE as abortSession, but the remembered pointer is forgotten only when
 * it still names this session: the upload may finish while the next
 * recording, with a session of its own, is under way.
 */
export async function discardSession(sessionId) {
    if (!sessionId) return { ok: true };
    const remembered = getRememberedSession();
    const resp = await fetch(`${SESSION_BASE}/${encodeURIComponent(sessionId)}`, {
        method: 'DELETE',
        credentials: 'same-origin',
        headers: { 'X-CSRFToken': csrfToken() },
    });
    if (resp.status === 204 || resp.status === 404) {
        if (remembered && remembered.session_id === sessionId) forgetActiveSession();
        return { ok: true };
    }
    const body = await safeJson(resp);
    throw new Error(body?.error || t('errors.recordingAbortFailed', { status: resp.status }, `Abort failed (HTTP ${resp.status})`));
}

async function safeJson(resp) {
    try { return await resp.json(); } catch (_) { return null; }
}


/**
 * createUploader(sessionId, opts)
 *
 * Returns a queue helper that callers (audio composable's
 * MediaRecorder.ondataavailable) push blobs into. Chunks POST in order;
 * failures retry with exponential backoff (1s, 2s, 4s, 8s, 16s, then every
 * 30s) and the queue blocks subsequent chunks until the head succeeds,
 * which keeps the order on the server. A chunk is never skipped: a recording
 * assembled without it would lose that audio without a message. After a stop,
 * drain() gives up once a chunk has failed maxAttempts times, and the caller
 * uploads the recording another way.
 *
 *  const uploader = createUploader(sessionId);
 *  recorder.ondataavailable = (e) => uploader.enqueue(e.data);
 *  await uploader.drain();      // wait for the backlog; rejects when it cannot be sent
 *  uploader.getBacklog();       // number of pending chunks
 *  uploader.lastError();        // most recent network/server error
 */
export function createUploader(sessionId, opts = {}) {
    const onError = opts.onError || (() => {});
    const onProgress = opts.onProgress || (() => {});
    const maxAttempts = opts.maxAttempts || 6;
    const baseDelayMs = opts.baseDelayMs || 1000;
    const maxDelayMs = opts.maxDelayMs || 30000;

    const queue = [];          // [{blob, attempts}]
    // 1-based, monotonic. On RESUME (a new MediaRecorder continuing an existing
    // session after a page reload), start from the server's next expected index
    // so the new segment's chunks append in order rather than colliding at 1.
    let nextIndex = opts.startIndex && opts.startIndex > 1 ? opts.startIndex : 1;
    let pumpRunning = false;
    let lastErrorObj = null;
    let drainWaiters = [];     // [{resolve, reject}]
    let wake = null;           // ends the current backoff at once

    const sleep = (ms) => new Promise(r => {
        const timer = setTimeout(r, ms);
        wake = () => { clearTimeout(timer); r(); };
    });
    const backoff = (attempts) => Math.min(maxDelayMs, baseDelayMs * Math.pow(2, attempts));

    async function pump() {
        if (pumpRunning) return;
        pumpRunning = true;
        try {
            while (queue.length > 0) {
                const head = queue[0];
                const indexForThis = nextIndex;
                try {
                    await uploadChunk(sessionId, indexForThis, head.blob);
                    queue.shift();
                    nextIndex++;
                    lastErrorObj = null;
                    onProgress({ uploaded: indexForThis, backlog: queue.length });
                } catch (e) {
                    head.attempts = (head.attempts || 0) + 1;
                    lastErrorObj = e;

                    // 409 out-of-order: re-sync nextIndex from the server's
                    // expected value, drop chunks already on disk, and retry.
                    if (e.status === 409 && Number.isInteger(e.expectedChunkIndex)) {
                        const expected = e.expectedChunkIndex;
                        // If the server expects an index we already passed,
                        // assume the server got the chunk and we lost the
                        // response. Drop the head and resume.
                        if (expected > indexForThis) {
                            queue.shift();
                            nextIndex = expected;
                            continue;
                        }
                        // Otherwise the server expects fewer than we have;
                        // realign nextIndex and retry.
                        nextIndex = expected;
                        continue;
                    }

                    onError({ error: e, chunkIndex: indexForThis });
                    // The recording has ended and somebody waits: the queue is
                    // kept, so a later drain() tries again.
                    if (drainWaiters.length && head.attempts >= maxAttempts) break;
                    await sleep(backoff(head.attempts));
                    wake = null;
                }
            }
        } finally {
            pumpRunning = false;
            const waiters = drainWaiters;
            drainWaiters = [];
            waiters.forEach(w => (queue.length === 0 ? w.resolve() : w.reject(lastErrorObj)));
        }
    }

    return {
        enqueue(blob) {
            queue.push({ blob, attempts: 0 });
            // Fire-and-forget pump
            pump();
        },
        drain() {
            if (queue.length === 0 && !pumpRunning) return Promise.resolve();
            return new Promise((resolve, reject) => {
                drainWaiters.push({ resolve, reject });
                if (wake) wake();
                pump();
            });
        },
        getBacklog() { return queue.length; },
        lastError() { return lastErrorObj; },
        sessionId,
    };
}
