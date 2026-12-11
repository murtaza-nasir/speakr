/**
 * Unit tests for filenameFromContentDisposition in content-disposition.js.
 *
 * The helper prefers the RFC 5987 `filename*` parameter (percent-encoded UTF-8)
 * over the ASCII `filename=` fallback, so downloads fetched as blobs keep
 * non-ASCII titles instead of degrading to the fallback name.
 */

import { describe, it, expect } from 'vitest';
import { filenameFromContentDisposition } from './content-disposition.js';

describe('filenameFromContentDisposition', () => {
    it('returns the fallback when there is no header', () => {
        expect(filenameFromContentDisposition(null, 'transcript.md')).toBe('transcript.md');
        expect(filenameFromContentDisposition(undefined, 'transcript.md')).toBe('transcript.md');
        expect(filenameFromContentDisposition('', 'transcript.md')).toBe('transcript.md');
    });

    it.each([
        ['reads a plain ASCII filename', 'attachment; filename="meeting notes.md"', 'transcript.md', 'meeting notes.md'],
        ['prefers filename* over the ASCII fallback',
            'attachment; filename="transcript-46.md"; '
            + "filename*=UTF-8''%D0%92%D0%BD%D1%83%D1%82%D1%80%D0%B5%D0%BD%D0%BD%D0%B8%D0%B9.md",
            'transcript.md', 'Внутренний.md'],
        ['accepts a lowercase charset label', "attachment; filename*=utf-8''%E4%BC%9A%E8%AD%B0.txt", 'transcript.txt', '会議.txt'],
        ['stops filename* at the parameter separator', "attachment; filename*=UTF-8''report.md; foo=bar", 'transcript.md', 'report.md'],
        ['falls back to the ASCII name when filename* is malformed',
            'attachment; filename="transcript-46.md"; filename*=UTF-8\'\'%E0%A4%A', 'transcript.md', 'transcript-46.md'],
        ['reads an unquoted filename parameter', 'attachment; filename=notes.txt', 'transcript.txt', 'notes.txt'],
        ['returns the fallback when the header carries no filename', 'attachment', 'transcript.md', 'transcript.md'],
    ])('%s', (_name, header, fallback, filename) => {
        expect(filenameFromContentDisposition(header, fallback)).toBe(filename);
    });

});
