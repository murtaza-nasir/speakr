/** Keeps the Tab key inside a dialog or a list that covers the page. */

const FOCUSABLE = ['button', 'input', 'select', 'textarea'].map((tag) => `${tag}:not([disabled])`)
    .concat('a[href]', 'summary', '[tabindex]').join(', ');

/** The visible elements of a container that Tab reaches, in page order. */
export const focusableElements = (container) => [...container.querySelectorAll(FOCUSABLE)]
    .filter((el) => el.tabIndex !== -1 && el.getClientRects().length > 0);

/** For a keydown handler: Tab after the last element goes to the first, Shift+Tab the other way. */
export function trapTabKey(container, event, doc = document) {
    if (event.key !== 'Tab') return;
    const items = focusableElements(container);
    if (!items.length) return;
    const at = items.indexOf(doc.activeElement);
    const edge = event.shiftKey ? 0 : items.length - 1;
    if (at !== -1 && at !== edge) return;
    event.preventDefault();
    items[event.shiftKey ? items.length - 1 : 0].focus();
}
