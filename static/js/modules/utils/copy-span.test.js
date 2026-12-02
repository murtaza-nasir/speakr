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
    it('shows the start, the end and the kept length of a trimmed copy', () => {
        expect(label({ upload_trim_start: 5, upload_trim_end: 15, kept_seconds: 10 })).toBe('0:05 to 0:15, 10s');
    });

    it('shows an untrimmed copy as the whole file', () => {
        expect(label({ upload_trim_start: null, upload_trim_end: null, kept_seconds: 91.49 })).toBe('Whole file, 1m 31s');
    });

    it('reads a blank start as 0:00', () => {
        expect(label({ upload_trim_start: null, upload_trim_end: 4, kept_seconds: 4 })).toBe('0:00 to 0:04, 4s');
    });

    it('ends a copy with a blank end at the start plus the kept length', () => {
        expect(label({ upload_trim_start: 5, upload_trim_end: null, kept_seconds: 55 })).toBe('0:05 to 1:00, 55s');
    });

    it('leaves out the length when the server does not know it', () => {
        expect(label({ upload_trim_start: 5, upload_trim_end: null, kept_seconds: null })).toBe('0:05 to the end');
        expect(label({ upload_trim_start: null, upload_trim_end: null, kept_seconds: null })).toBe('Whole file');
    });

    it('treats an entry without span fields as the whole file', () => {
        expect(label({ id: 1, title: 'x' })).toBe('Whole file');
    });
});
