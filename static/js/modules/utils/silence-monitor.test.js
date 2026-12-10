import { describe, it, expect } from 'vitest';
import {
    SILENCE_RMS_THRESHOLD, SILENCE_DELAY_MS, MAX_READING_GAP_MS,
    rmsLevel, meterFraction, silenceDelayMs, createSilenceMonitor,
} from './silence-monitor.js';

// Readings every 16 ms (60 frames a second) from `from` to `to`.
const feed = (monitor, level, from, to, step = 16) => {
    let silent = false;
    for (let now = from; now <= to; now += step) silent = monitor.update(level, now);
    return silent;
};

describe('the constants', () => {
    it('are -60 dBFS and ten seconds', () => {
        expect(SILENCE_RMS_THRESHOLD).toBe(0.001);
        expect(20 * Math.log10(SILENCE_RMS_THRESHOLD)).toBeCloseTo(-60);
        expect(SILENCE_DELAY_MS).toBe(10000);
        expect(MAX_READING_GAP_MS).toBe(1000);
    });
});

describe('rmsLevel', () => {
    it('is 0 for a dead input and for no samples', () => {
        expect(rmsLevel(new Float32Array(256))).toBe(0);
        expect(rmsLevel(new Float32Array(0))).toBe(0);
        expect(rmsLevel(null)).toBe(0);
    });

    it('is the root mean square', () => {
        expect(rmsLevel([0.5, -0.5, 0.5, -0.5])).toBeCloseTo(0.5);
        const sine = Float32Array.from({ length: 480 }, (_, i) => Math.sin((2 * Math.PI * i) / 48));
        expect(rmsLevel(sine)).toBeCloseTo(Math.SQRT1_2, 3);
    });

    it('resolves room noise that byte data reads as flat', () => {
        // Noise of amplitude 0.003 (about -50 dBFS): every byte sample would be 128.
        const noise = Float32Array.from({ length: 256 }, (_, i) => (i % 2 ? 0.003 : -0.003));
        expect(noise.every((x) => Math.round(128 + x * 128) === 128)).toBe(true);
        expect(rmsLevel(noise)).toBeGreaterThan(SILENCE_RMS_THRESHOLD);
    });
});

describe('meterFraction', () => {
    it('maps -60..0 dBFS to 0..1', () => {
        expect(meterFraction(0)).toBe(0);
        expect(meterFraction(0.0005)).toBe(0);
        expect(meterFraction(0.001)).toBeCloseTo(0);
        expect(meterFraction(Math.pow(10, -30 / 20))).toBeCloseTo(0.5);
        expect(meterFraction(1)).toBe(1);
        expect(meterFraction(2)).toBe(1);
        expect(meterFraction(NaN)).toBe(0);
    });
});

describe('silenceDelayMs', () => {
    it('is ten seconds unless a positive number is given', () => {
        expect(silenceDelayMs(undefined)).toBe(10000);
        expect(silenceDelayMs('abc')).toBe(10000);
        expect(silenceDelayMs(0)).toBe(10000);
        expect(silenceDelayMs(-5)).toBe(10000);
        expect(silenceDelayMs(2000)).toBe(2000);
        expect(silenceDelayMs('1500')).toBe(1500);
    });
});

describe('createSilenceMonitor', () => {
    it('reports silent after ten seconds below the threshold, not before', () => {
        const m = createSilenceMonitor();
        expect(feed(m, 0, 0, 9900)).toBe(false);
        expect(m.silent).toBe(false);
        expect(feed(m, 0, 9916, 10100)).toBe(true);
        expect(m.silent).toBe(true);
    });

    it('never reports silent with sound', () => {
        const m = createSilenceMonitor();
        expect(feed(m, 0.05, 0, 60000)).toBe(false);
    });

    it('treats a level at the threshold as sound', () => {
        const m = createSilenceMonitor();
        expect(feed(m, SILENCE_RMS_THRESHOLD, 0, 20000)).toBe(false);
        expect(feed(m, SILENCE_RMS_THRESHOLD * 0.99, 20016, 31000)).toBe(true);
    });

    it('ends the silence as soon as sound returns, and counts again from there', () => {
        const m = createSilenceMonitor();
        expect(feed(m, 0, 0, 12000)).toBe(true);
        expect(m.update(0.01, 12016)).toBe(false);
        expect(feed(m, 0, 12032, 21000)).toBe(false);
        expect(feed(m, 0, 21016, 22100)).toBe(true);
    });

    it('starts again after reset (pause and resume)', () => {
        const m = createSilenceMonitor();
        expect(feed(m, 0, 0, 12000)).toBe(true);
        m.reset();
        expect(m.silent).toBe(false);
        // Paused for a minute: the next readings start a new count.
        expect(feed(m, 0, 72000, 81000)).toBe(false);
        expect(feed(m, 0, 81016, 82100)).toBe(true);
    });

    it('does not count time no reading saw (a hidden tab)', () => {
        const m = createSilenceMonitor();
        expect(feed(m, 0, 0, 5000)).toBe(false);
        // Five minutes without a frame, then silence again.
        expect(m.update(0, 305000)).toBe(false);
        expect(feed(m, 0, 305016, 309000)).toBe(false);
        expect(feed(m, 0, 309016, 311000)).toBe(true);
    });

    it('takes its own threshold and delay', () => {
        const m = createSilenceMonitor({ threshold: 0.1, delayMs: 500 });
        expect(feed(m, 0.05, 0, 400)).toBe(false);
        expect(feed(m, 0.05, 416, 600)).toBe(true);
    });
});
