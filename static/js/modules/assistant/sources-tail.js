/**
 * Conservative Markdown cleanup for a Sources section the model wrote itself.
 *
 * The HTML renderer removes such a tail only when it is a heading matching the
 * known source-heading names and everything after it is citation-like. This
 * module keeps the same rule for raw Markdown, without a DOM.
 */

// Models sometimes write their own Sources list in one of these names.
export const SOURCES_HEADING_RE = /^(sources?|references?|quellen|fuentes|fontes|источники|来源)\s*:?$/i;

// Backticks after the opening ones make inline code, not a code block
const FENCE_OPEN_RE = /^( {0,3})(`{3,}(?!.*`)|~{3,})/;
const FENCE_CLOSE_RE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
const BOLD_LINE_RE = /^ {0,3}(?:\*\*([^*\n]+)\*\*|__([^_\n]+)__)[ \t]*$/;
const SETEXT_UNDERLINE_RE = /^ {0,3}(?:=+|-+)[ \t]*$/;
const BLOCK_START_RE = /^ {0,3}(?:#{1,6}[ \t]|[-+*][ \t]|\d{1,9}[.)][ \t]|>|`{3,}|~{3,})/;
const RECORDING_LINK_RE = /\[[^\]\r\n]*\]\(\/recordings\/\d+(?:\?t=\d+)?\)/g;
const SEGMENT_CITE_RE = /\[S\d+(?:\s+"[^"\r\n]*")?\]/g;
const CITATION_TAIL_RE = /^[\d\s.,;:()\[\]@–—\-]*$/u;

const isBlank = (line) => /^[ \t]*$/.test(line);

function parseHeadingLine(line) {
    const atx = line.match(/^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$/);
    if (atx) {
        const text = (atx[2] || '').replace(/[ \t]+#+[ \t]*$/, '').trim();
        return { kind: 'atx', text };
    }
    const bold = line.match(BOLD_LINE_RE);
    if (bold) {
        const inner = bold[1] !== undefined ? bold[1] : bold[2];
        return { kind: 'bold', text: inner.trim() };
    }
    return null;
}

function scanLines(text) {
    const lines = [];
    let inFence = false;
    let marker = null;
    let indent = '';
    let start = 0;
    while (start < text.length) {
        let end = start;
        while (end < text.length && text[end] !== '\n' && text[end] !== '\r') end++;
        let next = end;
        if (text[end] === '\r' && text[end + 1] === '\n') next = end + 2;
        else if (text[end] === '\n' || text[end] === '\r') next = end + 1;
        const line = text.slice(start, end);
        let inCode = false;
        if (inFence) {
            inCode = true;
            const close = line.match(FENCE_CLOSE_RE);
            if (close && close[1][0] === marker[0] && close[1].length >= marker.length) {
                inFence = false;
                marker = null;
            }
        } else {
            const open = line.match(FENCE_OPEN_RE);
            if (open) {
                inCode = true;
                inFence = true;
                indent = open[1];
                marker = open[2];
            }
        }
        lines.push({ text: line, start, next, inCode });
        start = next;
    }
    return { lines, openFence: inFence ? indent + marker : '' };
}

function boldParagraphStandalone(lines, index) {
    if (index > 0 && !isBlank(lines[index - 1].text)) return false;
    const next = lines[index + 1];
    if (!next) return true;
    return isBlank(next.text) || BLOCK_START_RE.test(next.text);
}

function headingAt(lines, index) {
    const line = lines[index];
    const heading = parseHeadingLine(line.text);
    if (heading) {
        if (heading.kind === 'bold' && !boldParagraphStandalone(lines, index)) return null;
        return { ...heading, after: line.next };
    }
    const underline = lines[index + 1];
    if (!underline || underline.inCode || !SETEXT_UNDERLINE_RE.test(underline.text)) return null;
    if (!/^ {0,3}\S/.test(line.text)) return null;
    if (index > 0 && !isBlank(lines[index - 1].text) && !line.inCode) return null;
    const text = line.text.trim();
    return SOURCES_HEADING_RE.test(text) ? { kind: 'setext', text, after: underline.next } : null;
}

/**
 * Remove a trailing model-written Sources section when the heading matches
 * SOURCES_HEADING_RE and the rest is only citation-like text or recording
 * links. Returns the input unchanged when the conditions are not met.
 */
export function stripWrittenSourcesMarkdown(markdown) {
    const text = typeof markdown === 'string' ? markdown : '';
    if (!text) return text;
    const { lines } = scanLines(text);
    for (let i = lines.length - 1; i >= 0; i--) {
        const line = lines[i];
        if (line.inCode) continue;
        const heading = headingAt(lines, i);
        if (!heading || !SOURCES_HEADING_RE.test(heading.text)) continue;
        const tail = text.slice(heading.after)
            .replace(RECORDING_LINK_RE, '')
            .replace(SEGMENT_CITE_RE, '');
        if (!CITATION_TAIL_RE.test(tail)) return text;
        return text.slice(0, line.start).replace(/[ \t\r\n]+$/, '');
    }
    return text;
}

/**
 * Close a code block that the text leaves open, as an answer that was cut off
 * can. Text added after it would become part of the block.
 */
export function closeOpenFence(markdown) {
    const text = typeof markdown === 'string' ? markdown : '';
    const { openFence } = scanLines(text);
    return openFence ? text + (/[\r\n]$/.test(text) ? '' : '\n') + openFence : text;
}
