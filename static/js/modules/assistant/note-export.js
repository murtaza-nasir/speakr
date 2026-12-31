/**
 * Deterministic Markdown for saving an Ambrose recording chat as a note.
 *
 * Pure module: no DOM, Vue, fetch, storage, or live clock. The export
 * timestamp, locale, assistant name, labels, and existing notes are inputs.
 * Assistant Markdown is preserved. Titles, quotes and questions are plain text:
 * only what would change the formatting is escaped, so they stay readable in
 * the editor and are found by the search.
 */

import {
    CITE_MARK, PLACEHOLDER_RE, citationKey, formatClock, numberAnswer, priorNumbers, sourceTitle,
} from './citations.js';
import { normalizeLegacyWarning, noticeSentence } from './notices.js';
import { closeOpenFence, stripWrittenSourcesMarkdown } from './sources-tail.js';

export { normalizeLegacyWarning } from './notices.js';

export const MAX_NOTE_CHARS = 200000;

const LETTER_RE = /[\p{L}\p{N}]/u;

const collapseWhitespace = (value) => (value == null ? '' : String(value)).replace(/\s+/g, ' ').trim();

/** Count Unicode code points, matching the server's Python string length. */
export function codePointLength(text) {
    return [...(text == null ? '' : String(text))].length;
}

/**
 * One line of plain text as Markdown. The escapes are the ones that both
 * marked (the app) and Python-Markdown (md_to_html, public pages) know;
 * characters without a common escape are written as entities.
 */
function escapeLine(line) {
    let text = line
        .replace(/&(?=#?\w+;)/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/\\(?=[!-/:-@[-`{-~])/g, '\\\\')
        .replace(/[`*[\]]/g, '\\$&')
        // Inside a word (chat_max_tokens) an underscore is a plain character
        .replace(/_/g, (ch, at, all) => (LETTER_RE.test(all[at - 1] || '') && LETTER_RE.test(all[at + 1] || '') ? ch : '\\_'));
    if (text.split('~').length > 2) text = text.replace(/~/g, '&#126;');
    // The start of a line: code, heading, quote, list, rule, table
    text = text.replace(/^(?: {4,}| *\t\s*)/, '   ')
        .replace(/^(\s*)([#>])/, '$1\\$2')
        .replace(/^(\s*)([-+])(?=[\s-]|$)/, '$1\\$2')
        .replace(/^(\s*\d+)([.)])(?=\s|$)/, '$1\\$2')
        .replace(/^(\s*)=(?==*\s*$)/, '$1&#61;');
    if (text.includes('|') && /^[\s|:-]+$/.test(text)) text = text.replace('-', '\\-');
    return text;
}

/** Plain text as Markdown that shows the same text. */
export function escapeInline(value) {
    const text = value == null ? '' : String(value);
    return text.replace(/\r\n?/g, '\n').split('\n').map(escapeLine).join('\n');
}

const escapeOneLine = (value) => escapeInline(collapseWhitespace(value));

/**
 * Join an exported block with existing notes.
 * Empty or whitespace-only existing notes become just the block for every
 * mode. Otherwise append/prepend normalize only the seam's CR/LF run.
 */
export function joinWithExistingNotes(existingNotes, block, mode = 'append') {
    const existing = existingNotes == null ? '' : String(existingNotes);
    const exported = block == null ? '' : String(block);
    if (!/\S/.test(existing)) return exported;
    if (mode === 'replace') return exported;
    if (mode === 'prepend') return exported + '\n\n' + existing.replace(/^[\r\n]+/, '');
    return existing.replace(/[\r\n]+$/, '') + '\n\n' + exported;
}

function formatWhen(now, locale) {
    const date = now instanceof Date ? now : new Date(now);
    if (Number.isNaN(date.getTime())) throw new TypeError('buildChatNote: now must be a valid date');
    const options = {
        year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    };
    let tag = typeof locale === 'string' && locale.trim() ? locale : undefined;
    if (tag) {
        try {
            tag = Intl.getCanonicalLocales(tag)[0];
        } catch (_) {
            tag = undefined;
        }
    }
    return new Intl.DateTimeFormat(tag, options).format(date);
}

function formatQuestion(content) {
    if (typeof content !== 'string') return '';
    const lines = content.replace(/\r\n?/g, '\n').split('\n')
        .map((line) => line.trimEnd());
    let start = 0;
    let end = lines.length;
    while (start < end && lines[start] === '') start++;
    while (end > start && lines[end - 1] === '') end--;
    if (start === end) return '';
    return lines.slice(start, end).map((line) => (line === '' ? '>' : '> ' + escapeInline(line))).join('\n');
}

function isUsableQuestion(message) {
    return !!message && message.role === 'user' && typeof message.content === 'string' &&
        message.content.trim() !== '';
}

function pairQuestions(messages) {
    const paired = new Map();
    const pending = [];
    for (let i = 0; i < messages.length; i++) {
        const message = messages[i];
        if (!message || typeof message !== 'object') continue;
        if (message.role === 'user') {
            if (isUsableQuestion(message)) pending.push(i);
        } else if (message.role === 'assistant') {
            const questionIndex = pending.pop();
            if (questionIndex !== undefined) paired.set(i, questionIndex);
        }
    }
    return paired;
}

function prepareAssistantContent(raw) {
    const text = (typeof raw === 'string' ? raw : '').replace(/\r\n?/g, '\n').trimEnd();
    const legacy = normalizeLegacyWarning(text);
    const content = closeOpenFence(stripWrittenSourcesMarkdown(legacy.content.trimEnd()).trimEnd());
    return { content, legacyWarning: legacy.warning };
}

/** The text of an answer that can be saved, or null for an unfinished, failed or empty one. */
export function savableAnswer(message) {
    if (!message || message.role !== 'assistant' || message.failed === true || message.streaming === true) return null;
    const prepared = prepareAssistantContent(message.content);
    return prepared.content.trim() ? prepared : null;
}

function resolvePlaceholders(text, occurrences) {
    let output = String(text || '').replace(PLACEHOLDER_RE, (_match, index) => {
        const occurrence = occurrences[Number(index)];
        return occurrence ? `[${occurrence.n}]` : '';
    });
    if (output.includes(CITE_MARK)) output = output.split(CITE_MARK).join('');
    return output;
}

function advancePrior(prior, sources) {
    const numbers = new Map(prior && prior.numbers ? prior.numbers : []);
    let next = prior && Number.isInteger(prior.next) ? prior.next : 1;
    for (const source of sources || []) {
        if (!source || !Number.isInteger(source.n)) continue;
        const key = citationKey(source);
        if (!numbers.has(key)) numbers.set(key, source.n);
        if (source.n >= next) next = source.n + 1;
    }
    return { numbers, next };
}

function firstLibrarySeeks(occurrences) {
    const seeks = new Map();
    for (const occurrence of occurrences || []) {
        if (!occurrence || occurrence.kind !== 'library' || seeks.has(occurrence.n)) continue;
        if (occurrence.seconds === null || occurrence.seconds === undefined) continue;
        const seconds = Math.floor(Number(occurrence.seconds));
        if (Number.isFinite(seconds)) seeks.set(occurrence.n, seconds);
    }
    return seeks;
}

function formatSourceLine(source, seeks, t) {
    if (!source) return '';
    if (source.kind === 'library') {
        if (source.available === false) return `- [${source.n}] ${escapeOneLine(t('chatHistory.unavailableSource'))}`;
        const title = escapeInline(collapseWhitespace(sourceTitle(source)));
        const id = encodeURIComponent(String(source.recording_id == null ? '' : source.recording_id));
        const seconds = seeks.get(source.n);
        const href = '/recordings/' + id + (seconds === undefined ? '' : '?t=' + seconds);
        return `- [${source.n}] [${title}](${href})`;
    }
    const time = source.start_time !== null && source.start_time !== undefined
        ? formatClock(source.start_time) : '';
    const speaker = escapeOneLine(source.speaker);
    const quoteText = escapeOneLine(source.quote);
    const quote = quoteText ? `"${quoteText}"` : '';
    const head = [time, speaker].filter(Boolean).join(' ');
    const body = [head, quote].filter(Boolean).join(': ');
    const labelRaw = source.verified ? t('chatExport.quoteVerified') : t('chat.quoteNotFound');
    const label = labelRaw == null ? '' : String(labelRaw);
    let line = `- [${source.n}]`;
    if (body) line += ' ' + body;
    if (label) line += ` (${label})`;
    return line;
}

function formatSourceList(sources, occurrences, t) {
    const seeks = firstLibrarySeeks(occurrences);
    return sources.map((source) => formatSourceLine(source, seeks, t)).join('\n');
}

function noticeForTurn(message, legacyWarning, t) {
    const sentence = noticeSentence(message.notice, t, { escapeDetail: escapeOneLine, saved: true });
    const text = collapseWhitespace(sentence || legacyWarning).replace(/^\u26A0\uFE0F?\s*/, '');
    return text ? `_⚠️ ${text}_` : '';
}

/** The question as a quote, then the answer, its notice and its sources. */
function buildExchange(questionContent, answer, notice, sourceText, t) {
    const parts = [formatQuestion(questionContent), answer, notice];
    if (sourceText) parts.push(`**${collapseWhitespace(t('chat.sources'))}**`, sourceText);
    return parts.filter(Boolean).join('\n\n');
}

/**
 * Build the exported block and the joined result.
 *
 * opts: {messages, assistantName, scope, selectedIndex, now, locale, t,
 * existingNotes, mode}. scope is `whole` (default) or `selected`.
 * Returns {block, result, characterCount, overLimit, includedCount,
 * excludedCount}; excludedCount is the number of unfinished, failed or empty
 * answers left out. Does not mutate opts or its messages.
 */
export function buildChatNote(opts = {}) {
    const t = typeof opts.t === 'function' ? opts.t : (key) => key;
    const messages = Array.isArray(opts.messages) ? opts.messages : [];
    const selected = opts.scope === 'selected';
    const selectedIndex = opts.selectedIndex;
    const validSelected = selected && Number.isInteger(selectedIndex) &&
        selectedIndex >= 0 && selectedIndex < messages.length;
    const paired = pairQuestions(messages);

    const indices = selected
        ? (validSelected ? [selectedIndex] : [])
        : messages.map((_m, i) => i).filter((i) => messages[i] && messages[i].role === 'assistant');
    let prior = validSelected ? priorNumbers(messages, selectedIndex) : null;
    const exchanges = [];
    let excludedCount = 0;

    for (const index of indices) {
        const message = messages[index];
        const prepared = savableAnswer(message);
        if (!prepared) {
            excludedCount += 1;
            continue;
        }
        const numbered = numberAnswer(prepared.content, message.segmentSources, prior, message.librarySources);
        if (!selected) prior = advancePrior(prior, numbered.sources);
        const questionIndex = paired.get(index);
        exchanges.push(buildExchange(
            questionIndex === undefined ? '' : messages[questionIndex].content,
            resolvePlaceholders(numbered.text, numbered.occurrences),
            noticeForTurn(message, prepared.legacyWarning, t),
            formatSourceList(numbered.sources, numbered.occurrences, t),
            t,
        ));
    }

    const heading = '## ' + t('chatExport.heading', {
        name: escapeOneLine(opts.assistantName) || 'Ambrose', when: formatWhen(opts.now, opts.locale),
    });
    const block = [heading, ...exchanges].join('\n\n').split(CITE_MARK).join('');
    const result = joinWithExistingNotes(opts.existingNotes, block, opts.mode);
    const characterCount = codePointLength(result);
    return {
        block,
        result,
        characterCount,
        overLimit: characterCount > MAX_NOTE_CHARS,
        includedCount: exchanges.length,
        excludedCount,
    };
}
