/**
 * An edit does not replace a newer text unnoticed (src/services/edit_conflicts.py).
 *
 * The server refuses an edit with a 409 (`text_changed`) when the stored text
 * is not the version the edit started from. The user then decides: keep
 * editing, load the newer text, or save over it.
 */

const t = (key, params) => (typeof window !== 'undefined' && window.i18n ? window.i18n.t(key, params) : key);

/** The Error of a refused save, with the server's code and the stored versions. */
export function saveError(data, fallbackMessage) {
    const error = new Error((data && data.error) || fallbackMessage);
    error.code = data && data.code;
    error.versions = (data && data.versions) || {};
    return error;
}

/** The version of a text the page was sent, or undefined (an older reply, an incognito recording). */
export function versionOf(recording, field) {
    return recording && recording.text_versions ? recording.text_versions[field] : undefined;
}

/**
 * Ask what happens to an edit of a text that changed meanwhile: 'replace',
 * 'load' or 'keep'. Once the editor is gone (`closed`) the edit cannot be
 * kept open.
 */
export async function askAboutNewerText({ closed = false } = {}) {
    const load = t('textChanged.load');
    const answer = await window.confirmDialog({
        title: t('textChanged.title'),
        message: t('textChanged.message'),
        confirmLabel: t('textChanged.replace'),
        danger: true,
        focusCancel: true,
        ...(closed ? { cancelLabel: load } : { cancelLabel: t('textChanged.keepEditing'), alternateLabel: load }),
    });
    if (answer === true) return 'replace';
    return closed || answer === 'alternate' ? 'load' : 'keep';
}

/**
 * Save an edit made on version `base`. `send(base)` sends it and rejects with
 * a saveError. Resolves to { outcome: 'saved', data }, or to { outcome: 'load' }
 * or { outcome: 'keep' } when the user did not save over the newer text.
 */
export async function saveOnVersion(field, base, send, ask = askAboutNewerText) {
    for (;;) {
        try {
            return { outcome: 'saved', data: await send(base) };
        } catch (error) {
            if (error.code !== 'text_changed') throw error;
            const outcome = await ask();
            if (outcome !== 'replace') return { outcome };
            // Tells the server that the newer text is replaced on purpose, so its history keeps it
            base = `over:${error.versions[field]}`;
        }
    }
}

/**
 * One edit of a summary or of notes, from opening the editor to closing it.
 * The saves (the autosave and the Save button) run one after the other, each
 * on the version the one before it stored.
 *
 * send(recordingId, field, text, base) stores the text and resolves to the
 * recording of the reply; onSaved(recordingId, field, text, recording) is
 * called after each save.
 */
export function createTextEdit({ recordingId, field, text, version, send, onSaved, ask = askAboutNewerText }) {
    const original = text || '';
    let stored = original;
    let base = version;
    let heldBack = false;
    let queue = Promise.resolve();

    const store = async (value, askUser) => {
        if (value === stored) return 'saved';
        const { outcome, data } = await saveOnVersion(field, base, (on) => send(recordingId, field, value, on), askUser);
        if (outcome !== 'saved') return outcome;
        stored = value;
        base = versionOf(data, field);
        if (onSaved) onSaved(recordingId, field, value, data || {});
        return outcome;
    };
    const inTurn = (work) => {
        const result = queue.then(work);
        queue = result.catch(() => {});
        return result;
    };

    return {
        recordingId,
        /** Save the text: 'saved', 'load' or 'keep'; rejects when the save failed. */
        save: (value, { closed = false } = {}) => inTurn(() => {
            heldBack = false;
            return store(value, () => ask({ closed }));
        }),
        /** The same for the autosave, which asks once and then waits for the Save button. */
        autosave: (value) => inTurn(async () => {
            if (heldBack) return 'keep';
            const outcome = await store(value, () => ask({}));
            heldBack = outcome === 'keep';
            return outcome;
        }),
        /** Cancel: the text from before the edit is stored again when an autosave replaced it. */
        revert: () => inTurn(() => store(original, async () => 'load')),
        original,
    };
}
