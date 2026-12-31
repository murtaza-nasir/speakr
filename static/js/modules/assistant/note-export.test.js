/**
 * Deterministic Markdown export of an Ambrose recording chat as a note.
 */
import { describe, expect, it } from 'vitest';
import { CITE_MARK } from './citations.js';
import {
    MAX_NOTE_CHARS, buildChatNote, codePointLength, escapeInline,
    joinWithExistingNotes, normalizeLegacyWarning,
} from './note-export.js';

const STRINGS = {
    'common.untitled': 'Untitled',
    'chat.sources': 'Sources',
    'chat.quoteNotFound': 'Quote not found in the transcript',
    'chatExport.heading': '{{name}} chat - {{when}}',
    'chatExport.quoteVerified': 'verified',
    'chatExport.noticeTruncated': 'The answer stopped at the output token limit.',
    'chatExport.noticeStopped': 'The answer was stopped.',
    'chat.connectionEnded': 'The connection ended before the answer was complete: {{error}}',
    'chat.responseFailed': 'No reply',
};

const t = (key, vars = {}) => {
    const value = Object.prototype.hasOwnProperty.call(STRINGS, key) ? STRINGS[key] : key;
    return value.replace(/\{\{(\w+)\}\}/g, (_match, name) => (vars[name] == null ? '' : String(vars[name])));
};

const NOW = new Date(2026, 11, 30, 14, 5);
const DATE_OPTIONS = {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
};
const WHEN = new Intl.DateTimeFormat('en-US', DATE_OPTIONS).format(NOW);

const options = (extra = {}) => ({
    messages: [],
    assistantName: 'Ambrose',
    scope: 'whole',
    selectedIndex: -1,
    now: NOW,
    locale: 'en-US',
    t,
    existingNotes: '',
    mode: 'append',
    ...extra,
});

const segSource = (marker, extra = {}) => ({
    marker,
    segment_index: 1,
    start_time: 754,
    end_time: 760,
    speaker: 'Omar',
    quote: 'We launch on March 3.',
    verified: true,
    ...extra,
});

const deepFreeze = (value) => {
    if (!value || typeof value !== 'object' || Object.isFrozen(value)) return value;
    Object.freeze(value);
    Object.values(value).forEach(deepFreeze);
    return value;
};

describe('escapeInline and code points', () => {
    it('leaves ordinary text as it was typed', () => {
        const text = 'What\'s the follow-up on Q3 (budget), e.g. for team-A? 5 < 6 is no tag: chat_max_tokens; C:\\temp & more!';
        expect(escapeInline(text)).toBe(text.replace('<', '&lt;'));
        expect(escapeInline('a\r\nb\rc')).toBe('a\nb\nc');
        expect(escapeInline(null)).toBe('');
    });

    it('escapes only what would change the formatting', () => {
        const cases = {
            '# heading': '\\# heading', '#73': '\\#73', '> quote': '\\> quote', '- item': '\\- item', '+ item': '\\+ item',
            '1. item': '1\\. item', '2) item': '2\\) item', '---': '\\---', '===': '&#61;==', '| --- | --- |': '| \\--- | --- |',
            '[link](url)': '\\[link\\](url)', '<img src=x>': '&lt;img src=x>', '*a* _b_ __c__ `d`': '\\*a\\* \\_b\\_ \\_\\_c\\_\\_ \\`d\\`',
            '~~gone~~': '&#126;&#126;gone&#126;&#126;', '~5 people': '~5 people', '&amp; & AT&T': '&amp;amp; & AT&T',
            'a \\* b': 'a \\\\\\* b', '        code': '   code', '\tcode': '   code', '3.5 hours': '3.5 hours', '-5 degrees': '-5 degrees',
        };
        for (const [text, expected] of Object.entries(cases)) expect(escapeInline(text), text).toBe(expected);
    });

    it('counts Unicode code points rather than UTF-16 units', () => {
        expect(MAX_NOTE_CHARS).toBe(200000);
        expect(codePointLength('a😀b')).toBe(3);
        expect(codePointLength('😀')).toBe(1);
        expect(codePointLength('😀').toString()).not.toBe('😀'.length.toString());
        expect(codePointLength('')).toBe(0);
        expect(codePointLength(null)).toBe(0);
    });
});

describe('the complete whole-chat example', () => {
    const messages = [
        { role: 'user', content: 'Did we settle the launch date?\n\nAnd who owns the follow-up?' },
        {
            role: 'assistant',
            content: 'We settled on March 3. [S1 "We launch on March 3."] The budget still needs sign-off. '
                + '[Budget review](/recordings/73?t=125)',
            segmentSources: [segSource('[S1 "We launch on March 3."]', { segment_index: 1 })],
            sources: [
                { n: 1, kind: 'segment', segment_index: 1, quote: 'We launch on March 3.' },
                { n: 2, kind: 'library', recording_id: 73, title: 'Budget review' },
            ],
        },
        { role: 'user', content: 'Who owns the follow-up?' },
        {
            role: 'assistant',
            content: 'Mira owns the follow-up. [S4 "I will send the sign-off request."]',
            segmentSources: [segSource('[S4 "I will send the sign-off request."]', {
                segment_index: 4, start_time: 902, speaker: 'Mira',
                quote: 'I will send the sign-off request.', verified: false,
            })],
            notice: { code: 'truncated' },
        },
    ];

    it('reproduces the whole chat in screen order with escaped punctuation', () => {
        const built = buildChatNote(options({ messages }));
        expect(built.block).toBe([
            `## Ambrose chat - ${WHEN}`,
            '',
            '> Did we settle the launch date?',
            '>',
            '> And who owns the follow-up?',
            '',
            'We settled on March 3. [1] The budget still needs sign-off. [2]',
            '',
            '**Sources**',
            '',
            '- [1] 12:34 Omar: "We launch on March 3." (verified)',
            '- [2] [Budget review](/recordings/73?t=125)',
            '',
            '> Who owns the follow-up?',
            '',
            'Mira owns the follow-up. [3]',
            '',
            '_⚠️ The answer stopped at the output token limit._',
            '',
            '**Sources**',
            '',
            '- [3] 15:02 Mira: "I will send the sign-off request." (Quote not found in the transcript)',
        ].join('\n'));
        expect(built.includedCount).toBe(2);
        expect(built.excludedCount).toBe(0);
        expect(built.result).toBe(built.block);
        expect(built.characterCount).toBe(codePointLength(built.block));
        expect(built.overLimit).toBe(false);
        expect(built.block).not.toContain('http');
        expect(built.block.startsWith('## Ambrose chat - ')).toBe(true);
        expect(built.block).not.toMatch(/^---\n/);
        expect(built.block).not.toContain('<!DOCTYPE');
        expect(built.block).not.toContain('<div');
        expect(built.block.trim().startsWith('```')).toBe(false);
    });

    it('exports only the selected answer with its paired question and on-screen numbers', () => {
        const built = buildChatNote(options({ messages, scope: 'selected', selectedIndex: 3 }));
        expect(built.block).toBe([
            `## Ambrose chat - ${WHEN}`,
            '',
            '> Who owns the follow-up?',
            '',
            'Mira owns the follow-up. [3]',
            '',
            '_⚠️ The answer stopped at the output token limit._',
            '',
            '**Sources**',
            '',
            '- [3] 15:02 Mira: "I will send the sign-off request." (Quote not found in the transcript)',
        ].join('\n'));
        expect(built.includedCount).toBe(1);
    });

    it('numbers a selected answer from all earlier messages so it can start at [4]', () => {
        const prior = [
            { role: 'user', content: 'old question' },
            {
                role: 'assistant', content: 'old answer',
                sources: [
                    { n: 1, kind: 'segment', segment_index: 1, quote: 'one' },
                    { n: 2, kind: 'segment', segment_index: 2, quote: 'two' },
                    { n: 3, kind: 'segment', segment_index: 3, quote: 'three' },
                ],
            },
            { role: 'user', content: 'selected question' },
            {
                role: 'assistant', content: 'Selected [S4 "four"].',
                segmentSources: [segSource('[S4 "four"]', { segment_index: 4, quote: 'four' })],
            },
        ];
        const built = buildChatNote(options({ messages: prior, scope: 'selected', selectedIndex: 3 }));
        expect(built.block).toContain('Selected [4].');
        expect(built.block).toContain('- [4] 12:34 Omar: "four" (verified)');

        const reused = prior.map((message) => ({ ...message }));
        reused[1] = {
            role: 'assistant', content: 'old answer',
            sources: [{ n: 4, kind: 'segment', segment_index: 3, quote: 'three' }],
        };
        reused[3] = {
            role: 'assistant', content: 'Reused [S3 "three"].',
            segmentSources: [segSource('[S3 "three"]', { segment_index: 3, quote: 'three' })],
        };
        const reusedBlock = buildChatNote(options({ messages: reused, scope: 'selected', selectedIndex: 3 }));
        expect(reusedBlock.block).toContain('Reused [4].');
        expect(reusedBlock.block).toContain('- [4] 12:34 Omar: "three" (verified)');
    });
});

describe('pairing, exclusions, and warnings', () => {
    it('pairs nearest unpaired questions, consumes excluded answers, and counts them', () => {
        const messages = [
            { role: 'user', content: 'orphan one' },
            { role: 'user', content: 'first question' },
            { role: 'assistant', content: 'first answer' },
            { role: 'user', content: 'failed question' },
            { role: 'assistant', content: 'Error text', failed: true, thinking: 'hidden failure thinking' },
            { role: 'user', content: 'streaming question' },
            { role: 'assistant', content: 'partial', streaming: true },
            { role: 'user', content: 'stopped question' },
            { role: 'assistant', content: '', notice: { code: 'stopped' } },
            { role: 'user', content: 'last question' },
            {
                role: 'assistant', content: 'last answer',
                thinking: 'secret reasoning',
                steps: [{ label: 'Searching' }],
                activitySummary: 'searched the library',
                agentStepCount: 2,
                showSteps: true,
                keywordSearch: true,
                html: '<p>not exported html</p>',
            },
            { role: 'user', content: 'standalone question' },
        ];
        const built = buildChatNote(options({ messages }));
        expect(built.includedCount).toBe(2);
        expect(built.excludedCount).toBe(3);
        expect(built.block).toContain('> first question');
        expect(built.block).not.toContain('orphan one');
        expect(built.block).toContain('> last question');
        expect(built.block).toContain('> last question\n\nlast answer');
        expect(built.block).not.toContain('> last answer');
        expect(built.block).not.toContain('standalone question');
        expect(built.block).not.toContain('Error text');
        expect(built.block).not.toContain('partial');
        expect(built.block).not.toContain('failed question');
        expect(built.block).not.toContain('streaming question');
        expect(built.block).not.toContain('stopped question');
        expect(built.block).not.toContain('The answer was stopped.');
        expect(built.block).not.toContain('secret reasoning');
        expect(built.block).not.toContain('Searching');
        expect(built.block).not.toContain('searched the library');
        expect(built.block).not.toContain('not exported html');
        expect(built.block).not.toContain('keyword');
    });

    it('omits an empty or whitespace-only user question and still exports the answer', () => {
        const built = buildChatNote(options({
            messages: [
                { role: 'user', content: '  \n\t\n  ' },
                { role: 'assistant', content: 'Answer alone.' },
            ],
        }));
        expect(built.includedCount).toBe(1);
        expect(built.block).toBe(`## Ambrose chat - ${WHEN}\n\nAnswer alone.`);
        expect(built.block).not.toContain('>');
    });

    it('exports a selected answer without a question when none is paired', () => {
        const built = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'Only answer.' }],
            scope: 'selected',
            selectedIndex: 0,
        }));
        expect(built.block).toBe(`## Ambrose chat - ${WHEN}\n\nOnly answer.`);
    });

    it.each([
        ['streaming', { content: 'partial', streaming: true }],
        ['failed', { content: 'Error', failed: true }],
        ['empty', { content: ' ', notice: { code: 'stopped' } }],
    ])('excludes a selected %s answer', (_name, answer) => {
        const built = buildChatNote(options({
            messages: [{ role: 'user', content: 'q' }, { role: 'assistant', ...answer }],
            scope: 'selected', selectedIndex: 1,
        }));
        expect(built.includedCount).toBe(0);
        expect(built.excludedCount).toBe(1);
        expect(built.block).toBe(`## Ambrose chat - ${WHEN}`);
    });
});

describe('notices and legacy warnings', () => {
    it('emits structured notices before Sources and escapes connection details', () => {
        const built = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: 'Partial answer [S1 "q"].',
                segmentSources: [segSource('[S1 "q"]', { quote: 'q' })],
                notice: { code: 'connection', detail: 'socket\nclosed <tag> & more' },
            }],
        }));
        const answerAt = built.block.indexOf('Partial answer [1].');
        const noticeAt = built.block.indexOf('_⚠️ The connection ended before the answer was complete: socket closed &lt;tag> & more_');
        const sourcesAt = built.block.indexOf('**Sources**');
        expect(answerAt).toBeGreaterThan(-1);
        expect(noticeAt).toBeGreaterThan(answerAt);
        expect(sourcesAt).toBeGreaterThan(noticeAt);
        expect(built.block).not.toContain('<tag>');

        const noDetail = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'Partial.', notice: { code: 'connection', detail: '  ' } }],
        }));
        expect(noDetail.block).toContain('_⚠️ The connection ended before the answer was complete: No reply_');

        const stopped = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'Partial.', notice: { code: 'stopped' } }],
        }));
        expect(stopped.block).toContain('Partial.\n\n_⚠️ The answer was stopped._');

        const unknown = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'Complete.', notice: { code: 'other' } }],
        }));
        expect(unknown.block).not.toContain('⚠️');
    });

    it('detects only the app legacy warning shape and keeps legitimate italic endings', () => {
        expect(normalizeLegacyWarning('Answer\n\n_⚠️ Stopped early._'))
            .toEqual({ content: 'Answer', warning: '⚠️ Stopped early.' });
        expect(normalizeLegacyWarning('Answer\r\n\r\n_⚠️ Stopped early._'))
            .toEqual({ content: 'Answer', warning: '⚠️ Stopped early.' });
        expect(normalizeLegacyWarning('Answer\n\n_⚠️ Stopped early._\n'))
            .toEqual({ content: 'Answer', warning: '⚠️ Stopped early.' });
        expect(normalizeLegacyWarning('Answer\n\n_⚠️ CHAT_MAX_TOKENS._'))
            .toEqual({ content: 'Answer', warning: '⚠️ CHAT_MAX_TOKENS.' });
        expect(normalizeLegacyWarning('Answer\n\n\n  \n_⚠️ Late warning._'))
            .toEqual({ content: 'Answer', warning: '⚠️ Late warning.' });

        const preserved = [
            'Answer\n\n_This is just italic._',
            'Answer\n_⚠️ Not a separate block._',
            'Answer\n\n_⚠️ Not final._\n\nMore',
            'Answer\n\n*⚠️ Asterisk italic.*',
            'Answer\n\n_Note ⚠️ not at the start._',
            'Answer',
            '',
        ];
        preserved.forEach((input) => {
            expect(normalizeLegacyWarning(input)).toEqual({ content: input, warning: '' });
        });
    });

    it('puts a legacy warning after the answer and before its own sources', () => {
        const built = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: 'Answer [S1 "q"].\n\n_⚠️ The reply stopped at the output token limit. '
                    + 'Ask for the rest, or raise CHAT_MAX_TOKENS._',
                segmentSources: [segSource('[S1 "q"]', { quote: 'q' })],
            }],
        }));
        expect(built.block).toContain('Answer [1].');
        const answerAt = built.block.indexOf('Answer [1].');
        const noticeAt = built.block.indexOf('_⚠️ The reply stopped at the output token limit. '
            + 'Ask for the rest, or raise CHAT_MAX_TOKENS._');
        const sourcesAt = built.block.indexOf('**Sources**');
        expect(noticeAt).toBeGreaterThan(answerAt);
        expect(sourcesAt).toBeGreaterThan(noticeAt);
    });

    it('normalizes a legacy warning before stripping a model-written Sources tail', () => {
        const built = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: 'Answer. [Budget](/recordings/73)\n\n**Sources**\n- [1] [Budget](/recordings/73)'
                    + '\n\n_⚠️ Truncated early._',
            }],
        }));
        expect(built.block).toContain('Answer. [1]');
        expect(built.block).toContain('_⚠️ Truncated early._');
        expect(built.block).toContain('- [1] [Budget](/recordings/73)');
        expect(built.block.match(/\*\*Sources\*\*/g)).toHaveLength(1);
    });

    it('does not guess a structured notice for an unmarked partial answer', () => {
        const built = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'Partial answer without a marker.' }],
        }));
        expect(built.block).toContain('Partial answer without a marker.');
        expect(built.block).not.toContain('⚠️');
    });
});

describe('escaping hostile questions and sources', () => {
    it('escapes every hostile line of a multi-line question inside one blockquote', () => {
        const question = '# Heading\n\n> quote\n1. item\n[link](https://example.test)\n'
            + '<img src=x onerror=alert(1)>\n&amp; entity\n---\n| a | b |';
        const built = buildChatNote(options({
            messages: [
                { role: 'user', content: question },
                { role: 'assistant', content: 'Answer.' },
            ],
        }));
        const expected = [
            '> \\# Heading',
            '>',
            '> \\> quote',
            '> 1\\. item',
            '> \\[link\\](https://example.test)',
            '> &lt;img src=x onerror=alert(1)>',
            '> &amp;amp; entity',
            '> \\---',
            '> | a | b |',
        ].join('\n');
        expect(built.block).toContain(expected);
        expect(built.block).not.toContain('> <img');
        expect(built.block).not.toContain('<img src=x onerror=alert(1)>');
        expect(built.block).not.toContain('> # Heading');
        expect(built.block).not.toContain('> [link](');
        expect(built.block).not.toContain('> ---');
    });

    it('keeps meaningful line breaks, trims trailing spaces and outer blank lines only', () => {
        const built = buildChatNote(options({
            messages: [
                { role: 'user', content: '\n  first?  \r\n\r\nsecond\r\n   \r\n' },
                { role: 'assistant', content: 'Answer.' },
            ],
        }));
        expect(built.block).toContain('\n\n>   first?\n>\n> second\n\nAnswer.');
        expect(built.block).not.toContain('> \n');
    });
});

describe('sources formatting', () => {
    it('formats verified and unverified segments, omitted time or speaker, and no quote', () => {
        const built = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: 'A [S1 "q1"] B [S2 "q2"] C [S3] D [S4].',
                segmentSources: [
                    segSource('[S1 "q1"]', {
                        segment_index: 1, start_time: 7, speaker: 'Omar',
                        quote: 'We "quoted" & <tag>', verified: true,
                    }),
                    segSource('[S2 "q2"]', {
                        marker: '[S2 "q2"]', segment_index: 2, start_time: null,
                        speaker: 'Mira', quote: 'No time.', verified: false,
                    }),
                    segSource('[S3]', {
                        segment_index: 3, start_time: null, speaker: null, quote: null, verified: true,
                    }),
                    segSource('[S4]', {
                        segment_index: 4, start_time: null, speaker: null, quote: 'Only quote.', verified: false,
                    }),
                ],
            }],
        }));
        expect(built.block).toContain([
            '**Sources**',
            '',
            '- [1] 0:07 Omar: "We "quoted" & &lt;tag>" (verified)',
            '- [2] Mira: "No time." (Quote not found in the transcript)',
            '- [3] (verified)',
            '- [4] "Only quote." (Quote not found in the transcript)',
        ].join('\n'));
        expect(built.block).not.toContain('()');
    });

    it('omits the Sources section when there are no numbered sources', () => {
        const built = buildChatNote(options({
            messages: [{
                role: 'assistant', content: 'Plain answer.',
                segmentSources: [segSource('[S1 "unused"]')],
            }],
        }));
        expect(built.block).toContain('Plain answer.');
        expect(built.block).not.toContain('**Sources**');
        expect(built.block).not.toContain('\n- [');
    });

    it('uses the first known library seek time and omits t= when none is known', () => {
        const withTime = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: 'First [Budget review](/recordings/73) and later [Budget review @ 2:05](/recordings/73).',
            }],
        }));
        expect(withTime.block).toContain('- [1] [Budget review](/recordings/73?t=125)');
        expect(withTime.block).not.toContain('http://');
        expect(withTime.block).not.toContain('https://');

        const noTime = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'See [Budget review](/recordings/73).' }],
        }));
        expect(noTime.block).toContain('- [1] [Budget review](/recordings/73)');
        expect(noTime.block).not.toContain('?t=');
    });

    it('lists the sources of a reopened saved chat with quotes, and one that is gone without a link', () => {
        const { block } = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: 'He said so [S2 "We launch on March 3."], as in [Old title](/recordings/73) and [Gone](/recordings/80).',
                segmentSources: [segSource('[S2 "We launch on March 3."]', { n: 4, kind: 'segment', stored: true })],
                librarySources: [
                    { n: 5, kind: 'library', recording_id: 73, title: 'Budget review', available: true, stored: true },
                    { n: 6, kind: 'library', recording_id: 80, title: null, available: false, stored: true },
                ],
            }],
        }));
        expect(block).toMatch(/- \[4\].*We launch on March 3\./);
        expect(block).toContain('- [5] [Budget review](/recordings/73)');
        expect(block).toContain('- [6] chatHistory.unavailableSource');
        expect(block).not.toContain('/recordings/80');
    });

    it('falls back to #id and escapes library titles', () => {
        const fallback = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'At [ @ 0:30](/recordings/73).' }],
        }));
        expect(fallback.block).toContain('- [1] [\\#73](/recordings/73?t=30)');

        const title = 'Bad | title *x* <tag> &amp; "quote"';
        const hostile = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: `See [${title}](/recordings/9?t=12).`,
            }],
        }));
        expect(hostile.block).toContain(`- [1] [${escapeInline(title)}](/recordings/9?t=12)`);
        expect(hostile.block).not.toContain('http');
        expect(hostile.block).not.toContain('<tag>');
    });
});

describe('preserved answer Markdown and safety', () => {
    it('keeps answer Markdown, unresolved markers, and ordinary links literal', () => {
        const answer = '## Answer heading\n\n- item\n\n**emphasis** `code`\n\n'
            + 'Plain [S9 "missing"] and [site](https://example.test) and [1].';
        const built = buildChatNote(options({
            messages: [{ role: 'assistant', content: answer, segmentSources: [] }],
        }));
        expect(built.block).toContain(answer);
        expect(built.block).not.toContain('**Sources**');
        expect(built.block).not.toContain(CITE_MARK);
    });

    it('strips a citation-only model Sources tail but preserves substantive prose', () => {
        const stripped = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: 'Answer.\n\n**Sources**\n- [1] [Budget review](/recordings/73?t=125)',
            }],
        }));
        expect(stripped.block).toContain('Answer.');
        expect(stripped.block).not.toContain('**Sources**');

        const prose = 'The plan is ready.\n\n## Sources\n\nOmar confirmed the dates in the meeting.';
        const kept = buildChatNote(options({
            messages: [{ role: 'assistant', content: prose }],
        }));
        expect(kept.block).toContain(prose);

        const fenced = 'Example:\n\n```md\n## Sources\n[1]\n```';
        const code = buildChatNote(options({
            messages: [{ role: 'assistant', content: fenced }],
        }));
        expect(code.block).toContain(fenced);
    });

    it('removes the invisible placeholder mark and never emits it in the block', () => {
        const built = buildChatNote(options({
            messages: [{
                role: 'assistant',
                content: `Answer [S1 "q"] and a stray ${CITE_MARK} mark.`,
                segmentSources: [segSource('[S1 "q"]', { quote: 'q' })],
            }],
        }));
        expect(built.block).toContain('Answer [1] and a stray  mark.');
        expect(built.block).not.toContain(CITE_MARK);
        expect(built.result).not.toContain(CITE_MARK);
    });
});

describe('a code block that a cut-off answer leaves open', () => {
    const cutOff = (content) => buildChatNote(options({
        messages: [{ role: 'assistant', content, notice: { code: 'truncated' } }],
        existingNotes: '## My own notes', mode: 'prepend',
    })).result;

    it.each([
        ['backticks', 'Here:\n\n```python\nprint(1)', '```'],
        ['a longer marker', '````md\n```\nx\n```', '````'],
        ['tildes', '~~~\nx', '~~~'],
        ['a block in a list', '- item\n\n  ```\n  x', '  ```'],
    ])('is closed before the notice and the existing notes: %s', (_name, content, marker) => {
        expect(cutOff(content)).toContain(`${content}\n${marker}\n\n_⚠️ The answer stopped at the output token limit._\n\n## My own notes`);
    });

    it('leaves closed blocks and inline code alone', () => {
        for (const content of ['```\nx\n```', 'Use ```code``` here.', '```code``` first']) {
            expect(cutOff(content)).toContain(`${content}\n\n_⚠️`);
        }
    });
});

describe('speed', () => {
    it('reads an answer with thousands of empty lines quickly', () => {
        const messages = [{ role: 'assistant', content: 'a' + '\n'.repeat(40000) + 'b' }];
        const start = performance.now();
        buildChatNote(options({ messages }));
        expect(performance.now() - start).toBeLessThan(500);
    });
});

describe('configured heading and determinism', () => {
    it('uses the configured assistant name, locale, and supplied frozen timestamp', () => {
        const when = new Date(2025, 0, 2, 3, 4);
        const formatted = new Intl.DateTimeFormat('fr', DATE_OPTIONS).format(when);
        const built = buildChatNote(options({
            assistantName: 'Ava',
            locale: 'fr',
            now: when,
            messages: [{ role: 'assistant', content: 'Bonjour.' }],
        }));
        expect(built.block.startsWith(`## Ava chat - ${formatted}\n`)).toBe(true);
        expect(built.block).not.toContain('Ambrose');
        expect(built.block).not.toContain(WHEN);
    });

    it('falls back safely when the locale is missing or invalid', () => {
        const expected = new Intl.DateTimeFormat(undefined, DATE_OPTIONS).format(NOW);
        expect(buildChatNote(options({ locale: null })).block)
            .toContain(`## Ambrose chat - ${expected}`);
        expect(buildChatNote(options({ locale: 'not a locale' })).block)
            .toContain(`## Ambrose chat - ${expected}`);
    });

    it('is deterministic and does not mutate its inputs', () => {
        const messages = deepFreeze([
            { role: 'user', content: 'Question?' },
            {
                role: 'assistant',
                content: 'Answer [S1 "q"] [Budget review](/recordings/73?t=125).',
                segmentSources: [segSource('[S1 "q"]', { quote: 'q' })],
                sources: [{ n: 1, kind: 'segment', segment_index: 1, quote: 'q' }],
                notice: { code: 'connection', detail: 'reset' },
                thinking: 'reasoning',
            },
        ]);
        const before = JSON.stringify(messages);
        const frozened = options({ messages, existingNotes: 'Earlier note.\n\n' });
        const first = buildChatNote(frozened);
        const second = buildChatNote(frozened);
        expect(second).toEqual(first);
        expect(second.result).toBe(first.result);
        expect(JSON.stringify(messages)).toBe(before);
        expect(first.block).not.toContain('reasoning');
        expect(first.result).toBe('Earlier note.\n\n' + first.block);
    });
});

describe('joining existing notes and the character limit', () => {
    it('writes just the block for empty or whitespace-only notes in every mode', () => {
        ['append', 'prepend', 'replace'].forEach((mode) => {
            [undefined, null, '', '   ', ' \r\n\t\n'].forEach((existing) => {
                expect(joinWithExistingNotes(existing, 'BLOCK', mode)).toBe('BLOCK');
            });
        });
    });

    it('normalizes only the seam CR/LF runs and preserves existing content', () => {
        expect(joinWithExistingNotes('line 1\r\nline 2\r\n\r\n', 'BLOCK', 'append'))
            .toBe('line 1\r\nline 2\n\nBLOCK');
        expect(joinWithExistingNotes('A  \r\nB\r\n\r\n', 'BLOCK', 'append'))
            .toBe('A  \r\nB\n\nBLOCK');
        expect(joinWithExistingNotes('\r\n\r\nA\nB', 'BLOCK', 'prepend'))
            .toBe('BLOCK\n\nA\nB');
        expect(joinWithExistingNotes('  \nA', 'BLOCK', 'prepend'))
            .toBe('BLOCK\n\n  \nA');
        expect(joinWithExistingNotes('old\nline\n', 'BLOCK', 'replace')).toBe('BLOCK');
        expect(joinWithExistingNotes('old', 'BLOCK')).toBe('old\n\nBLOCK');
        const once = joinWithExistingNotes('old', 'BLOCK', 'append');
        expect(joinWithExistingNotes(once, 'BLOCK', 'append')).toBe('old\n\nBLOCK\n\nBLOCK');
    });

    it('applies the mode and counts the joined result with astral characters', () => {
        const built = buildChatNote(options({
            messages: [{ role: 'assistant', content: 'Note.' }],
            existingNotes: ' Existing  \r\n',
            mode: 'append',
        }));
        const blockOnly = buildChatNote(options({ messages: [{ role: 'assistant', content: 'Note.' }] }));
        expect(built.block).toBe(blockOnly.block);
        expect(built.result).toBe(' Existing  \n\n' + blockOnly.block);
        expect(built.characterCount).toBe(codePointLength(built.result));
    });

    it('accepts 200000 code points, flags 200001, and never truncates', () => {
        const baseOptions = options({ messages: [{ role: 'assistant', content: 'A' }] });
        const base = buildChatNote(baseOptions);
        const baseLength = base.characterCount;
        const exactExisting = '😀'.repeat(MAX_NOTE_CHARS - baseLength - 2);
        const exact = buildChatNote({ ...baseOptions, existingNotes: exactExisting, mode: 'append' });
        expect(exact.block).toBe(base.block);
        expect(exact.result).toBe(exactExisting + '\n\n' + base.block);
        expect(exact.characterCount).toBe(MAX_NOTE_CHARS);
        expect(exact.overLimit).toBe(false);

        const overExisting = exactExisting + '😀';
        const over = buildChatNote({ ...baseOptions, existingNotes: overExisting, mode: 'append' });
        expect(over.block).toBe(base.block);
        expect(over.result).toBe(overExisting + '\n\n' + base.block);
        expect(over.characterCount).toBe(MAX_NOTE_CHARS + 1);
        expect(over.overLimit).toBe(true);
        expect(codePointLength(over.result)).toBe(MAX_NOTE_CHARS + 1);

        const huge = '😀'.repeat(MAX_NOTE_CHARS);
        const hugeBlock = buildChatNote(options({
            messages: [{ role: 'assistant', content: huge }],
        }));
        expect(hugeBlock.overLimit).toBe(true);
        expect(hugeBlock.result).toContain(huge);
        expect(codePointLength(hugeBlock.result)).toBeGreaterThan(MAX_NOTE_CHARS);
    });
});
