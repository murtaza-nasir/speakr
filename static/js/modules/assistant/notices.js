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
    // Checked first: the pattern is slow on long runs of empty lines
    const match = text.includes('\u26A0') ? LEGACY_WARNING_RE.exec(text) : null;
    if (!match) return { content: text, warning: '' };
    return { content: text.slice(0, match.index), warning: match[1].trim() };
}

/**
 * Localized sentence for a structured turn notice, or '' for an unknown or
 * missing notice. In a saved note (`saved`) the advice for the chat is left out.
 */
export function noticeSentence(notice, t, { escapeDetail, saved = false } = {}) {
    if (!notice || typeof notice !== 'object') return '';
    const translate = typeof t === 'function' ? t : (key) => key;
    let sentence = '';
    if (notice.code === 'truncated') {
        sentence = translate(saved ? 'chatExport.noticeTruncated' : 'chat.responseTruncated');
    } else if (notice.code === 'stopped') {
        sentence = translate('chatExport.noticeStopped');
    } else if (notice.code === 'interrupted') {
        sentence = translate('chatExport.noticeInterrupted');
    } else if (notice.code === 'connection') {
        const detail = collapseWhitespace(notice.detail) || translate('chat.responseFailed');
        sentence = translate('chat.connectionEnded', { error: escapeDetail ? escapeDetail(detail) : detail });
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
