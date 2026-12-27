import { describe, expect, it } from 'vitest';
import { PIECE_RATE, addSegments, createPieceCutter, wavFile } from './live-pieces.js';

const tone = (seconds, rate, level = 0.2) =>
    Float32Array.from({ length: Math.round(seconds * rate) }, (_, i) => level * Math.sin((2 * Math.PI * 200 * i) / rate));

function run(parts, rate = 48000) {
    const pieces = [];
    const cutter = createPieceCutter({ sampleRate: rate, onPiece: (p) => pieces.push(p) });
    for (const [seconds, level] of parts) {
        const samples = tone(seconds, rate, level);
        for (let i = 0; i < samples.length; i += 128) cutter.push(samples.subarray(i, i + 128));
    }
    const before = pieces.length;
    cutter.flush();
    return { pieces, before, cutter };
}
const seconds = (piece) => piece.samples.length / PIECE_RATE;

describe('cutting pieces', () => {
    it.each([48000, 44100, 16000])('cuts at a pause after eight seconds (%i Hz)', (rate) => {
        const { pieces, before } = run([[9, 0.2], [1, 0]], rate);
        expect(before).toBe(1);
        expect(pieces[0].startMs).toBe(0);
        expect(seconds(pieces[0])).toBeCloseTo(9.2, 1);
    });
    it('keeps a short sentence and its pause in one piece', () => {
        expect(run([[3, 0.2], [1, 0], [3, 0.2]]).pieces).toHaveLength(1);
    });
    it('cuts speech without a pause, at its quietest place', () => {
        const { pieces } = run([[14, 0.2], [0.1, 0.02], [10, 0.2]]);
        expect(seconds(pieces[0])).toBeGreaterThan(13.9);
        expect(seconds(pieces[0])).toBeLessThan(14.2);
        expect(pieces[1].startMs).toBe(Math.round(seconds(pieces[0]) * 1000));
    });
    it('cuts at a short pause from twelve seconds on', () => {
        const { pieces } = run([[10, 0.2], [0.25, 0], [3, 0.2], [0.25, 0], [5, 0.2]]);
        expect(seconds(pieces[0])).toBeCloseTo(13.35, 1);
    });
    it('loses no sound between pieces of continuous speech', () => {
        const total = run([[65, 0.2]]).pieces.reduce((sum, p) => sum + seconds(p), 0);
        expect(total).toBeCloseTo(65, 1);
    });
    it('makes no piece of silence', () => {
        expect(run([[120, 0]]).pieces).toEqual([]);
    });
    it('makes no piece of a steady noise', () => {
        expect(run([[1, 0], [30, 0.002]]).pieces).toEqual([]);
    });
    it('keeps the time of speech after a long silence', () => {
        const { pieces } = run([[60, 0], [4, 0.2]]);
        expect(pieces[0].startMs).toBeGreaterThan(59500);
        expect(pieces[0].startMs).toBeLessThanOrEqual(60000);
    });
    it('knows how long the sound is', () => {
        expect(run([[5, 0]]).cutter.positionMs()).toBe(5000);
    });
});

it('writes a WAV file', () => {
    const view = new DataView(wavFile(Int16Array.of(1, -2)));
    expect(view.byteLength).toBe(48);
    expect([view.getUint32(24, true), view.getUint32(40, true), view.getInt16(46, true)]).toEqual([16000, 4, -2]);
});

describe('lines', () => {
    const s = (id, start_time, end_time, text) => ({ id, start_time, end_time, text });
    it('joins what is close and starts a line after a pause', () => {
        const lines = addSegments([], [s(1, 0, 2, 'One.'), s(2, 2.5, 4, 'Two.'), s(3, 8, 9, 'Three.')]);
        expect(lines.map((l) => l.text)).toEqual(['One. Two.', 'Three.']);
        expect(lines[0]).toMatchObject({ id: 1, start: 0, end: 4 });
    });
    it('starts a line when the speaker changes', () => {
        const lines = addSegments([], [{ ...s(1, 0, 2, 'One.'), speaker: 'SPEAKER_00' }, { ...s(2, 2, 4, 'Two.'), speaker: 'SPEAKER_01' }]);
        expect(lines.map((l) => l.speaker)).toEqual(['SPEAKER_00', 'SPEAKER_01']);
    });
    it('starts a line when the last one is long', () => {
        expect(addSegments([], [s(1, 0, 2, 'a'.repeat(200)), s(2, 2, 4, 'b'.repeat(60))])).toHaveLength(2);
    });
});

describe('the start of the sound', () => {
    it('is counted in the position and in the pieces', () => {
        const pieces = [];
        const cutter = createPieceCutter({ sampleRate: 16000, onPiece: (p) => pieces.push(p), startMs: 341 });
        cutter.push(new Float32Array(16000 * 2).fill(0.1));
        expect(cutter.positionMs()).toBe(2340);
        cutter.flush();
        expect(pieces[0].startMs).toBe(340);
    });
});

describe('sound that is not transcribed', () => {
    const cutterWith = () => {
        const pieces = [];
        return { pieces, cutter: createPieceCutter({ sampleRate: 48000, onPiece: (p) => pieces.push(p) }) };
    };
    const feed = (cutter, seconds, level) => {
        const samples = tone(seconds, 48000, level);
        for (let i = 0; i < samples.length; i += 128) cutter.push(samples.subarray(i, i + 128));
    };

    it('is in no piece, and the time goes on', () => {
        const { pieces, cutter } = cutterWith();
        feed(cutter, 5, 0.2);
        for (let i = 0; i < 48000 * 20; i += 128) cutter.skip(128);
        feed(cutter, 5, 0.2);
        cutter.flush();
        expect(pieces).toHaveLength(2);
        expect(pieces[0].startMs + pieces[0].samples.length / 16).toBeLessThanOrEqual(5000);
        expect(pieces[1].startMs).toBeGreaterThanOrEqual(24900);
        expect(Math.abs(cutter.positionMs() - 30000)).toBeLessThan(60);
    });

    it('a long silence is not left in front of the next piece', () => {
        const { pieces, cutter } = cutterWith();
        feed(cutter, 1, 0.2);
        feed(cutter, 20, 0);
        feed(cutter, 5, 0.2);
        cutter.flush();
        expect(pieces[1].startMs).toBeGreaterThanOrEqual(20600);
    });
});
