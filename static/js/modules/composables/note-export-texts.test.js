/**
 * Every text of the dialog that saves a chat as a note is used, and every text
 * that is used exists, in all languages.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const filesIn = (dir, ending) => readdirSync(dir, { recursive: true }).map(String)
    .filter((name) => name.endsWith(ending) && !name.includes('.test.')).map((name) => join(dir, name));
const source = [...filesIn('static/js/modules', '.js'), 'static/js/app.modular.js', ...filesIn('templates', '.html')]
    .map((name) => readFileSync(name, 'utf8')).join('\n');
const dialog = readFileSync('templates/components/assistant/note-export-dialog.html', 'utf8');
// choice('mode', 'append', 'modeAppend') of the dialog's template
const choices = [...dialog.matchAll(/choice\('\w+', '\w+', '(\w+)'\)/g)].map((match) => match[1]);
const used = new Set([...[...source.matchAll(/chatExport\.(\w+)/g)].map((match) => match[1]), ...choices]);

describe('texts of the save-as-note dialog', () => {
    it.each(readdirSync('static/locales').filter((name) => name.endsWith('.json')))('%s', (name) => {
        const texts = Object.keys(JSON.parse(readFileSync(join('static/locales', name), 'utf8')).chatExport);
        const names = new Set(texts.map((key) => key.replace(/Plural$/, '')));
        expect([...names].filter((key) => !used.has(key))).toEqual([]);
        expect([...used].filter((key) => !names.has(key))).toEqual([]);
    });
});
