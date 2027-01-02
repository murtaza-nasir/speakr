/**
 * Safe HTML for v-html sinks.
 *
 * marked.parse() passes raw inline HTML through, and its output is assigned to
 * v-html sinks (chat/Inquire answers, admin banner/disclaimers). That content
 * originates from LLM output and admin settings, so an embedded
 * `<img src=x onerror=...>` would execute. Every such path must go through
 * renderMarkdownSafe(), which sanitizes the parsed HTML with DOMPurify.
 *
 * HTML that arrives ready-made, such as the server's summary_html and
 * notes_html, goes through sanitizeHtml() at the sink as well (#695): the
 * server cleans it too, but the page cannot tell that the bytes it received
 * came from that code path.
 *
 * Stored answers and server HTML can carry CSS or interactive markup, so the
 * sanitizer runs DOMPurify with an explicit allowlist of document markup
 * instead of its permissive defaults: no `<style>`, forms, inputs, embedded
 * content, SVG or MathML, and no event, style, id, data-* or ARIA attributes.
 * Links and images keep DOMPurify's URI handling.
 *
 * Both fail closed: if DOMPurify is somehow unavailable, the text is emitted
 * escaped rather than as raw HTML.
 */
(function () {
  var ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  var SAFE_TAGS = [
    'p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'ul', 'ol', 'li', 'blockquote', 'pre', 'code',
    'strong', 'b', 'em', 'i', 'u', 's', 'del', 'sup', 'sub',
    'a', 'img', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
    'dl', 'dt', 'dd', 'div', 'span'
  ];
  var SAFE_ATTR = [
    'href', 'title', 'src', 'alt', 'width', 'height', 'align', 'dir', 'class', 'start'
  ];
  var FORBIDDEN_TAGS = [
    'style', 'form', 'base', 'input', 'button', 'select', 'textarea',
    'template', 'svg', 'math', 'script', 'iframe', 'object', 'embed', 'link', 'meta'
  ];
  var FORBIDDEN_ATTR = ['style', 'id'];
  var SANITIZE_CONFIG = {
    ALLOWED_TAGS: SAFE_TAGS,
    ALLOWED_ATTR: SAFE_ATTR,
    FORBID_TAGS: FORBIDDEN_TAGS,
    FORBID_ATTR: FORBIDDEN_ATTR,
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false
  };

  function escapeText(value) {
    return String(value).replace(/[&<>"']/g, function (c) { return ESCAPES[c]; });
  }

  function sanitizeHtml(html) {
    if (html === null || html === undefined || html === '') return '';
    if (window.DOMPurify && typeof window.DOMPurify.sanitize === 'function') {
      return window.DOMPurify.sanitize(String(html), SANITIZE_CONFIG);
    }
    return escapeText(html);
  }

  function renderMarkdownSafe(text) {
    if (text === null || text === undefined) return '';
    var html;
    try {
      html = (window.marked && window.marked.parse)
        ? window.marked.parse(text)
        : String(text);
    } catch (e) {
      html = String(text);
    }
    return sanitizeHtml(html);
  }

  window.sanitizeHtml = sanitizeHtml;
  window.renderMarkdownSafe = renderMarkdownSafe;
})();
