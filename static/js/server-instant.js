/**
 * Parse a backend INSTANT timestamp (naive UTC, no zone designator) into a Date.
 *
 * The backend stores and serializes naive UTC; `new Date()` parses a zoneless
 * string as LOCAL, showing the UTC clock value instead of converting it.
 * Append 'Z' so it is read as UTC; `toLocale*` then renders it in the viewer's
 * own timezone. Do not use this for wall-clock event times, which are not UTC.
 *
 * A classic script: it sets window.SpeakrInstant so page scripts, templates
 * and the modules that import it all use the same rule.
 */
(function (root) {
    'use strict';

    function parseServerInstant(value) {
        if (value == null) return new Date(NaN);
        if (typeof value === 'string'
            && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(value)
            && !/(?:Z|[+-]\d{2}:?\d{2})$/.test(value)) {
            value = value.replace(' ', 'T') + 'Z';
        }
        return new Date(value);
    }

    root.SpeakrInstant = { parseServerInstant };
})(typeof window !== 'undefined' ? window : globalThis);
