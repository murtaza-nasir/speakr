// Shared fake-DOM primitives for the loader tests (chartjs-loader.test.js,
// easymde-loader.test.js). Not a test file: no .test. suffix, never collected.

export const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

/** Minimal element the loader can create, append, listen to and remove. */
class FakeElement {
    constructor(tagName) {
        this.tagName = tagName.toUpperCase();
        this.attributes = {};
        this.listeners = {};
        this.parentNode = null;
    }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }

    getAttribute(name) {
        if (name in this.attributes) return this.attributes[name];
        return name in this ? this[name] : null;
    }

    addEventListener(type, listener) {
        (this.listeners[type] ||= []).push(listener);
    }

    dispatchEvent(event) {
        for (const listener of this.listeners[event.type] || []) listener(event);
    }

    remove() {
        if (!this.parentNode) return;
        const index = this.parentNode.children.indexOf(this);
        if (index >= 0) this.parentNode.children.splice(index, 1);
        this.parentNode = null;
    }
}

/** The parts of a document the loader touches. */
export class FakeDocument {
    constructor({ version = '4.2.1' } = {}) {
        this.head = { children: [], appendChild: (element) => {
            element.parentNode = this.head;
            this.head.children.push(element);
            return element;
        } };
        this.meta = new FakeElement('meta');
        this.meta.setAttribute('name', 'app-version');
        if (version !== null) this.meta.setAttribute('content', version);
    }

    createElement(tagName) {
        return new FakeElement(tagName);
    }

    querySelector(selector) {
        return selector === 'meta[name="app-version"]' ? this.meta : null;
    }
}

export const elementsOf = (tagName, marker) =>
    (globalThis.document.head.children || []).filter(
        (element) => element.tagName === tagName && String(element.href || element.src || '').includes(marker),
    );

export const dispatchLoad = (script) => script.dispatchEvent({ type: 'load' });
export const dispatchError = (script) => script.dispatchEvent({ type: 'error' });
