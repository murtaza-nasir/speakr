/**
 * Unit tests for copySpanLabel in copy-span.js (#761): the span line of an
 * entry in the copies dialog.
 */

import { describe, it, expect } from 'vitest';
import { copySpanLabel } from './copy-span.js';

const strings = {
    'upload.copyWholeFile': 'Whole file',
    'upload.copySpan': '{{start}} to {{end}}',
    'upload.copySpanToEnd': '{{start}} to the end',
    'upload.copySpanKept': '{{span}}, {{kept}}',
};
const t = (key, params = {}) => strings[key].replace(/\{\{(\w+)\}\}/g, (_, name) => params[name]);
const formatTime = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const formatDuration = (s) => (s < 60 ? `${Math.round(s)}s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`);
const label = (copy) => copySpanLabel(copy, { t, formatTime, formatDuration });

describe('copySpanLabel', () => {
    it.each([
        ['shows the start, the end and the kept length of a trimmed copy', 5, 15, 10, '0:05 to 0:15, 10s'],
        ['shows an untrimmed copy as the whole file', null, null, 91.49, 'Whole file, 1m 31s'],
        ['reads a blank start as 0:00', null, 4, 4, '0:00 to 0:04, 4s'],
        ['ends a copy with a blank end at the start plus the kept length', 5, null, 55, '0:05 to 1:00, 55s'],
    ])('%s', (_name, start, end, kept, text) => {
        expect(label({ upload_trim_start: start, upload_trim_end: end, kept_seconds: kept })).toBe(text);
    });

    it('leaves out the length when the server does not know it', () => {
        expect(label({ upload_trim_start: 5, upload_trim_end: null, kept_seconds: null })).toBe('0:05 to the end');
        expect(label({ upload_trim_start: null, upload_trim_end: null, kept_seconds: null })).toBe('Whole file');
    });

    it('treats an entry without span fields as the whole file', () => {
        expect(label({ id: 1, title: 'x' })).toBe('Whole file');
    });
});
