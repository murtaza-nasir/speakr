// The default tags and folder of an API token (Account > API tokens): the
// fields of the create dialog and of the edit dialog, and the line on a card.

/** Whether a token with these scopes can upload, so that defaults have an effect. */
export function canUpload(scopes) {
    const list = scopes || ['full'];
    return list.includes('full') || list.includes('upload');
}

/** The scopes of the create form: a preset, or the ticked boxes for Custom. */
export function chosenScopes(preset, ticked) {
    return preset === 'custom' ? ticked : preset.split(',');
}

/** The tags with the chosen ones first, in their stored order, which decides
 *  whose transcription options apply. */
export function orderTags(tags, chosenIds) {
    const rank = new Map(chosenIds.map((id, index) => [id, index]));
    const place = (tag) => (rank.has(tag.id) ? rank.get(tag.id) : chosenIds.length);
    return [...tags].sort((a, b) => place(a) - place(b));
}

function elements(root) {
    return {
        tags: root.querySelector('[data-upload-tags]'),
        empty: root.querySelector('[data-upload-no-tags]'),
        folder: root.querySelector('[data-upload-folder]'),
        folderRow: root.querySelector('[data-upload-folder-row]'),
    };
}

/** Fill the fields in root. defaults: default_tags and default_folder of the token. */
export function fillUploadFields(root, { tags, folders, foldersEnabled }, defaults = {}) {
    const el = elements(root);
    const doc = root.ownerDocument;
    const chosen = (defaults.default_tags || []).map((tag) => tag.id);
    el.tags.replaceChildren(...orderTags(tags, chosen).map((tag) => {
        const label = doc.createElement('label');
        label.className = 'flex items-center gap-2 text-sm text-[var(--text-secondary)]';
        const box = doc.createElement('input');
        box.type = 'checkbox';
        box.className = 'checkbox';
        box.value = String(tag.id);
        box.checked = chosen.includes(tag.id);
        const name = doc.createElement('span');
        name.className = 'truncate';
        name.textContent = tag.group_name ? `${tag.name} (${tag.group_name})` : tag.name;
        label.append(box, name);
        return label;
    }));
    el.tags.classList.toggle('hidden', !tags.length);
    el.empty.classList.toggle('hidden', !!tags.length);
    el.folderRow.classList.toggle('hidden', !foldersEnabled);
    while (el.folder.options.length > 1) el.folder.remove(1);
    for (const folder of foldersEnabled ? folders : []) {
        const option = doc.createElement('option');
        option.value = String(folder.id);
        option.textContent = folder.group_name ? `${folder.name} (${folder.group_name})` : folder.name;
        el.folder.append(option);
    }
    el.folder.value = defaults.default_folder ? String(defaults.default_folder.id) : '';
    if (el.folder.selectedIndex < 0) el.folder.value = '';
}

/** The request fields for what is chosen in root. The folder is left out while
 *  folders are off, so that a stored folder stays as it is. */
export function readUploadFields(root, foldersEnabled) {
    const el = elements(root);
    const body = {
        default_tag_ids: Array.from(el.tags.querySelectorAll('input:checked')).map((box) => Number(box.value)),
    };
    if (foldersEnabled) body.default_folder_id = el.folder.value ? Number(el.folder.value) : null;
    return body;
}

/** The names shown on the card of a token: its tags, then its folder. */
export function uploadLabels(token) {
    return {
        tags: (token.default_tags || []).map((tag) => tag.name).join(', '),
        folder: token.default_folder ? token.default_folder.name : '',
    };
}
