/**
 * Focus trapping for dialogs and overlay drawers. Pure DOM helpers with no Vue,
 * so they can be tested under node with small fake elements.
 */

export const FOCUSABLE_SELECTOR = [
    'button:not([disabled])',
    'input:not([disabled])',
    'select:not([disabled])',
    'textarea:not([disabled])',
    'a[href]',
    '[tabindex]:not([tabindex="-1"])',
].join(', ');

const isVisible = (el) => {
    if (!el) return false;
    if (el.hidden === true) return false;
    if (el.offsetParent === undefined && typeof el.getClientRects !== 'function') return true;
    try {
        return !!(el.offsetParent !== null
            || (typeof el.getClientRects === 'function' && el.getClientRects().length > 0));
    } catch (_) { return false; }
};

/** The enabled, visible focusable descendants of a container, in DOM order. */
export function focusableElements(container) {
    if (!container || typeof container.querySelectorAll !== 'function') return [];
    let nodes;
    try { nodes = [...container.querySelectorAll(FOCUSABLE_SELECTOR)]; } catch (_) { return []; }
    return nodes.filter((el) => isVisible(el) && el.tabIndex !== -1);
}

/**
 * Handle Tab / Shift+Tab inside `container` so focus wraps at both ends.
 * Returns true when the event was handled (preventDefault was called).
 */
export function trapTabKey(container, event, doc = document) {
    if (!event || event.key !== 'Tab' || !container) return false;
    const items = focusableElements(container);
    if (!items.length) return false;
    const first = items[0];
    const last = items[items.length - 1];
    const active = (doc && doc.activeElement) || null;
    const index = items.indexOf(active);
    if (index === -1) {
        if (typeof event.preventDefault === 'function') event.preventDefault();
        (event.shiftKey ? last : first).focus();
        return true;
    }
    if (event.shiftKey && active === first) {
        if (typeof event.preventDefault === 'function') event.preventDefault();
        last.focus();
        return true;
    }
    if (!event.shiftKey && active === last) {
        if (typeof event.preventDefault === 'function') event.preventDefault();
        first.focus();
        return true;
    }
    return false;
}

/** Focus the first focusable element of a container, if any. */
export function focusFirst(container, options) {
    const items = focusableElements(container);
    if (!items.length) return false;
    try { items[0].focus(options); } catch (_) { items[0].focus(); }
    return true;
}
