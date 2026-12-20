import '../../server-instant.js';

const instantApi = () => (typeof window !== 'undefined' && window.SpeakrInstant) || globalThis.SpeakrInstant;

/** Parse a backend INSTANT timestamp (naive UTC) as a Date. */
export function parseServerInstant(value) {
    return instantApi().parseServerInstant(value);
}
