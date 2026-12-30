/**
 * Conservative removal of a model-written trailing Sources section.
 */
import { describe, expect, it } from 'vitest';
import { SOURCES_HEADING_RE, stripWrittenSourcesMarkdown } from './sources-tail.js';

describe('SOURCES_HEADING_RE', () => {
    it('matches the known sources and references names only', () => {
        ['Sources', 'Source:', 'references', 'References:', 'Quellen', 'Fuentes', 'Fontes', 'Источники', '来源']
            .forEach((text) => expect(SOURCES_HEADING_RE.test(text)).toBe(true));
        ['Sources and methods', 'My sources', 'Bibliography', ''].forEach((text) => {
            expect(SOURCES_HEADING_RE.test(text)).toBe(false);
        });
    });
});

describe('stripWrittenSourcesMarkdown', () => {
    it('removes an ATX heading followed by citation-like text and links', () => {
        const input = 'Answer.\n\n## Sources\n\n- [1] [Budget review](/recordings/73?t=125)\n- [2] 12:34\n[3]';
        expect(stripWrittenSourcesMarkdown(input)).toBe('Answer.');
    });

    it('removes a bold-only paragraph heading and a heading with no tail', () => {
        expect(stripWrittenSourcesMarkdown('Answer.\n\n**Sources**\n\n[1] [2]')).toBe('Answer.');
        expect(stripWrittenSourcesMarkdown('Answer.\n\n__References:__\n\n- [1]')).toBe('Answer.');
        expect(stripWrittenSourcesMarkdown('Answer.\n\n**Sources:**\n- [1]')).toBe('Answer.');
        expect(stripWrittenSourcesMarkdown('Answer.\n\n## Sources')).toBe('Answer.');
        expect(stripWrittenSourcesMarkdown('Answer.\n\n## Sources\n\n- [S1 "quote"] [2]'))
            .toBe('Answer.');
        expect(stripWrittenSourcesMarkdown('Answer.\n\nSources\n-------\n[1] [Budget review](/recordings/73?t=5)'))
            .toBe('Answer.');
        expect(stripWrittenSourcesMarkdown('Answer.\n\n## Sources\n\n[Example](https://example.test/path)'))
            .toBe('Answer.\n\n## Sources\n\n[Example](https://example.test/path)');
    });

    it('handles CRLF line endings', () => {
        const input = 'Answer.\r\n\r\n## Sources\r\n\r\n[1]';
        expect(stripWrittenSourcesMarkdown(input)).toBe('Answer.');
    });

    it('keeps substantive prose under a Sources heading', () => {
        const prose = 'Answer.\n\n## Sources\n\nThe meeting decided to delay the launch.';
        expect(stripWrittenSourcesMarkdown(prose)).toBe(prose);
        const quoted = 'Answer.\n\n**Sources**\n\n- [1] Omar: "We launch on March 3."';
        expect(stripWrittenSourcesMarkdown(quoted)).toBe(quoted);
        const later = 'Answer.\n\n## Sources\n[1]\n\n## Next\n\nProse.';
        expect(stripWrittenSourcesMarkdown(later)).toBe(later);
        expect(stripWrittenSourcesMarkdown('Answer.\n\n**Sources**\n\n<strong>note</strong>'))
            .toBe('Answer.\n\n**Sources**\n\n<strong>note</strong>');
    });

    it('ignores headings inside fenced code blocks', () => {
        const fenced = '```md\n## Sources\n[1]\n```';
        expect(stripWrittenSourcesMarkdown(fenced)).toBe(fenced);
        const mixed = '```\n## Sources\n```\n\nAnswer.\n\n## Sources\n[1]';
        expect(stripWrittenSourcesMarkdown(mixed)).toBe('```\n## Sources\n```\n\nAnswer.');
        const tilde = '~~~\n## Sources\n~~~\n[1]';
        expect(stripWrittenSourcesMarkdown(tilde)).toBe(tilde);
    });

    it('keeps headings that are not exactly a bold-only paragraph or blockquote headings', () => {
        const cases = [
            'Answer.\n\n### Sources and methods\n[1]',
            'Answer.\n\nSources\n[1]',
            'Answer.\n\n_Sources_\n[1]',
            'Answer.\n\n> ## Sources\n[1]',
            'Answer.\n\nText\n**Sources**\n[1]',
            'Answer.\n\n**Sources**\ncontinues the paragraph',
            'Answer.\n\n**Sources**:\n[1]',
            'Answer.\n\n    ## Sources\n[1]',
        ];
        cases.forEach((input) => expect(stripWrittenSourcesMarkdown(input)).toBe(input));
    });

    it('returns non-string and empty input unchanged', () => {
        expect(stripWrittenSourcesMarkdown('')).toBe('');
        expect(stripWrittenSourcesMarkdown(null)).toBe('');
        expect(stripWrittenSourcesMarkdown(undefined)).toBe('');
    });
});
