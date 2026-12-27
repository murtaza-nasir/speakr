/**
 * Live text: cuts the sound of a recording into short pieces at pauses, and
 * joins the text that comes back into lines. No DOM and no Vue; tested by
 * live-pieces.test.js.
 */

export const PIECE_RATE = 16000;
const BLOCK = 320;                 // 20 ms
const MIN_BLOCKS = 8 * 50;         // a pause ends a piece after 8 s
const SHORT_PAUSE_FROM = 12 * 50;  // from 12 s on, a short pause is enough
const MAX_BLOCKS = 16 * 50;        // a piece without a pause ends at 16 s
const LOOK_BACK_BLOCKS = 4 * 50;   // at its quietest place in the last 4 s
const PAUSE_BLOCKS = 20;           // 400 ms
const SHORT_PAUSE_BLOCKS = 10;     // 200 ms
const LEAD_BLOCKS = 15;            // 300 ms kept before the first speech
const MIN_VOICED_BLOCKS = 10;      // 200 ms
const MIN_LEVEL = 0.0025;
const MAX_NOISE = 0.004;           // sound above 2.5 times this (-40 dBFS) is always kept

/**
 * push(samples) takes mono float samples at sampleRate and calls onPiece with
 * { samples: Int16Array at 16 kHz, startMs } for each finished piece. Silence
 * is left out. flush() ends the current piece. skip(count) passes over samples
 * that are not to be transcribed: they are in no piece, and the time goes on.
 * positionMs() is the length of the sound so far. The sound starts at startMs of the recording.
 */
export function createPieceCutter({ sampleRate, onPiece, startMs = 0 }) {
    const ratio = sampleRate / PIECE_RATE;
    let sum = 0, count = 0, next = ratio, seen = 0, skipped = 0;
    let block = new Float32Array(BLOCK), filled = 0;
    let blocks = [], first = Math.max(0, Math.round(startMs / 20)), voiced = 0, quiet = 0, noise = MAX_NOISE;

    const emit = (list, startBlock) => {
        const samples = new Int16Array(list.length * BLOCK);
        list.forEach((b, i) => {
            for (let j = 0; j < BLOCK; j++) {
                samples[i * BLOCK + j] = Math.max(-1, Math.min(1, b.samples[j])) * 32767;
            }
        });
        onPiece({ samples, startMs: startBlock * 20 });
    };
    const cut = (length) => {
        const piece = blocks.slice(0, length);
        if (piece.filter((b) => b.voiced).length >= MIN_VOICED_BLOCKS) emit(piece, first);
        blocks = blocks.slice(length);
        first += length;
        voiced = blocks.filter((b) => b.voiced).length;
        quiet = 0;
        for (let i = blocks.length - 1; i >= 0 && !blocks[i].voiced; i--) quiet++;
    };
    const endBlock = () => {
        let square = 0;
        for (let i = 0; i < BLOCK; i++) square += block[i] * block[i];
        const level = Math.sqrt(square / BLOCK);
        // The noise of the room: falls at once, rises by about 5% a second.
        noise = level < noise ? Math.max(level, 1e-5) : Math.min(MAX_NOISE, noise * 1.001);
        const isVoiced = level > Math.max(MIN_LEVEL, noise * 2.5);
        blocks.push({ samples: block, level, voiced: isVoiced });
        block = new Float32Array(BLOCK);
        filled = 0;
        if (isVoiced) { voiced++; quiet = 0; } else quiet++;
        if (!voiced && blocks.length > LEAD_BLOCKS) {
            // After a cut in a long silence, much more than the lead is left.
            const extra = blocks.length - LEAD_BLOCKS;
            blocks.splice(0, extra);
            first += extra;
        } else if (quiet >= PAUSE_BLOCKS && blocks.length >= MIN_BLOCKS
                || quiet >= SHORT_PAUSE_BLOCKS && blocks.length >= SHORT_PAUSE_FROM) {
            cut(blocks.length - Math.floor(quiet / 2));
        } else if (blocks.length >= MAX_BLOCKS) {
            let at = blocks.length - 1;
            for (let i = blocks.length - LOOK_BACK_BLOCKS; i < blocks.length; i++) {
                if (blocks[i].level < blocks[at].level) at = i;
            }
            cut(at + 1);
        }
    };
    return {
        push(samples) {
            for (let i = 0; i < samples.length; i++) {
                sum += samples[i];
                count++;
                seen++;
                if (seen >= next) {
                    block[filled++] = sum / count;
                    sum = 0;
                    count = 0;
                    next += ratio;
                    if (filled === BLOCK) endBlock();
                }
            }
        },
        flush() { if (blocks.length) cut(blocks.length); },
        skip(samples) {
            this.flush();
            filled = 0;
            skipped += samples;
            const whole = Math.floor(skipped / (BLOCK * ratio));
            skipped -= whole * BLOCK * ratio;
            first += whole;
        },
        positionMs: () => (first + blocks.length) * 20,
    };
}

/** A mono 16-bit WAV file of the samples of a piece. */
export function wavFile(samples) {
    const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
    const text = (at, value) => [...value].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
    text(0, 'RIFF');
    view.setUint32(4, 36 + samples.length * 2, true);
    text(8, 'WAVEfmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, PIECE_RATE, true);
    view.setUint32(28, PIECE_RATE * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    text(36, 'data');
    view.setUint32(40, samples.length * 2, true);
    samples.forEach((s, i) => view.setInt16(44 + i * 2, s, true));
    return view.buffer;
}

/** The lines with the segments added: sentences of one speaker close together share a line. */
export function addSegments(lines, segments) {
    const result = [...lines];
    for (const s of segments) {
        const last = result[result.length - 1];
        const speaker = s.speaker || null;
        if (last && last.speaker === speaker && s.start_time - last.end < 1.5 && last.text.length + s.text.length < 240) {
            result[result.length - 1] = { ...last, end: s.end_time, text: `${last.text} ${s.text}` };
        } else {
            result.push({ id: s.id, start: s.start_time, end: s.end_time, speaker, text: s.text });
        }
    }
    return result;
}
