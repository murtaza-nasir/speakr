/**
 * Notices for partial assistant answers: structured turn notices and the
 * legacy inline warning block. Pure string helpers without DOM access.
 */

const LEGACY_WARNING_RE = /(?:\r\n|\n|\r)(?:[ \t]*(?:\r\n|\n|\r))+_([ \t]*\u26A0\uFE0F?[^\r\n]*)_[ \t]*(?:(?:\r\n|\n|\r)[ \t]*)*$/;

const collapseWhitespace = (value) => (value == null ? '' : String(value)).replace(/\s+/g, ' ').trim();

/**
 * Detect the app's legacy trailing inline warning (`\n\n_⚠️ ..._`).
 * Returns the remaining content and the warning text, or the unchanged
 * content and an empty warning when the ending is not exactly that block.
 */
export function normalizeLegacyWarning(content) {
    const text = content == null ? '' : String(content);
    const match = LEGACY_WARNING_RE.exec(text);
    if (!match) return { content: text, warning: '' };
    return { content: text.slice(0, match.index), warning: match[1].trim() };
}

/**
 * Localized sentence for a structured turn notice, or '' for an unknown or
 * missing notice. `escapeDetail` optionally escapes the connection detail.
 */
export function noticeSentence(notice, t, escapeDetail) {
    if (!notice || typeof notice !== 'object') return '';
    const translate = typeof t === 'function' ? t : (key) => key;
    let sentence = '';
    if (notice.code === 'truncated') {
        sentence = translate('chatExport.noticeTruncated');
    } else if (notice.code === 'stopped') {
        sentence = translate('chatExport.noticeStopped');
    } else if (notice.code === 'connection') {
        const rawDetail = collapseWhitespace(notice.detail);
        let detail = rawDetail
            ? (typeof escapeDetail === 'function' ? escapeDetail(rawDetail) : rawDetail)
            : '';
        detail = collapseWhitespace(detail);
        sentence = detail
            ? translate('chatExport.noticeConnection', { detail })
            : translate('chatExport.noticeConnectionNoDetail');
    } else {
        return '';
    }
    return collapseWhitespace(sentence);
}

/**
 * Answer text without a confidently recognized legacy inline warning block.
 * Other messages are returned unchanged, and the input object is not mutated.
 */
export function answerContent(message) {
    if (!message || typeof message !== 'object') return '';
    if (message.role !== 'assistant') return typeof message.content === 'string' ? message.content : '';
    const raw = typeof message.content === 'string' ? message.content : '';
    return normalizeLegacyWarning(raw).content;
}

/**
 * Readable plain-text notice line for an assistant answer with content:
 * `⚠️ <localized structured notice>` or the recognized legacy warning text.
 */
export function answerNotice(message, t) {
    if (!message || typeof message !== 'object' || message.role !== 'assistant') return '';
    const content = answerContent(message);
    if (!content.trim()) return '';
    const sentence = noticeSentence(message.notice, t);
    if (sentence) return '⚠️ ' + sentence;
    return normalizeLegacyWarning(typeof message.content === 'string' ? message.content : '').warning;
}
