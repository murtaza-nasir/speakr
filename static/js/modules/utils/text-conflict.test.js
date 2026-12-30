import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { askAboutNewerText, createTextEdit, saveError, saveOnVersion, versionOf } from './text-conflict.js';

const changed = (version) => saveError({ error: 'Changed', code: 'text_changed', versions: { summary: version } }, '');

// A server with one stored text; its version is 'v:' and the text.
function server(text) {
    const store = { text, sent: [] };
    store.send = async (id, field, value, base) => {
        store.sent.push([id, value, base]);
        if (base !== undefined && base.replace(/^over:/, '') !== `v:${store.text}` && value !== store.text) throw changed(`v:${store.text}`);
        store.text = value;
        return { text_versions: { [field]: `v:${value}` } };
    };
    return store;
}

function edit(store, answers = [], text = store.text) {
    const saved = [];
    const ask = vi.fn(async () => answers.shift());
    const api = createTextEdit({ recordingId: 5, field: 'summary', text, version: `v:${text}`, send: store.send, ask,
        onSaved: (id, field, value) => saved.push([id, field, value]) });
    return { ...api, ask, saved };
}

describe('one edit of a text', () => {
    it('saves each change on the version the one before stored', async () => {
        const store = server('a');
        const e = edit(store);
        // The autosave is still under way when Save is pressed
        const first = e.autosave('ab');
        const second = e.save('abc');
        expect([await first, await second]).toEqual(['saved', 'saved']);
        expect(store.sent).toEqual([[5, 'ab', 'v:a'], [5, 'abc', 'v:ab']]);
        expect(e.saved).toEqual([[5, 'summary', 'ab'], [5, 'summary', 'abc']]);
        expect(e.ask).not.toHaveBeenCalled();
    });

    it('sends nothing for a text that did not change, so a newer one stays', async () => {
        const store = server('a');
        const e = edit(store);
        store.text = 'newer';
        expect(await e.save('a')).toBe('saved');
        expect(store.sent).toEqual([]);
        expect(store.text).toBe('newer');
    });

    it('replaces the newer text only when the user says so', async () => {
        const store = server('a');
        const e = edit(store, ['replace']);
        store.text = 'newer';
        expect(await e.save('mine')).toBe('saved');
        expect(store.sent.map((s) => s[2])).toEqual(['v:a', 'over:v:newer']);
        expect(store.text).toBe('mine');
    });

    it('asks once in the autosave and then waits for Save', async () => {
        const store = server('a');
        const e = edit(store, ['keep', 'load']);
        store.text = 'newer';
        expect(await e.autosave('mine')).toBe('keep');
        expect(await e.autosave('mine 2')).toBe('keep');
        expect(e.ask).toHaveBeenCalledTimes(1);
        expect(await e.save('mine 3')).toBe('load');
        expect(store.text).toBe('newer');
        expect(e.saved).toEqual([]);
    });

    it('stores the earlier text again on Cancel, only after an autosave', async () => {
        const store = server('a');
        await edit(store).revert();
        expect(store.sent).toEqual([]);
        const e = edit(store);
        await e.autosave('ab');
        expect(await e.revert()).toBe('saved');
        expect(store.text).toBe('a');
    });

    it('leaves the text of somebody else alone on Cancel, without a question', async () => {
        const store = server('a');
        const e = edit(store);
        await e.autosave('ab');
        store.text = 'theirs';
        expect(await e.revert()).toBe('load');
        expect(store.text).toBe('theirs');
        expect(e.ask).not.toHaveBeenCalled();
    });

    it('goes on after a failed save', async () => {
        const store = server('a');
        const send = store.send;
        let fail = true;
        store.send = async (...args) => { if (fail) { fail = false; throw new Error('offline'); } return send(...args); };
        const e = edit(store);
        await expect(e.save('ab')).rejects.toThrow('offline');
        expect(await e.save('ab')).toBe('saved');
    });
});

describe('saveOnVersion', () => {
    it('asks again when the text changes once more', async () => {
        const versions = ['v2', 'v3'];
        const seen = [];
        const result = await saveOnVersion('summary', 'v1', async (base) => {
            seen.push(base);
            if (versions.length) throw changed(versions.shift());
            return 'done';
        }, async () => 'replace');
        expect(seen).toEqual(['v1', 'over:v2', 'over:v3']);
        expect(result).toEqual({ outcome: 'saved', data: 'done' });
    });

    it('passes other errors on', async () => {
        await expect(saveOnVersion('summary', 'v1', async () => { throw saveError({ error: 'No access', code: 'x' }, ''); }))
            .rejects.toThrow('No access');
    });
});

describe('the question', () => {
    let saved;
    beforeEach(() => { saved = globalThis.window; });
    afterEach(() => { globalThis.window = saved; });
    const answer = (value) => { globalThis.window = { confirmDialog: vi.fn(async () => value) }; };

    it('has three answers in an open editor', async () => {
        for (const [given, outcome] of [[true, 'replace'], ['alternate', 'load'], [false, 'keep']]) {
            answer(given);
            expect(await askAboutNewerText()).toBe(outcome);
        }
    });

    it('has two once the editor is closed', async () => {
        for (const [given, outcome] of [[true, 'replace'], [false, 'load']]) {
            answer(given);
            expect(await askAboutNewerText({ closed: true })).toBe(outcome);
            expect(window.confirmDialog.mock.calls[0][0].alternateLabel).toBeUndefined();
        }
    });
});

it('has no version for a recording that came without them', () => {
    expect(versionOf({ summary: 'a' }, 'summary')).toBeUndefined();
    expect(versionOf(null, 'summary')).toBeUndefined();
});
