/**
 * The range a person names on New recording before the file is uploaded.
 * Whole seconds. The server applies the same fields during conversion.
 */

/** The end shown when the control is turned on: the duration rounded up. */
export function wholeEnd(durationSeconds) {
    const duration = Number(durationSeconds);
    if (!Number.isFinite(duration) || duration <= 0) return null;
    return Math.ceil(duration - 1e-9);
}

function wholeSeconds(value) {
    if (typeof value === 'number' && Number.isInteger(value)) return value;
    if (typeof value === 'string' && /^-?\d+$/.test(value.trim())) return Number(value.trim());
    return null;
}

/** The shortest span a range may keep, in seconds: the server's MIN_KEPT_SECONDS. */
export const MIN_KEPT_SECONDS = 1;

const absent = (value) => value === null || value === undefined || (typeof value === 'string' && value.trim() === '');

/**
 * Why the server would refuse this range, or null when it can be sent.
 * 'invalid' (code trim_invalid_range): a time that is not a whole second, a
 * negative start, a start at or past the end of the file, or an end that is
 * not after the start. 'short' (code trim_too_short): less than
 * MIN_KEPT_SECONDS is kept. The upload is checked before any byte is sent,
 * so a sliced upload is never sent whole only to be refused at its finalize.
 */
export function trimProblem(start, end, durationSeconds) {
    const duration = Number(durationSeconds);
    if (!Number.isFinite(duration) || duration <= 0) return null;
    const startSeconds = absent(start) ? 0 : wholeSeconds(start);
    const endSeconds = absent(end) ? null : wholeSeconds(end);
    if (startSeconds === null || (!absent(end) && endSeconds === null)) return 'invalid';
    if (startSeconds < 0 || startSeconds >= duration) return 'invalid';
    if (endSeconds !== null && endSeconds <= startSeconds) return 'invalid';
    const stop = endSeconds === null || endSeconds >= duration ? duration : endSeconds;
    if (stop - startSeconds < MIN_KEPT_SECONDS) return 'short';
    return null;
}

/** The server's message key for a trimProblem() result. */
export function trimProblemKey(problem) {
    if (problem === 'short') return 'server.apiError.trim_too_short';
    if (problem === 'invalid') return 'server.apiError.trim_invalid_range';
    return '';
}

/**
 * Fields to send with the upload. Defaults, an empty field, and a range that
 * still covers the whole file send nothing. Only a start or only an end sends
 * that one field.
 */
export function trimFields(start, end, durationSeconds) {
    const duration = Number(durationSeconds);
    if (!Number.isFinite(duration) || duration <= 0) return {};
    const startSeconds = wholeSeconds(start);
    const endSeconds = wholeSeconds(end);
    const fields = {};
    if (startSeconds !== null && startSeconds > 0) fields.trim_start = String(startSeconds);
    if (endSeconds !== null && endSeconds < duration) fields.trim_end = String(endSeconds);
    return fields;
}

/**
 * The start and end the range names, as trimProblem() reads them: a blank
 * start is the beginning of the file and a blank end is its end. An end past
 * the file, or a start before it, stops at the file itself. Null when a time
 * is not a whole second, or when a side is blank and the duration is unknown.
 */
function keptBounds(start, end, durationSeconds) {
    const duration = Number(durationSeconds);
    const known = Number.isFinite(duration) && duration > 0;
    if (!known && (absent(start) || absent(end))) return null;
    let from = absent(start) ? 0 : wholeSeconds(start);
    let to = absent(end) ? duration : wholeSeconds(end);
    if (from === null || to === null) return null;
    if (known) {
        from = Math.min(Math.max(0, from), duration);
        to = Math.min(Math.max(0, to), duration);
    }
    return { from, to };
}

/** How many seconds the named range keeps, for the line under the file. */
export function keptSeconds(start, end, durationSeconds) {
    const bounds = keptBounds(start, end, durationSeconds);
    if (!bounds) return null;
    return Math.max(0, bounds.to - bounds.from);
}

/**
 * What Preview plays from the file already on disk: three seconds after the
 * start and three seconds before the end, or the whole kept span once when
 * that span is six seconds or shorter.
 */
export function previewSpans(start, end, durationSeconds) {
    const bounds = keptBounds(start, end, durationSeconds);
    if (!bounds) return [];
    const { from: startSeconds, to: endSeconds } = bounds;
    if (endSeconds <= startSeconds) return [];
    if (endSeconds - startSeconds <= 6) return [{ start: startSeconds, end: endSeconds }];
    return [
        { start: startSeconds, end: startSeconds + 3 },
        { start: endSeconds - 3, end: endSeconds },
    ];
}
