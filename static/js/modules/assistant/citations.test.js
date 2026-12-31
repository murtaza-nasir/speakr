/**
 * Citation numbering in the shared Ambrose chat (phase 2b): segment markers
 * and links to other recordings share one numbering, which continues through
 * the chat.
 */
import { describe, expect, it } from 'vitest';
import {
    historySources, numberAnswer, plainAnswer, priorNumbers, quoteHash,
    sourceAvailable, sourceTitle,
} from './citations.js';
import { renderAnswer } from './render.js';

const seg = (marker, index, quote, extra = {}) => ({
    n: 1, marker, segment_index: index, start_time: 754.2, end_time: 761, speaker: 'Omar', quote, verified: true, ...extra,
});
const travel = seg('[S1 "budget freeze"]', 1, 'budget freeze');
const hiring = seg('[S4 "hiring stays open"]', 4, 'hiring stays open', { start_time: 30, speaker: 'Dana' });

describe('numberAnswer', () => {
    it('numbers segment markers and library links in the order they appear', () => {
        const content = 'Travel [S1 "budget freeze"]; see also [Budget review @ 2:05](/recordings/73?t=125) and [S4 "hiring stays open"].';
        const { text, occurrences, sources } = numberAnswer(content, [travel, hiring], null);
        expect(occurrences.map((o) => [o.n, o.kind])).toEqual([[1, 'segment'], [2, 'library'], [3, 'segment']]);
        expect(occurrences[1]).toMatchObject({ recording_id: 73, seconds: 125, title: 'Budget review' });
        expect(text).not.toContain('[S1');
        expect(text).not.toContain('/recordings/73');
        expect(sources.map((s) => s.n)).toEqual([1, 2, 3]);
    });

    it('reuses a number for the same quote or the same recording', () => {
        const content = 'A [S1 "budget freeze"] B [Budget review](/recordings/73) C [S1  "Budget  freeze"] D [Budget review @ 9:00](/recordings/73?t=540)';
        const respaced = seg('[S1  "Budget  freeze"]', 1, 'Budget  freeze');
        const { occurrences, sources } = numberAnswer(content, [travel, respaced], null);
        expect(occurrences.map((o) => o.n)).toEqual([1, 2, 1, 2]);
        expect(sources).toHaveLength(2);
    });

    it('continues the numbering of earlier answers', () => {
        const first = { role: 'assistant', content: 'x', sources: [{ n: 1, kind: 'segment', segment_index: 1, quote: 'budget freeze' },
            { n: 2, kind: 'library', recording_id: 73, title: 'Budget review' }] };
        const messages = [{ role: 'user', content: 'q' }, first, { role: 'user', content: 'more?' }];
        const prior = priorNumbers(messages, 3);
        expect(prior.next).toBe(3);
        const { occurrences } = numberAnswer('New [S4 "hiring stays open"], old [S1 "budget freeze"], [Budget review](/recordings/73), [Other](/recordings/9)',
            [hiring, travel], prior);
        expect(occurrences.map((o) => o.n)).toEqual([3, 1, 2, 4]);
    });

    it('leaves a marker without its source, and ordinary links, as text', () => {
        const content = 'Plain [S9 "nothing"] and [a site](https://example.test) and [1].';
        const { text, occurrences } = numberAnswer(content, [], null);
        expect(text).toBe(content);
        expect(occurrences).toEqual([]);
    });
});

describe('plainAnswer and historySources', () => {
    it('writes citations as [n] with the sources under the label', () => {
        const content = 'Travel [S1 "budget freeze"], also [Budget review @ 2:05](/recordings/73?t=125).';
        expect(plainAnswer(content, [travel], null, 'Sources')).toBe(
            'Travel [1], also [2].\n\nSources\n1. 12:34 Omar: “budget freeze”\n2. Budget review');
    });

    it('places an optional notice after the answer and before the Sources list', () => {
        const content = 'Travel [S1 "budget freeze"], also [Budget review @ 2:05](/recordings/73?t=125).';
        expect(plainAnswer(content, [travel], null, 'Sources', '⚠️ The answer was stopped.')).toBe(
            'Travel [1], also [2].\n\n⚠️ The answer was stopped.\n\nSources\n'
            + '1. 12:34 Omar: “budget freeze”\n2. Budget review');
        expect(plainAnswer('The budget.', [], null, 'Sources', '⚠️ Partial.')).toBe(
            'The budget.\n\n⚠️ Partial.');
        expect(plainAnswer(content, [travel], null, 'Sources', '   '))
            .toBe(plainAnswer(content, [travel], null, 'Sources'));
    });

    it('sends back only what the server reads', () => {
        const { sources } = numberAnswer('[S1 "budget freeze"] [Budget review](/recordings/73)', [travel], null);
        expect(historySources(sources)).toEqual([
            { n: 1, segment_index: 1, start_time: 754.2, speaker: 'Omar', quote: 'budget freeze' },
            { n: 2, recording_id: 73, title: 'Budget review' },
        ]);
        expect(historySources([])).toBeUndefined();
    });
});

describe('persisted citations', () => {
    it('hashes normalized quotes to the server quote_hash prefix', () => {
        expect(quoteHash('pricing')).toBe('1e2ea6d9b72e685b');
        expect(quoteHash('Budget  freeze')).toBe('a06ee3d9c7ff1391');
        expect(quoteHash('  budget freeze  ')).toBe('a06ee3d9c7ff1391');
        expect(quoteHash('hiring stays open')).toBe('d36aed7d3ae6dad8');
        expect(quoteHash('pricing is fixed')).toBe('fb0661c19e8cfec4');
        expect(quoteHash('Über  Café')).toBe('e194ef7a8df0684c');
        expect(quoteHash('')).toBe('e3b0c44298fc1c14');
    });

    it('keeps stored numbers and matches segments by index and hash, with lowest-n fallback', () => {
        const sources = [
            { n: 7, kind: 'segment', segment_index: 12, start_time: 70, speaker: 'Dana', verified: true,
                quote_hash: quoteHash('pricing is fixed') },
            { n: 3, kind: 'segment', segment_index: 12, start_time: 60, speaker: 'Dana', verified: true,
                quote_hash: quoteHash('pricing') },
            { n: 5, kind: 'library', recording_id: 73, title: 'Budget review', seconds: 12 },
            { n: 9, kind: 'library', recording_id: 80, title: 'Gone', available: false },
        ];
        const content = 'A [S12 "Pricing"] B [S12 "pricing is fixed"] C [Budget review](/recordings/73?t=12) D [Gone](/recordings/80) E [S12 "unknown quote"] F [S12]';
        const { text, occurrences, sources: shown } = numberAnswer(content, [], { numbers: new Map(), next: 20 }, sources);
        expect(occurrences.map((o) => o.n)).toEqual([3, 7, 5, 9, 3, 3]);
        expect(text).not.toContain('[S12');
        expect(text).not.toContain('/recordings/80');
        expect(shown.map((s) => s.n)).toEqual([3, 5, 7, 9]);
        expect(shown.find((s) => s.n === 3)).toMatchObject({
            kind: 'segment', segment_index: 12, start_time: 60, speaker: 'Dana', verified: true,
            quote: null, quote_hash: quoteHash('pricing'),
        });
        expect(shown.find((s) => s.n === 5)).toMatchObject({
            kind: 'library', recording_id: 73, title: 'Budget review', seconds: 12,
        });
        expect(shown.find((s) => s.n === 9)).toMatchObject({ available: false });
    });

    it('carries unavailable library sources without a title or id fallback', () => {
        const gone = { n: 9, kind: 'library', recording_id: 80, title: null, seconds: 5, available: false };
        const here = { n: 2, kind: 'library', recording_id: 73, title: 'Budget review', seconds: 12 };
        const { occurrences, sources } = numberAnswer(
            'Lost [Gone](/recordings/80?t=5), kept [Budget review](/recordings/73?t=12).',
            [], null, [gone, here],
        );
        expect(occurrences[0]).toMatchObject({ n: 9, kind: 'library', recording_id: 80, available: false });
        expect(occurrences[1]).toMatchObject({ n: 2, kind: 'library', recording_id: 73 });
        expect(occurrences[1].available).toBeUndefined();
        const shownGone = sources.find((s) => s.n === 9);
        expect(sourceAvailable(shownGone)).toBe(false);
        expect(sourceTitle(shownGone)).toBe('');
        expect(sourceAvailable(sources.find((s) => s.n === 2))).toBe(true);
        expect(sourceTitle(sources.find((s) => s.n === 2))).toBe('Budget review');
    });

    it('writes the unavailable label in plain answers instead of an id', () => {
        const gone = { n: 9, kind: 'library', recording_id: 80, title: null, available: false };
        expect(plainAnswer('Lost [Gone](/recordings/80)', [], null, 'Sources', '', [gone], 'Unavailable source'))
            .toBe('Lost [9]\n\nSources\n9. Unavailable source');
        expect(plainAnswer('Lost [Gone](/recordings/80)', [], null, 'Sources', '', [gone]))
            .toBe('Lost [9]\n\nSources\n9. ');
    });

    it('does not renumber stored citations after a reload', () => {
        const sources = [
            { n: 8, kind: 'segment', segment_index: 2, start_time: 20, quote_hash: quoteHash('second') },
            { n: 4, kind: 'library', recording_id: 10, title: 'First' },
        ];
        const first = numberAnswer('See [S2 "second"] and [First](/recordings/10)', [], null, sources);
        const again = numberAnswer('See [S2 "second"] and [First](/recordings/10)', [], null, sources);
        expect(first.occurrences.map((o) => o.n)).toEqual([8, 4]);
        expect(again.occurrences.map((o) => o.n)).toEqual([8, 4]);
        expect(plainAnswer('See [S2 "second"] and [First](/recordings/10)', [], null, 'Sources', '', sources))
            .toBe('See [8] and [4]\n\nSources\n4. First\n8. 0:20');
    });
});

describe('renderAnswer unavailable library sources', () => {
    it('renders unavailable markers and source rows as non-links', () => {
        class FakeNode {
            constructor(tag) {
                this.tagName = tag ? tag.toUpperCase() : undefined;
                this.children = [];
                this.className = '';
                this.dataset = {};
                this.attrs = {};
                this._text = '';
            }
            get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); }
            set textContent(v) { this._text = String(v); this.children = []; }
            appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
            setAttribute(k, v) { this.attrs[k] = String(v); }
            querySelectorAll() { return []; }
            remove() {}
        }
        class FakeText {
            constructor(v) {
                this.nodeValue = v;
                this.parentElement = { closest: () => null };
            }
            get textContent() { return this.nodeValue; }
            set textContent(v) { this.nodeValue = String(v); }
        }
        class FakeFragment {
            constructor() { this.children = []; }
            appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
            replaceChild(frag, node) {
                const kids = [...frag.children];
                kids.forEach((k) => { k.parentNode = this; });
                const at = this.children.indexOf(node);
                if (at < 0) this.children.push(...kids);
                else this.children.splice(at, 1, ...kids);
            }
            querySelectorAll() { return []; }
            get textContent() { return this.children.map((c) => c.textContent).join(''); }
        }
        const serialize = (node) => {
            if (node.nodeValue !== undefined) return node.nodeValue;
            const tag = String(node.tagName || 'span').toLowerCase();
            const attrs = [];
            if (node.className) attrs.push(`class="${node.className}"`);
            if (node.href) attrs.push(`href="${node.href}"`);
            if (node.title) attrs.push(`title="${node.title}"`);
            for (const [k, v] of Object.entries(node.attrs || {})) attrs.push(`${k}="${v}"`);
            if (node.dataset && node.dataset.seek) attrs.push(`data-seek="${node.dataset.seek}"`);
            const inner = (node._text || '') + node.children.map(serialize).join('');
            return `<${tag}${attrs.length ? ' ' + attrs.join(' ') : ''}>${inner}</${tag}>`;
        };
        const content = new FakeFragment();
        const tpl = new FakeNode('template');
        Object.defineProperty(tpl, 'innerHTML', {
            get: () => content.children.map(serialize).join(''),
            set: (v) => {
                content.children = [];
                const tn = new FakeText(String(v));
                tn.parentNode = content;
                content.children.push(tn);
            },
        });
        tpl.content = content;
        globalThis.document = {
            createElement: (tag) => (tag === 'template' ? tpl : new FakeNode(tag)),
            createTextNode: (v) => new FakeText(String(v)),
            createDocumentFragment: () => new FakeFragment(),
            createTreeWalker: (root) => {
                const nodes = [];
                const collect = (n) => {
                    (n.children || []).forEach((c) => {
                        if (c.nodeValue !== undefined) nodes.push(c);
                        collect(c);
                    });
                };
                collect(root);
                let i = 0;
                return { nextNode: () => (i < nodes.length ? nodes[i++] : null) };
            },
        };
        globalThis.NodeFilter = { SHOW_TEXT: 4, FILTER_REJECT: 2, FILTER_ACCEPT: 1 };
        globalThis.window = { renderMarkdownSafe: (text) => text };
        try {
            const message = {
                role: 'assistant',
                content: 'Lost [Gone](/recordings/80?t=5) and [Budget](/recordings/73?t=12).',
                segmentSources: [],
                persistedSources: [
                    { n: 9, kind: 'library', recording_id: 80, seconds: 5, title: null, available: false },
                    { n: 2, kind: 'library', recording_id: 73, seconds: 12, title: 'Budget review' },
                ],
            };
            const t = (key) => (key === 'chatHistory.unavailableSource' ? 'Unavailable source' : key);
            const html = renderAnswer(message, null, { t, timestamps: false, openRecordingId: null });
            expect(html).toContain('chat-cite--unavailable');
            expect(html).toContain('chat-sources__title--unavailable');
            expect(html).not.toContain('/recordings/80');
            expect(html).toContain('/recordings/73?t=12');
            expect(html).toContain('Unavailable source');
            expect(html).toContain('Budget review');
            expect(message.sources.find((s) => s.n === 9)).toMatchObject({ available: false });
        } finally {
            delete globalThis.document;
            delete globalThis.NodeFilter;
            delete globalThis.window;
        }
    });
});
