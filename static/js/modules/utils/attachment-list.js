/**
 * The list of files of a recording, as the recording page and the public
 * share page draw it: the icon of a file and the rows shown while the list
 * is folded.
 */

/** Rows shown before "Show all N files". */
export const FILES_SHOWN = 3;

const ICONS = [
    ['fa-file-pdf', ['pdf']],
    ['fa-file-word', ['doc', 'docx', 'odt', 'rtf', 'pages']],
    ['fa-file-excel', ['xls', 'xlsx', 'ods', 'csv', 'tsv', 'numbers']],
    ['fa-file-powerpoint', ['ppt', 'pptx', 'odp', 'key']],
    ['fa-file-image', ['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'heic', 'bmp', 'tif', 'tiff']],
    ['fa-file-audio', ['mp3', 'wav', 'm4a', 'ogg', 'flac', 'aac', 'opus']],
    ['fa-file-video', ['mp4', 'mov', 'webm', 'mkv', 'avi']],
    ['fa-file-zipper', ['zip', '7z', 'rar', 'gz', 'tar', 'bz2', 'xz']],
    ['fa-file-code', ['json', 'xml', 'html', 'htm', 'js', 'ts', 'py', 'yml', 'yaml', 'sql', 'sh']],
    ['fa-file-lines', ['txt', 'md', 'log']],
];
const ICON_OF = new Map(ICONS.flatMap(([icon, extensions]) => extensions.map((ext) => [ext, icon])));

/** The Font Awesome class for a file name, by its extension. */
export function attachmentIcon(filename) {
    const name = String(filename || '');
    const dot = name.lastIndexOf('.');
    const ext = dot > 0 ? name.slice(dot + 1).toLowerCase() : '';
    return ICON_OF.get(ext) || 'fa-file';
}

/** The rows of the list: all of them, or the first FILES_SHOWN while it is folded. */
export function shownAttachments(items, expanded) {
    return expanded || items.length <= FILES_SHOWN ? items : items.slice(0, FILES_SHOWN);
}
