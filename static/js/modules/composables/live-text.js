/**
 * Live text: a draft of what is said, shown while a recording runs
 * (templates/components/recording-view.html, src/api/live_text.py).
 *
 * The recorder calls begin() with the recorded stream, and pause(), finish()
 * and discard() as the recording goes on. Ambrose answers questions about the
 * text so far in the same panel. Nothing here can stop or change the
 * recording: every failure ends in a message in the panel.
 */

import { useAssistantChat } from '../assistant/chat.js';
import { addSegments, createPieceCutter, wavFile } from '../utils/live-pieces.js';

const SHOWN_KEY = 'speakr.liveTextShown';
const RETRY_MS = 5000;
// Older pieces are given up when the service cannot keep up.
const MAX_WAITING = 9;
const BEHIND_AFTER_SECONDS = 40;
const FINISH_WAIT_MS = 60000;

const csrfToken = () => document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
const send = (path, options = {}) => fetch(`/live-text${path}`, {
    ...options,
    headers: { 'X-CSRFToken': csrfToken(), ...options.headers },
});
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function useLiveText({ enabled, workletUrl, addToNotes, notes, t, toast }) {
    const { ref, computed, nextTick } = Vue;
    let saved = null;
    try { saved = localStorage.getItem(SHOWN_KEY); } catch (_) { /* storage can be off */ }

    const available = ref(false);               // this recording can have live text
    const shown = ref(saved !== 'false');       // the user's choice, kept in the browser
    const lines = ref([]);
    const failed = ref(false);
    const behind = ref(0);
    const following = ref(true);
    const tab = ref('notes');                   // 'notes', 'text' or 'ask'; the notes are always shown on a wide screen
    const speakers = ref({});                   // names of labels
    const panel = ref(null);
    const latest = computed(() => (lines.value.length ? lines.value[lines.value.length - 1].text.slice(-140) : ''));

    let run = null;                             // the recording in progress

    const scrollToEnd = () => nextTick(() => {
        const el = panel.value;
        if (el && following.value) el.scrollTop = el.scrollHeight;
    });

    const chatMessages = ref([]);
    const chatInput = ref('');
    const chatLoading = ref(false);
    const assistant = useAssistantChat({
        messages: chatMessages, input: chatInput, loading: chatLoading, toast,
        // A source opens its line in the live text; there is no player yet.
        t: (key, params) => t(key === 'chat.playFromHere' ? 'liveText.showLine' : key, params),
        isDisabled: () => !lines.value.length,
        request: ({ message, history, signal }) => send(`/${run.id}/chat`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
            body: JSON.stringify({ message, message_history: history, notes: notes() }),
        }),
    });
    assistant.onTimelineClick = (event) => {
        const seconds = parseInt(event.target.closest?.('[data-seek]')?.dataset.seek, 10);
        if (!isFinite(seconds)) return;
        const at = lines.value.findLastIndex((line) => Math.floor(line.start) <= seconds);
        tab.value = 'text';
        following.value = false;
        nextTick(() => {
            const row = panel.value?.querySelectorAll('.lt-line')[Math.max(at, 0)];
            if (!row) return;
            row.scrollIntoView({ block: 'center' });
            row.classList.add('lt-line--found');
            setTimeout(() => row.classList.remove('lt-line--found'), 2500);
        });
    };

    const clearChat = () => {
        assistant.stop();
        chatMessages.value = [];
        toast?.(t('chat.cleared'), 'fa-broom');
    };

    const stopTap = (r) => {
        try { r.source?.disconnect(); r.node?.disconnect(); if (r.node) r.node.port.onmessage = null; } catch (_) { /* closed */ }
        r.source = r.node = null;
    };
    const giveUp = (r) => {
        r.over = true;
        r.waiting = [];
        stopTap(r);
        if (r === run) { failed.value = true; behind.value = 0; }
    };
    const updateBehind = (r) => {
        if (r !== run) return;
        const oldest = r.waiting[0];
        const seconds = oldest ? Math.round((r.cutter.positionMs() - oldest.startMs) / 1000) : 0;
        behind.value = seconds > BEHIND_AFTER_SECONDS ? seconds : 0;
    };

    // One piece at a time, in order.
    const work = async (r) => {
        if (r.working) return;
        r.working = true;
        while (r.waiting.length && !r.over) {
            const piece = r.waiting[0];
            let answer = null;
            try {
                answer = await send(`/${r.id}/pieces/${piece.number}?start_ms=${piece.startMs}`, {
                    method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wavFile(piece.samples),
                });
            } catch (_) { /* no connection: sent again */ }
            if (r.over) break;
            if (answer && answer.ok) {
                const data = await answer.json().catch(() => ({ segments: [] }));
                if (r.over) break;
                failed.value = false;
                speakers.value = data.speakers || {};
                lines.value = addSegments(lines.value, data.segments || []);
                scrollToEnd();
            } else if (answer && [401, 403, 404, 409].includes(answer.status)) {
                giveUp(r);
                break;
            } else if (!answer || answer.status === 503 || answer.status === 429) {
                await wait(RETRY_MS);
                updateBehind(r);
                continue;
            } else if (!piece.again && answer.status !== 504) {
                piece.again = true;
                await wait(RETRY_MS);
                continue;
            } else {
                failed.value = true;            // until a later piece works
            }
            // Not shift(): the list can have been shortened meanwhile.
            r.waiting = r.waiting.filter((p) => p !== piece);
            updateBehind(r);
        }
        r.working = false;
    };

    // startedAt: performance.now() at the start of the recorder. options: the
    // choices for the recording so far, for the settings of the live text.
    const begin = async ({ context, stream, startedAt, options }) => {
        reset();
        if (!enabled || !context?.audioWorklet) return;
        const r = run = { waiting: [], number: 0, over: false, paused: false, working: false };
        available.value = true;
        const onPiece = (piece) => {
            r.waiting.push({ ...piece, number: ++r.number });
            if (r.waiting.length > MAX_WAITING) r.waiting.splice(1, 1);
            updateBehind(r);
            if (r.id) work(r);
        };
        try {
            await context.audioWorklet.addModule(workletUrl);
            if (r.over) return;
            r.source = context.createMediaStreamSource(new MediaStream(stream.getAudioTracks()));
            r.node = new AudioWorkletNode(context, 'live-text-tap', { numberOfInputs: 1, numberOfOutputs: 0 });
            r.node.port.onmessage = (event) => {
                if (r.paused || r.over) return;
                // The first sound comes a moment after the start of the recorder.
                r.cutter ||= createPieceCutter({
                    sampleRate: context.sampleRate, onPiece,
                    startMs: performance.now() - startedAt - event.data.length / context.sampleRate * 1000,
                });
                // Hidden live text is not transcribed; the time goes on.
                if (shown.value) r.cutter.push(event.data);
                else r.cutter.skip(event.data.length);
            };
            r.source.connect(r.node);
            const answer = await send('', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(options),
            });
            if (!answer.ok) throw new Error(`HTTP ${answer.status}`);
            const started = await answer.json();
            r.id = started.id;
            r.kept = started.used_as_transcript === true;
            if (r.over) { remove(r); return; }
            work(r);
        } catch (error) {
            console.warn('[Live text] not available:', error);
            giveUp(r);
        }
    };

    const remove = (r) => { if (r.id) send(`/${r.id}`, { method: 'DELETE', keepalive: true }).catch(() => {}); };

    const pause = (paused) => {
        if (!run) return;
        if (paused) run.cutter?.flush();
        run.paused = paused;
    };

    /** The recording has stopped: send the last piece, then mark the end. */
    const finish = async () => {
        const r = run;
        if (!r || r.over) return;
        r.paused = true;
        stopTap(r);
        r.cutter?.flush();
        const until = Date.now() + FINISH_WAIT_MS;
        while (!r.over && r.waiting.length && Date.now() < until) await wait(250);
        if (!r.over && r.id) send(`/${r.id}/end`, { method: 'POST' }).catch(() => {});
    };

    const reset = () => {
        if (run) { run.over = true; stopTap(run); }
        run = null;
        available.value = failed.value = false;
        assistant.stop();
        chatMessages.value = [];
        chatInput.value = '';
        lines.value = [];
        speakers.value = {};
        behind.value = 0;
        following.value = true;
        tab.value = 'notes';
    };

    /** Upload fields that name the live text, when the transcript is made from it. */
    const uploadFields = () => (run && run.id && run.kept && !run.over && run.cutter
        ? { live_text_id: run.id, live_text_ms: run.cutter.positionMs() } : {});

    /** The recording was uploaded: the server removes a draft it uses. */
    const release = () => (uploadFields().live_text_id ? reset() : discard());

    /** The recording was discarded, or uploaded without the draft: the draft is removed. */
    const discard = () => {
        const r = run;
        reset();
        if (r) remove(r);
    };

    const toggle = () => {
        shown.value = !shown.value;
        if (!shown.value) run?.cutter?.flush();
        try { localStorage.setItem(SHOWN_KEY, String(shown.value)); } catch (_) { /* storage can be off */ }
        scrollToEnd();
    };
    const onScroll = () => {
        const el = panel.value;
        if (el) following.value = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
    };
    const follow = () => { following.value = true; scrollToEnd(); };
    const openTab = (name) => { tab.value = name; if (name === 'text') follow(); };
    const time = (seconds) => {
        const s = Math.floor(seconds), h = Math.floor(s / 3600), two = (n) => String(n).padStart(2, '0');
        return h ? `${h}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}` : `${two(Math.floor(s / 60))}:${two(s % 60)}`;
    };
    const speakerName = (label) => (label ? speakers.value[label]
        || t('liveText.speaker', { number: parseInt(label.slice(-2), 10) + 1 }) : '');
    const quote = (line) => addToNotes(`> [${time(line.start)}] ${line.speaker ? `${speakerName(line.speaker)}: ` : ''}${line.text}`);

    return {
        begin, pause, finish, discard, release, uploadFields,
        view: {
            liveTextAvailable: available, liveTextShown: shown, liveTextLines: lines, liveTextFailed: failed,
            liveTextBehind: behind, liveTextFollowing: following, liveTextTab: tab, liveTextPanel: panel,
            liveTextLatest: latest, toggleLiveText: toggle, onLiveTextScroll: onScroll, followLiveText: follow,
            openLiveTextTab: openTab, liveTextTime: time, quoteLiveText: quote,
            liveTextSpeaker: speakerName, liveAssistant: assistant, clearLiveChat: clearChat,
        },
    };
}
