import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

// Each frontend rule below has one owner. The app merges the composables into
// one template scope, so a second definition with the same name is shadowed by
// the later spread and goes stale unseen. These checks fail if a copy returns.

const ROOT = fileURLToPath(new URL('../../../../', import.meta.url));
const COMPOSABLES = fileURLToPath(new URL('./', import.meta.url));

const read = (path) => readFileSync(join(ROOT, path), 'utf8');

// Every source file under a directory, skipping tests and build output
function walk(dir, exts) {
    const out = [];
    for (const name of readdirSync(dir)) {
        if (name === 'node_modules' || name === 'dist') continue;
        const full = join(dir, name);
        if (statSync(full).isDirectory()) {
            out.push(...walk(full, exts));
        } else if (exts.some((ext) => name.endsWith(ext)) && !name.endsWith('.test.js')) {
            out.push(full);
        }
    }
    return out;
}

// Composable files that declare `const <name> =` or `function <name>(`
function definers(name) {
    const pattern = new RegExp(`(?:const|let|var)\\s+${name}\\s*=|function\\s+${name}\\s*\\(`);
    return walk(COMPOSABLES, ['.js'])
        .filter((file) => pattern.test(readFileSync(file, 'utf8')))
        .map((file) => relative(COMPOSABLES, file))
        .sort();
}

describe('one owner for each recording rule in the composables', () => {
    it.each([
        ['addTagToRecording', ['tags.js']],
        ['removeTagFromRecording', ['tags.js']],
        ['editRecordingTags', ['tags.js']],
        ['closeEditTagsModal', ['tags.js']],
        ['getRecordingTags', ['tags.js']],
        ['getAvailableTagsForRecording', ['tags.js']],
        ['bulkAssignFolder', ['bulk-operations.js']],
    ])('%s is defined only in %j', (name, owners) => {
        expect(definers(name)).toEqual(owners);
    });
});

describe('the edit recording modal stays removed', () => {
    const sources = [
        ...walk(join(ROOT, 'static/js'), ['.js']),
        ...walk(join(ROOT, 'templates'), ['.html']),
    ];

    it.each(['showEditModal', 'openEditModal', 'saveEdit', 'cancelEdit', 'openEditTagsModal', 'saveSummary', 'saveNotes'])(
        'no source file names %s',
        (name) => {
            const pattern = new RegExp(`\\b${name}\\b`);
            const hits = sources.filter((file) => pattern.test(readFileSync(file, 'utf8')));
            expect(hits.map((file) => relative(ROOT, file))).toEqual([]);
        },
    );

    it('no template includes the edit modal', () => {
        expect(read('templates/index.html')).not.toMatch(/modals\/edit-modal\.html/);
        expect(() => statSync(join(ROOT, 'templates/modals/edit-modal.html'))).toThrow();
    });

    it('no frontend code sends PUT to /api/recordings/<id>, a route the server does not have', () => {
        // A fetch of `/api/recordings/${id}` (nothing after the id) with method PUT
        const call = /fetch\(\s*`\/api\/recordings\/\$\{[^}]+\}`\s*,\s*\{(?:(?!fetch\()[\s\S]){0,400}?method:\s*['"]PUT['"]/;
        const hits = walk(join(ROOT, 'static/js'), ['.js'])
            .filter((file) => call.test(readFileSync(file, 'utf8')))
            .map((file) => relative(ROOT, file));
        expect(hits).toEqual([]);
    });
});
