/**
 * Deterministic Markdown for saving an Ambrose recording chat as a note.
 *
 * Pure module: no DOM, Vue, fetch, storage, or live clock. The export
 * timestamp, locale, assistant name, labels, and existing notes are inputs.
 * Assistant Markdown is preserved; generated fields and user questions are
 * escaped so they cannot become Markdown or HTML structure.
 */

import {
    CITE_MARK, PLACEHOLDER_RE, citationKey, formatClock, numberAnswer, priorNumbers, sourceTitle,
} from './citations.js';
import { stripWrittenSourcesMarkdown } from './sources-tail.js';

export const MAX_NOTE_CHARS = 200000;

const ASCII_PUNCTUATION_RE = /[!"#$%&'()*+,\-.\/:;<=>?@\[\\\]^_`{|}~]/g;
const LEGACY_WARNING_RE = /(?:\r\n|\n|\r)(?:[ \t]*(?:\r\n|\n|\r))+_([ \t]*\u26A0\uFE0F?[^\r\n]*)_[ \t]*(?:(?:\r\n|\n|\r)[ \t]*)*$/;

const collapseWhitespace = (value) => (value == null ? '' : String(value)).replace(/\s+/g, ' ').trim();

/** Count Unicode code points, matching the server's Python string length. */
export function codePointLength(text) {
    return [...(text == null ? '' : String(text))].length;
}

/**
 * Escape an untrusted inline value: normalize line endings, then
 * backslash-escape every CommonMark ASCII punctuation character.
 */
export function escapeInline(value) {
    const text = value == null ? '' : String(value);
    return text.replace(/\r\n?/g, '\n').replace(ASCII_PUNCTUATION_RE, (ch) => '\\' + ch);
}

const escapeOneLine = (value) => escapeInline(collapseWhitespace(value));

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
    const tag = typeof locale === 'string' && locale.trim() ? locale : undefined;
    try {
        return new Intl.DateTimeFormat(tag, options).format(date);
    } catch (_) {
        return new Intl.DateTimeFormat(undefined, options).format(date);
    }
}

function formatQuestion(content) {
    if (typeof content !== 'string') return '';
    const lines = content.replace(/\r\n?/g, '\n').split('\n')
        .map((line) => line.replace(/[ \t]+$/, ''));
    let start = 0;
    let end = lines.length;
    while (start < end && lines[start] === '') start++;
    while (end > start && lines[end - 1] === '') end--;
    if (start === end) return '';
    return lines.slice(start, end).map((line) => (line === '' ? '>' : '> ' + escapeInline(line))).join('\n');
}

function blockquoteText(text) {
    return String(text == null ? '' : text).replace(/\r\n?/g, '\n').split('\n')
        .map((line) => (line === '' ? '>' : '> ' + line)).join('\n');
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
    return { paired, unpairedQuestions: pending.length };
}

function prepareAssistantContent(raw) {
    let content = (typeof raw === 'string' ? raw : '').replace(/\r\n?/g, '\n').replace(/\s+$/, '');
    const legacy = normalizeLegacyWarning(content);
    content = legacy.content.replace(/\s+$/, '');
    content = stripWrittenSourcesMarkdown(content).replace(/\s+$/, '');
    return { content, legacyWarning: legacy.warning };
}

function classifyAssistant(message) {
    if (!message || message.role !== 'assistant') return { status: 'ignored' };
    if (message.failed === true) return { status: 'failed' };
    if (message.streaming === true) return { status: 'streaming' };
    const prepared = prepareAssistantContent(message.content);
    if (!prepared.content.trim()) return { status: 'stoppedEmpty' };
    return { status: 'eligible', ...prepared };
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
    const notice = message && message.notice;
    let sentence = '';
    if (notice && typeof notice === 'object') {
        if (notice.code === 'truncated') sentence = t('chatExport.noticeTruncated');
        else if (notice.code === 'stopped') sentence = t('chatExport.noticeStopped');
        else if (notice.code === 'connection') {
            const detail = escapeOneLine(notice.detail);
            sentence = detail
                ? t('chatExport.noticeConnection', { detail })
                : t('chatExport.noticeConnectionNoDetail');
        }
    }
    if (!sentence && legacyWarning) sentence = legacyWarning;
    const text = collapseWhitespace(sentence);
    return text ? blockquoteText(text) : '';
}

function metadataLines(opts, selected) {
    const lines = [];
    const recordingLabel = collapseWhitespace(opts.t('chatExport.recordingLabel'));
    if (recordingLabel) {
        const rawTitle = collapseWhitespace(opts.targetTitle);
        const title = rawTitle || collapseWhitespace(opts.t('common.untitled'));
        if (title) {
            const prefix = recordingLabel.endsWith(':') ? recordingLabel : recordingLabel + ':';
            lines.push(`${prefix} ${escapeInline(title)}`);
        }
    }
    const scopeKey = selected ? 'chatExport.scopeSelectedAnswer' : 'chatExport.scopeWholeChat';
    const scopeText = collapseWhitespace(opts.t(scopeKey));
    if (scopeText) {
        if (/^[^:\n]+:/.test(scopeText)) {
            lines.push(scopeText);
        } else {
            const rawLabel = opts.t('chatExport.scopeLabel');
            const labelText = rawLabel && rawLabel !== 'chatExport.scopeLabel' ? collapseWhitespace(rawLabel) : '';
            const label = labelText || 'Scope';
            const prefix = label.endsWith(':') ? label : label + ':';
            lines.push(`${prefix} ${scopeText}`);
        }
    }
    return lines;
}

function buildExchange(questionContent, prepared, notice, sourceText, opts, assistantName) {
    const parts = [];
    const question = formatQuestion(questionContent);
    if (question) {
        const rawYou = opts.t('chatExport.youLabel');
        const youLabel = rawYou && rawYou !== 'chatExport.youLabel' ? collapseWhitespace(rawYou) : 'You';
        parts.push(`**${youLabel}:**`);
        parts.push(question);
    }
    parts.push(`**${assistantName}:**`);
    parts.push(prepared.content);
    if (notice) parts.push(notice);
    if (sourceText) {
        const rawSources = opts.t('chat.sources');
        const sourcesLabel = rawSources === 'chat.sources' ? 'Sources' : collapseWhitespace(rawSources);
        if (sourcesLabel) parts.push(`**${sourcesLabel}**`);
        parts.push(sourceText);
    }
    return parts.join('\n\n');
}

/**
 * Build the exported block and the joined result.
 *
 * opts: {messages, targetTitle, assistantName, scope, selectedIndex, now,
 * locale, t, existingNotes, mode}. scope is `whole` (default) or `selected`.
 * Returns {block, result, characterCount, overLimit, includedCount, warnings,
 * snapshotHasStreaming}; warnings fields are streaming, failed, stoppedEmpty,
 * unpairedQuestions, and thinking. Does not mutate opts or its messages.
 */
export function buildChatNote(opts = {}) {
    const t = typeof opts.t === 'function' ? opts.t : (key) => key;
    const callOpts = { ...opts, t };
    const messages = Array.isArray(opts.messages) ? opts.messages : [];
    const assistantName = collapseWhitespace(opts.assistantName) || 'Ambrose';
    const selected = opts.scope === 'selected' || opts.scope === 'selectedAnswer' ||
        opts.scope === 'selected-answer';
    const selectedIndex = opts.selectedIndex;
    const validSelected = selected && Number.isInteger(selectedIndex) &&
        selectedIndex >= 0 && selectedIndex < messages.length;
    const when = formatWhen(opts.now, opts.locale);
    const heading = '## ' + t('chatExport.heading', { name: assistantName, when });
    const meta = metadataLines(callOpts, selected);

    const snapshotHasStreaming = messages.some((m) => m && m.role === 'assistant' && m.streaming === true);
    const { paired, unpairedQuestions } = pairQuestions(messages);
    const warnings = { streaming: 0, failed: 0, stoppedEmpty: 0, unpairedQuestions: 0, thinking: 0 };
    if (!selected) warnings.unpairedQuestions = unpairedQuestions;

    const indices = selected
        ? (validSelected ? [selectedIndex] : [])
        : messages.map((_m, i) => i).filter((i) => messages[i] && messages[i].role === 'assistant');
    let prior = selected && validSelected ? priorNumbers(messages, selectedIndex) : null;
    const exchanges = [];
    let includedCount = 0;

    for (const index of indices) {
        const message = messages[index];
        const info = classifyAssistant(message);
        if (info.status !== 'eligible') {
            if (info.status === 'streaming' || info.status === 'failed' || info.status === 'stoppedEmpty') {
                warnings[info.status] += 1;
            }
            continue;
        }
        if (message.thinking != null && String(message.thinking).trim() !== '') warnings.thinking += 1;
        const numbered = numberAnswer(info.content, message.segmentSources, prior);
        if (!selected) prior = advancePrior(prior, numbered.sources);
        const answer = resolvePlaceholders(numbered.text, numbered.occurrences);
        const questionIndex = paired.get(index);
        const questionContent = questionIndex === undefined ? '' : messages[questionIndex].content;
        const notice = noticeForTurn(message, info.legacyWarning, t);
        const sourceText = numbered.sources.length
            ? formatSourceList(numbered.sources, numbered.occurrences, t) : '';
        exchanges.push(buildExchange(questionContent, { content: answer }, notice, sourceText, callOpts, assistantName));
        includedCount += 1;
    }

    const sections = [heading];
    if (meta.length) sections.push(meta.join('\n'));
    for (const exchange of exchanges) {
        sections.push('---');
        sections.push(exchange);
    }
    let block = sections.join('\n\n');
    if (block.includes(CITE_MARK)) block = block.split(CITE_MARK).join('');

    const result = joinWithExistingNotes(opts.existingNotes, block, opts.mode);
    const characterCount = codePointLength(result);
    return {
        block,
        result,
        characterCount,
        overLimit: characterCount > MAX_NOTE_CHARS,
        includedCount,
        warnings,
        snapshotHasStreaming,
    };
}
