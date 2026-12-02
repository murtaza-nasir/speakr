/**
 * The span line of one entry in the copies dialog (#761): the part of the
 * file the copy keeps and its length, such as "0:05 to 0:15, 10s" or
 * "Whole file, 1m 31s".
 *
 * The entry has upload_trim_start and upload_trim_end (null keeps the start
 * or the real end of the file) and kept_seconds (null when the server does
 * not know the length). A blank start shows as 0:00. A blank end shows as the
 * start plus the kept length, or as "to the end" when the length is unknown.
 */
export function copySpanLabel(copy, { t, formatTime, formatDuration }) {
    if (!copy) return '';
    const start = copy.upload_trim_start ?? null;
    const end = copy.upload_trim_end ?? null;
    const kept = copy.kept_seconds ?? null;
    let span;
    if (start === null && end === null) {
        span = t('upload.copyWholeFile');
    } else if (end !== null) {
        span = t('upload.copySpan', { start: formatTime(start || 0), end: formatTime(end) });
    } else if (kept !== null) {
        span = t('upload.copySpan', { start: formatTime(start), end: formatTime(start + kept) });
    } else {
        span = t('upload.copySpanToEnd', { start: formatTime(start) });
    }
    if (kept === null) return span;
    return t('upload.copySpanKept', { span, kept: formatDuration(kept) });
}
