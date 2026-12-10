/**
 * The silence warning of a recording (#706): a recording that picks up no
 * sound (a dead or wrong input, a share without audio) is told apart from
 * one that is merely quiet. Used by the in-app recorder
 * (composables/audio.js) and by the offline recorder page
 * (static/js/offline-recorder.js). Tested by silence-monitor.test.js.
 *
 * The callers read an AnalyserNode's getFloatTimeDomainData() at each
 * animation frame and pass its RMS level and the time to a monitor. The
 * byte data of getByteTimeDomainData() cannot resolve quiet input: one step
 * of it is 1/128 of full scale (about -42 dBFS), so a quiet room and a dead
 * input both read as flat.
 */

// No import: the offline page loads every module with this release's ?v=.

/**
 * The RMS level below which a frame counts as silent: 0.001 of full scale,
 * -60 dBFS. A dead input (all zeros, as in #706) is far below it; the noise
 * floor of a normal room with a working microphone (breathing, fans, hiss)
 * is usually above it.
 */
export const SILENCE_RMS_THRESHOLD = 0.001;

/** How long the level must stay below the threshold before the warning shows: 10 s. */
export const SILENCE_DELAY_MS = 10000;

/**
 * The longest gap between two readings that still counts as observed
 * time. Browsers stop animation frames in a hidden tab; the time no frame
 * saw is not counted as silent, so the warning never shows at once on
 * return to the tab.
 */
export const MAX_READING_GAP_MS = 1000;

/** The quietest level the level meter shows, in dBFS (its empty end). */
export const METER_FLOOR_DB = -60;

/** The RMS of float samples (-1..1); 0 for no samples. */
export function rmsLevel(samples) {
    const n = samples ? samples.length : 0;
    if (!n) return 0;
    let sum = 0;
    for (let i = 0; i < n; i++) sum += samples[i] * samples[i];
    return Math.sqrt(sum / n);
}

/** An RMS level as a fraction (0..1) of the level meter: METER_FLOOR_DB to 0 dBFS. */
export function meterFraction(rms, floorDb = METER_FLOOR_DB) {
    if (!(rms > 0)) return 0;
    const db = 20 * Math.log10(rms);
    return Math.min(1, Math.max(0, (db - floorDb) / -floorDb));
}

/**
 * The delay of the warning: SILENCE_DELAY_MS, or a positive number of
 * milliseconds given instead (the browser tests set
 * window.__SPEAKR_SILENCE_DELAY_MS to shorten it).
 */
export function silenceDelayMs(override) {
    const value = Number(override);
    return Number.isFinite(value) && value > 0 ? value : SILENCE_DELAY_MS;
}

/**
 * A monitor of one source. update(level, now) takes an RMS level and a
 * time in milliseconds and returns whether the source is silent: its level
 * has stayed below the threshold for delayMs of observed time. A reading at
 * or above the threshold ends the silence at once. reset() forgets the
 * silence (at pause and resume).
 */
export function createSilenceMonitor({
    threshold = SILENCE_RMS_THRESHOLD,
    delayMs = SILENCE_DELAY_MS,
    maxGapMs = MAX_READING_GAP_MS,
} = {}) {
    let quietMs = 0;
    let lastAt = null;
    let silent = false;
    return {
        update(level, now) {
            const gap = lastAt === null ? 0 : now - lastAt;
            lastAt = now;
            if (!(level < threshold)) {
                quietMs = 0;
                silent = false;
                return silent;
            }
            // Time no reading saw (a hidden tab) is not counted.
            if (gap > 0 && gap <= maxGapMs) quietMs += gap;
            silent = quietMs >= delayMs;
            return silent;
        },
        reset() {
            quietMs = 0;
            lastAt = null;
            silent = false;
        },
        get silent() {
            return silent;
        },
    };
}
