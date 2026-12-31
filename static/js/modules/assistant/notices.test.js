/**
 * Shared notices for partial assistant answers: structured turn notices,
 * plain-text notice lines, and conservative legacy warning detection.
 */
import { describe, expect, it } from 'vitest';
import {
    answerContent, answerNotice, normalizeLegacyWarning, noticeSentence,
} from './notices.js';

const STRINGS = {
    'chat.responseTruncated': 'The answer stopped at the output token limit.',
    'chatExport.noticeStopped': 'The answer was stopped.',
    'chat.connectionEnded': 'The connection ended before the answer was complete: {{error}}.',
    'chat.responseFailed': 'No reply',
};

const t = (key, vars = {}) => {
    const value = Object.prototype.hasOwnProperty.call(STRINGS, key) ? STRINGS[key] : key;
    return value.replace(/\{\{(\w+)\}\}/g, (_match, name) => (vars[name] == null ? '' : String(vars[name])));
};

describe('structured notice sentences', () => {
    it('localizes truncated, stopped, and connection notices with detail escaping', () => {
        expect(noticeSentence({ code: 'truncated' }, t))
            .toBe('The answer stopped at the output token limit.');
        expect(noticeSentence({ code: 'stopped' }, t)).toBe('The answer was stopped.');
        expect(noticeSentence({ code: 'interrupted' }, t)).toBe('chatExport.noticeInterrupted');
        const escaped = noticeSentence(
            { code: 'connection', detail: 'socket\r\nclosed <tag> & more' },
            t,
            { escapeDetail: (detail) => detail.replace(/</g, '\\<').replace(/>/g, '\\>').replace(/&/g, '\\&') },
        );
        expect(escaped).toBe(
            'The connection ended before the answer was complete: socket closed \\<tag\\> \\& more.');
        expect(noticeSentence({ code: 'connection', detail: '  \n\t ' }, t))
            .toBe('The connection ended before the answer was complete: No reply.');
        expect(noticeSentence({ code: 'connection' }, t))
            .toBe('The connection ended before the answer was complete: No reply.');
    });

    it('leaves the advice for the chat out of a saved note', () => {
        const key = (name) => name;
        expect(noticeSentence({ code: 'truncated' }, key)).toBe('chat.responseTruncated');
        expect(noticeSentence({ code: 'truncated' }, key, { saved: true })).toBe('chatExport.noticeTruncated');
    });

    it('collapses whitespace and returns empty for unknown or missing notices', () => {
        expect(noticeSentence({ code: 'truncated' }, () => '  First\n  line  '))
            .toBe('First line');
        expect(noticeSentence({ code: 'other' }, t)).toBe('');
        expect(noticeSentence({}, t)).toBe('');
        expect(noticeSentence(null, t)).toBe('');
        expect(noticeSentence(undefined, t)).toBe('');
    });
});

describe('answer content and readable notices', () => {
    it('reads answer content and notices without mutating the message', () => {
        const user = Object.freeze({ role: 'user', content: 'Question?' });
        const plain = Object.freeze({ role: 'assistant', content: 'Answer.' });
        const legacy = Object.freeze({ role: 'assistant', content: 'Answer.\n\n_⚠️ Legacy warning._' });
        expect(answerContent(user)).toBe('Question?');
        expect(answerContent(plain)).toBe('Answer.');
        expect(answerContent(legacy)).toBe('Answer.');
        expect(legacy.content).toBe('Answer.\n\n_⚠️ Legacy warning._');
        expect(answerNotice(user, t)).toBe('');
        expect(answerNotice(plain, t)).toBe('');
        expect(answerNotice(legacy, t)).toBe('⚠️ Legacy warning.');
    });

    it('formats structured notices as readable plain text', () => {
        expect(answerNotice({ role: 'assistant', content: 'Partial answer.', notice: { code: 'truncated' } }, t))
            .toBe('⚠️ The answer stopped at the output token limit.');
        expect(answerNotice({ role: 'assistant', content: 'Partial answer.', notice: { code: 'stopped' } }, t))
            .toBe('⚠️ The answer was stopped.');
        expect(answerNotice({
            role: 'assistant',
            content: 'Partial answer.',
            notice: { code: 'connection', detail: '  socket\nclosed <tag>  ' },
        }, t)).toBe('⚠️ The connection ended before the answer was complete: socket closed <tag>.');
        expect(answerNotice({
            role: 'assistant',
            content: 'Partial answer.',
            notice: { code: 'connection', detail: '   ' },
        }, t)).toBe('⚠️ The connection ended before the answer was complete: No reply.');
    });

    it('does not show a notice when the answer has no content', () => {
        const onlyWarning = { role: 'assistant', content: '\n\n_⚠️ Only a warning._' };
        expect(answerContent(onlyWarning)).toBe('');
        expect(answerNotice(onlyWarning, t)).toBe('');
        const blank = { role: 'assistant', content: '  \n\t ', notice: { code: 'truncated' } };
        expect(answerNotice(blank, t)).toBe('');
        const surrounded = { role: 'assistant', content: '  \n\n_⚠️ Only a warning._' };
        expect(answerContent(surrounded).trim()).toBe('');
        expect(answerNotice(surrounded, t)).toBe('');
    });

    it('prefers a recognized structured notice over a legacy warning', () => {
        const both = {
            role: 'assistant',
            content: 'Partial answer.\n\n_⚠️ Legacy warning._',
            notice: { code: 'stopped' },
        };
        expect(answerContent(both)).toBe('Partial answer.');
        expect(answerNotice(both, t)).toBe('⚠️ The answer was stopped.');
        const unknown = {
            role: 'assistant',
            content: 'Partial answer.\n\n_⚠️ Legacy warning._',
            notice: { code: 'other' },
        };
        expect(answerNotice(unknown, t)).toBe('⚠️ Legacy warning.');
    });
});

describe('conservative legacy warning normalization', () => {
    it('recognizes only the separate trailing italic warning block', () => {
        expect(normalizeLegacyWarning('Answer\n\n  \n_⚠️ Late warning._\n'))
            .toEqual({ content: 'Answer', warning: '⚠️ Late warning.' });
        const warning = { role: 'assistant', content: 'Answer\n\n  \n_⚠️ Stopped early._  ' };
        expect(answerContent(warning)).toBe('Answer');
        expect(answerNotice(warning, t)).toBe('⚠️ Stopped early.');
    });

    it('preserves legitimate italic endings unchanged', () => {
        const preserved = [
            'Answer.\n\n_This is just italic._',
            'Answer\n_⚠️ Not a separate block._',
            'Answer\n\n_⚠️ Not final._\n\nMore text.',
            'Answer\n\n*⚠️ Asterisk italic.*',
            'Answer\n\n_Note ⚠️ not at the start._',
        ];
        preserved.forEach((content) => {
            const message = { role: 'assistant', content };
            expect(answerContent(message)).toBe(content);
            expect(answerNotice(message, t)).toBe('');
        });
    });
});
