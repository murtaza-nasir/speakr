const INCOGNITO_TITLE = /<title>([^<]+)<\/title>/i;

/**
 * Read the response of POST /api/recordings/incognito. Non-JSON responses use
 * the HTML page's title or the caller's server-error text; JSON failures use
 * the server's error or the caller's processing-error text.
 *
 * `makeError(message, matchText)` builds the caller's error type (the queue
 * upload path attaches matchText and error metadata; the recorded-audio path
 * throws a plain Error). With includeErrorMeta the error also carries the
 * server's code and error_type.
 */
export async function readIncognitoUploadResponse(response, {
    httpServerError,
    httpProcessingError,
    makeError = (message) => new Error(message),
    includeErrorMeta = false
} = {}) {
    const contentType = response.headers.get('content-type') || '';
    if (!contentType.includes('application/json')) {
        const text = await response.text();
        const titleMatch = text.match(INCOGNITO_TITLE);
        const titled = titleMatch?.[1];
        const message = titled || httpServerError(response.status);
        const matchText = titled || `Server error (${response.status})`;
        throw makeError(message, matchText, null);
    }

    const data = await response.json();
    if (!response.ok || data.error) {
        const message = data.error || httpProcessingError(response.status);
        const matchText = data.error || `Processing failed with status ${response.status}`;
        const err = makeError(message, matchText, data);
        if (includeErrorMeta) {
            err.code = data.code;
            err.errorType = data.error_type;
        }
        throw err;
    }
    return data;
}

/** Build the session-only recording object kept for an incognito result. */
export function incognitoRecordingFromResponse(data, fallbackTitle) {
    const title = data.title || (typeof fallbackTitle === 'function' ? fallbackTitle() : fallbackTitle);
    return {
        id: 'incognito',
        incognito: true,
        title,
        transcription: data.transcription,
        summary: data.summary,
        summary_html: data.summary_html,
        created_at: data.created_at,
        original_filename: data.original_filename,
        file_size: data.file_size,
        audio_duration_seconds: data.audio_duration_seconds,
        processing_time_seconds: data.processing_time_seconds,
        status: 'COMPLETED'
    };
}
