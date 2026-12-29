// The default tags and folder of an API token: when the fields are shown, the
// order of the tags and the text of the card. The dialogs themselves are
// covered by tests/e2e/test_token_upload_defaults_ui.py.
import { describe, expect, it } from 'vitest';
import { canUpload, chosenScopes, orderTags, uploadLabels } from './token-uploads.js';

describe('canUpload', () => {
    it('is true for full access and for the upload scope', () => {
        expect(canUpload(['full'])).toBe(true);
        expect(canUpload(['read', 'upload'])).toBe(true);
        expect(canUpload(undefined)).toBe(true);
    });
    it('is false for a token that cannot upload', () => {
        expect(canUpload(['read'])).toBe(false);
        expect(canUpload([])).toBe(false);
    });
});

describe('chosenScopes', () => {
    it('reads a preset and the ticked boxes', () => {
        expect(chosenScopes('read,write,upload', ['delete'])).toEqual(['read', 'write', 'upload']);
        expect(chosenScopes('custom', ['delete'])).toEqual(['delete']);
    });
});

describe('orderTags', () => {
    it('puts the chosen tags first, in their stored order', () => {
        const tags = [{ id: 1 }, { id: 2 }, { id: 3 }, { id: 4 }];
        expect(orderTags(tags, [3, 2]).map((t) => t.id)).toEqual([3, 2, 1, 4]);
        expect(tags.map((t) => t.id)).toEqual([1, 2, 3, 4]);
    });
});

describe('uploadLabels', () => {
    it('names the tags and the folder', () => {
        expect(uploadLabels({ default_tags: [{ name: 'Bedroom' }, { name: 'Pod' }], default_folder: { name: 'Home' } }))
            .toEqual({ tags: 'Bedroom, Pod', folder: 'Home' });
        expect(uploadLabels({})).toEqual({ tags: '', folder: '' });
    });
});
