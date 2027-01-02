/**
 * window.sanitizeHtml and window.renderMarkdownSafe (#695): the HTML given to
 * v-html goes through DOMPurify with the strict document allowlist, and is
 * escaped text when DOMPurify is absent.
 */
import { afterEach, beforeAll, describe, expect, it } from 'vitest';

beforeAll(async () => {
    globalThis.window = globalThis.window || {};
    await import('./markdown-safe.js');
});

afterEach(() => {
    delete window.DOMPurify;
    delete window.marked;
});

const payload = '<details open ontoggle="window.__xss=1"></details><p>hello</p>';

const SAFE_TAGS = [
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'br', 'hr', 'ul', 'ol', 'li', 'blockquote', 'pre', 'code',
    'strong', 'b', 'em', 'i', 'u', 's', 'del', 'sup', 'sub', 'a', 'img',
    'table', 'thead', 'tbody', 'tr', 'th', 'td', 'dl', 'dt', 'dd', 'div', 'span',
];
const SAFE_ATTRS = ['href', 'title', 'src', 'alt', 'width', 'height', 'align', 'dir', 'class', 'start'];
const DANGEROUS_TAGS = [
    'style', 'form', 'base', 'input', 'button', 'select', 'textarea', 'template',
    'svg', 'math', 'script', 'iframe', 'object', 'embed', 'link', 'meta',
];

function expectStrictConfig(config) {
    expect(config).toBeTypeOf('object');
    for (const tag of SAFE_TAGS) expect(config.ALLOWED_TAGS).toContain(tag);
    for (const attr of SAFE_ATTRS) expect(config.ALLOWED_ATTR).toContain(attr);
    for (const tag of DANGEROUS_TAGS) {
        expect(config.ALLOWED_TAGS).not.toContain(tag);
        expect(config.FORBID_TAGS).toContain(tag);
    }
    for (const attr of ['style', 'id']) {
        expect(config.ALLOWED_ATTR).not.toContain(attr);
        expect(config.FORBID_ATTR).toContain(attr);
    }
    expect(config.ALLOWED_ATTR.filter((attr) => attr.toLowerCase().startsWith('on'))).toEqual([]);
    expect(config.ALLOW_DATA_ATTR).toBe(false);
    expect(config.ALLOW_ARIA_ATTR).toBe(false);
}

describe('sanitizeHtml', () => {
    it('passes server HTML through DOMPurify with the strict config', () => {
        const seen = [];
        window.DOMPurify = { sanitize: (html, config) => { seen.push({ html, config }); return '<p>hello</p>'; } };
        expect(window.sanitizeHtml(payload)).toBe('<p>hello</p>');
        expect(seen).toHaveLength(1);
        expect(seen[0].html).toBe(payload);
        expectStrictConfig(seen[0].config);
    });

    it('emits escaped text when DOMPurify is unavailable', () => {
        const out = window.sanitizeHtml(payload);
        expect(out).not.toContain('<details');
        expect(out).toBe('&lt;details open ontoggle=&quot;window.__xss=1&quot;&gt;&lt;/details&gt;&lt;p&gt;hello&lt;/p&gt;');
    });

    it('returns an empty string for no value', () => {
        expect(window.sanitizeHtml(null)).toBe('');
        expect(window.sanitizeHtml(undefined)).toBe('');
        expect(window.sanitizeHtml('')).toBe('');
    });
});

describe('renderMarkdownSafe', () => {
    it('sanitizes the parsed markdown with the strict config', () => {
        const seen = [];
        window.marked = { parse: (text) => `<p>${text}</p>` };
        window.DOMPurify = { sanitize: (html, config) => { seen.push({ html, config }); return '<p>clean</p>'; } };
        expect(window.renderMarkdownSafe('<img src=x onerror="a()">')).toBe('<p>clean</p>');
        expect(seen).toHaveLength(1);
        expect(seen[0].html).toBe('<p><img src=x onerror="a()"></p>');
        expectStrictConfig(seen[0].config);
    });

    it('fails closed without DOMPurify', () => {
        window.marked = { parse: (text) => `<p>${text}</p>` };
        expect(window.renderMarkdownSafe('<b>x</b>')).toBe('&lt;p&gt;&lt;b&gt;x&lt;/b&gt;&lt;/p&gt;');
    });
});
