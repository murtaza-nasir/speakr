/**
 * What a saved chat adds to a rendered answer (render.js): recordings that
 * are not available any more, and the mark of an earlier transcript.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderAnswer } from './render.js';

// As much of a document as renderAnswer uses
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
    append(...nodes) { nodes.forEach((n) => this.appendChild(typeof n === 'string' ? new FakeText(n) : n)); }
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
const page = {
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

const t = (key) => key;

describe('a saved answer', () => {
    beforeEach(() => {
        vi.stubGlobal('document', page);
        vi.stubGlobal('NodeFilter', { SHOW_TEXT: 4, FILTER_REJECT: 2, FILTER_ACCEPT: 1 });
        vi.stubGlobal('window', { renderMarkdownSafe: (text) => text });
    });
    afterEach(() => vi.unstubAllGlobals());

    const answer = () => ({
        role: 'assistant',
        content: 'Lost [Gone](/recordings/80?t=5) and [Budget](/recordings/73?t=12).',
        createdAt: '2026-12-30T10:00:00Z',
        segmentSources: [],
        librarySources: [
            { n: 9, kind: 'library', recording_id: 80, seconds: 5, title: null, available: false, stored: true },
            { n: 2, kind: 'library', recording_id: 73, seconds: 12, title: 'Budget review', available: true, stored: true },
        ],
    });

    it('has no link to a recording that is not available', () => {
        const html = renderAnswer(answer(), null, { t });
        expect(html).toContain('chat-cite--unavailable');
        expect(html).toContain('chat-sources__title--unavailable');
        expect(html).toContain('chatHistory.unavailableSource');
        expect(html).not.toContain('/recordings/80');
        expect(html).not.toContain('Gone');
        expect(html).toContain('/recordings/73?t=12');
        expect(html).toContain('Budget review');
    });

    it('marks its Sources only when the transcript changed after it', () => {
        const marked = (staleAt) => renderAnswer(answer(), null, { t, staleAt }).includes('chat-sources__historical');
        expect(marked(null)).toBe(false);
        expect(marked('2026-12-30T09:00:00Z')).toBe(false);
        expect(marked('2026-12-30T11:00:00Z')).toBe(true);
    });
});
