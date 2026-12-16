import { describe, expect, it } from 'vitest';
import { FILES_SHOWN, attachmentIcon, shownAttachments } from './attachment-list.js';

describe('the list of files of a recording', () => {
    it('gives a file the icon of its type', () => {
        expect(attachmentIcon('Budget review.pdf')).toBe('fa-file-pdf');
        expect(attachmentIcon('NOTES.DOCX')).toBe('fa-file-word');
        expect(attachmentIcon('q3.final.xlsx')).toBe('fa-file-excel');
        expect(attachmentIcon('deck.pptx')).toBe('fa-file-powerpoint');
        expect(attachmentIcon('whiteboard.jpeg')).toBe('fa-file-image');
        expect(attachmentIcon('会议日程.txt')).toBe('fa-file-lines');
        expect(attachmentIcon('archive.tar.gz')).toBe('fa-file-zipper');
    });

    it('falls back to the plain file icon', () => {
        for (const name of ['README', '.env', 'data.unknown', 'trailing.', '', null, undefined]) {
            expect(attachmentIcon(name)).toBe('fa-file');
        }
    });

    it('shows every file of a short list and the first three of a longer one', () => {
        const items = [1, 2, 3, 4, 5];
        expect(FILES_SHOWN).toBe(3);
        expect(shownAttachments(items.slice(0, 3), false)).toEqual([1, 2, 3]);
        expect(shownAttachments(items, false)).toEqual([1, 2, 3]);
        expect(shownAttachments(items, true)).toEqual(items);
        expect(shownAttachments([], false)).toEqual([]);
    });
});
